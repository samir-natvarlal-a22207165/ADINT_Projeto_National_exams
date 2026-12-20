"""shared request tracing.

init_tracing registers request context, optional browser records and key checks.
post_record sends a record without propagating failures. logged_request wraps http;
logged_xmlrpc wraps an xml-rpc call. standard_headers propagates request identity.
resource_from_path derives resource labels; hop_record builds one log record.
INTERNAL_KEY defaults to dev-internal-key; LOG_URL to http://127.0.0.1:5007.
"""
import hmac
import os
import time
import uuid
from datetime import datetime, timezone
from urllib.parse import quote, unquote, urlsplit
from xmlrpc.client import Fault, ProtocolError

import requests
from flask import g, has_request_context, jsonify, request, session
from werkzeug.exceptions import HTTPException


def valid_uuid(value):
    try:
        parsed = uuid.UUID(value.strip())
        return str(parsed) if parsed.version == 4 else None
    except (ValueError, TypeError, AttributeError):
        return None


def resource_from_path(path):
    parts = urlsplit(path).path.strip("/").split("/")
    resource = None
    for label, value in zip(parts, parts[1:]):
        identifier = valid_uuid(value)
        if label and not valid_uuid(label) and identifier:
            resource = label + "/" + identifier
    return resource


def setting(name, default):
    if has_request_context():
        from flask import current_app
        return current_app.config.get(name, os.environ.get(name, default))
    return os.environ.get(name, default)


def standard_headers(headers=None, *, trace_id=None, user_id=None, user_role=None, user_name=None):
    result = dict(headers or {})
    context = g if has_request_context() else {}
    values = {"X-Internal-Key": setting("INTERNAL_KEY", "dev-internal-key"),
              "X-Trace-Id": valid_uuid(trace_id) or context.get("trace_id") or str(uuid.uuid4()),
              "X-User-Id": user_id if user_id is not None else context.get("user_id"),
              "X-User-Role": user_role if user_role is not None else context.get("user_role"),
              "X-User-Name": user_name if user_name is not None else context.get("user_name")}
    for key, value in values.items():
        result.pop(key, None)
        if value is not None:
            result[key] = quote(value) if key == "X-User-Name" else value
    if has_request_context() and g.get("component") == "proxy":
        result["X-Forwarded-For"] = request.remote_addr or ""
    return result


def post_record(record):
    try:
        requests.post(setting("LOG_URL", "http://127.0.0.1:5007").rstrip("/") + "/api/logs",
                      json=record, headers={"X-Internal-Key": setting("INTERNAL_KEY", "dev-internal-key")}, timeout=1)
    except Exception:
        pass


def hop_record(client, server, method, endpoint, started, duration_ms, status, *, trace_id=None,
               user_id=None, resource=None, details="", client_addr=None, user_login=None):
    context = g if has_request_context() else {}
    return {"trace_id": trace_id or context.get("trace_id") or str(uuid.uuid4()),
            "timestamp": started.isoformat(), "duration_ms": duration_ms,
            "client": client, "client_addr": client_addr, "server": server,
            "method": method, "endpoint": endpoint, "status": status,
            "user_id": user_id if user_id is not None else context.get("user_id"),
            "resource": resource if resource is not None else resource_from_path(endpoint),
            "details": details, "user_login": user_login}


def logged_request(method, url, callee, *, component=None, trace_id=None, user_id=None,
                   user_role=None, user_name=None, **kwargs):
    headers = standard_headers(kwargs.pop("headers", None), trace_id=trace_id, user_id=user_id,
                               user_role=user_role, user_name=user_name)
    component = component or (g.component if has_request_context() else None)
    if component is None:
        raise ValueError("component is required outside a request")
    kwargs["allow_redirects"] = False
    kwargs.setdefault("timeout", 30)
    started, clock = datetime.now(timezone.utc), time.perf_counter()
    status, details = None, ""
    try:
        response = requests.request(method, url, headers=headers, **kwargs)
        status = response.status_code
        return response
    except requests.RequestException as error:
        details = str(error)
        raise
    finally:
        post_record(hop_record(component, callee, method, urlsplit(url).path or "/", started,
                               int((time.perf_counter() - clock) * 1000), status,
                               trace_id=headers["X-Trace-Id"], user_id=headers.get("X-User-Id"), details=details))


def logged_xmlrpc(endpoint, call, *, resource=None):
    started, clock = datetime.now(timezone.utc), time.perf_counter()
    status, details = None, ""
    try:
        reply = call()
        status = 200
        return reply
    except Fault as error:
        status, details = 500, str(error)
        raise
    except ProtocolError as error:
        status, details = error.errcode, str(error)
        raise
    except OSError as error:
        details = str(error)
        raise
    finally:
        post_record(hop_record(g.component, "printing", "XML-RPC", endpoint, started,
                               int((time.perf_counter() - clock) * 1000), status, resource=resource, details=details))


def init_tracing(app, component, browser=False):
    app.config.setdefault("INTERNAL_KEY", os.environ.get("INTERNAL_KEY", "dev-internal-key"))
    app.config.setdefault("LOG_URL", os.environ.get("LOG_URL", "http://127.0.0.1:5007"))

    @app.errorhandler(HTTPException)
    def api_error(error):
        if request.path.startswith("/api/"):
            return jsonify(error=error.description), error.code
        return error

    @app.before_request
    def begin_request():
        g.component = component
        g.started_at, g.started_clock = datetime.now(timezone.utc), time.perf_counter()
        direct_browser = component == "proxy" or (component == "user" and not request.path.startswith("/api/"))
        incoming = None if direct_browser else valid_uuid(request.headers.get("X-Trace-Id"))
        g.trace_id = incoming or str(uuid.uuid4())
        if direct_browser:
            user = session.get("user", {})
            g.user_id = user.get("id") or session.get("user_id")
            g.user_role, g.user_name = user.get("role"), user.get("name")
        else:
            g.user_id = valid_uuid(request.headers.get("X-User-Id"))
            g.user_role = request.headers.get("X-User-Role")
            g.user_name = unquote(request.headers.get("X-User-Name", "")) or None
        if component != "proxy" and not (component == "user" and direct_browser):
            supplied = request.headers.get("X-Internal-Key", "").encode()
            if not hmac.compare_digest(supplied, app.config["INTERNAL_KEY"].encode()):
                return (jsonify(error="forbidden"), 403) if request.path.startswith("/api/") else ("Forbidden", 403)

    @app.after_request
    def finish_request(response):
        response.headers["X-Trace-Id"] = g.trace_id
        direct_browser = component == "proxy" or (component == "user" and not request.path.startswith("/api/"))
        if browser and direct_browser:
            user_id = session.get("user", {}).get("id") or session.get("user_id")
            user_login = session.get("user", {}).get("login") if component == "proxy" else getattr(g.get("current_user"), "login", None)
            post_record(hop_record("browser", component, request.method, request.path, g.started_at,
                                   int((time.perf_counter() - g.started_clock) * 1000), response.status_code,
                                   user_id=user_id, resource=g.get("log_resource"), details=g.get("log_details", ""),
                                   client_addr=request.remote_addr or "", user_login=user_login))
        return response

import importlib.util
from pathlib import Path
from uuid import uuid4
from xmlrpc.client import Fault, dumps, loads

import pytest


def call(client, args, headers=None):
    return client.post("/api", data=dumps(args, methodname="print_resolution_sheets"),
                       content_type="text/xml", headers=headers or {})


def test_printing_and_qr_roundtrip(service, monkeypatch):
    exam_id, user_id = str(uuid4()), str(uuid4())
    client = service.app.test_client()
    args = (exam_id, "Algebra", "2027-01-01", 2, user_id)
    response = call(client, args)
    assert loads(response.data)[0][0] == {"exam_id": exam_id, "n_sheets": 2}
    with pytest.raises(Fault) as error:
        loads(call(client, args).data)
    assert error.value.faultCode == 2
    sheets = client.get("/api/exams/%s/sheets" % exam_id).json
    assert len(sheets) == 2 and sheets[0] != sheets[1]
    assert client.get("/api/exams").json[0]["n_sheets"] == 2
    response = client.get("/api/exams/%s/sheets.pdf" % exam_id)
    assert user_id in response.headers["Content-Disposition"]
    correction = Path(__file__).resolve().parents[1] / "correction_service"
    monkeypatch.syspath_prepend(str(correction))
    spec = importlib.util.spec_from_file_location("scan_pdf", correction / "pdf_utils.py")
    scan = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(scan)
    assert [value for _, value, _ in scan.split_scan(response.data)] == sheets


def test_xmlrpc_validation(service):
    client = service.app.test_client()
    args = [str(uuid4()), "Algebra", "2027-01-01", 1, ""]
    for index, value, code in ((0, "bad", 6), (3, True, 6), (3, 0, 1), (2, "bad", 3), (4, "bad", 5)):
        wrong = args.copy()
        wrong[index] = value
        with pytest.raises(Fault) as error:
            loads(call(client, tuple(wrong)).data)
        assert error.value.faultCode == code

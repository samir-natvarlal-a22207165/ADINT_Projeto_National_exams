import importlib
import sys
from pathlib import Path

import pytest
from flask_sqlalchemy import SQLAlchemy


@pytest.fixture
def service(request, monkeypatch, tmp_path):
    directory = Path(request.path).parent
    names = ("app", "models", "utils", "config", "tracing", "pdf_utils",
             "generate_resolution_sheets", "process_student_answers")
    previous = {name: sys.modules.pop(name) for name in names if name in sys.modules}
    monkeypatch.syspath_prepend(str(directory))
    original = SQLAlchemy.init_app

    def init_app(db, app):
        app.config.update(TESTING=True, SQLALCHEMY_DATABASE_URI="sqlite:///" + str(tmp_path / "test.sqlite"),
                          LOG_FILE=str(tmp_path / "test.log"))
        original(db, app)

    monkeypatch.setattr(SQLAlchemy, "init_app", init_app)
    module = importlib.import_module("app")
    module.app.config["TESTING"] = True
    if "tracing" in sys.modules:
        monkeypatch.setattr(sys.modules["tracing"], "post_record", lambda record: None)
    yield module
    if hasattr(module, "db"):
        with module.app.app_context():
            module.db.session.remove()
            for engine in module.db.engines.values():
                engine.dispose()
    for name in names:
        sys.modules.pop(name, None)
    sys.modules.update(previous)

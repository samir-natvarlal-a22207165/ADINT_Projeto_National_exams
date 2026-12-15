from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()


class LogRecord(db.Model):
    __tablename__ = "log_records"

    id = db.Column(db.Integer, primary_key=True)
    trace_id = db.Column(db.String(36), nullable=False, index=True)
    timestamp = db.Column(db.DateTime, nullable=False, index=True)
    duration_ms = db.Column(db.Integer, nullable=False, default=0)
    reporter = db.Column(db.String(32), nullable=False)
    client = db.Column(db.String(32), nullable=False)
    client_addr = db.Column(db.String(255), nullable=True)
    client_mac = db.Column(db.String(17), nullable=True)
    server = db.Column(db.String(32), nullable=False)
    server_addr = db.Column(db.String(255), nullable=True)
    server_mac = db.Column(db.String(17), nullable=True)
    method = db.Column(db.String(32), nullable=False)
    endpoint = db.Column(db.Text, nullable=False)
    status = db.Column(db.Integer, nullable=True)
    user_id = db.Column(db.String(36), nullable=True, index=True)
    resource = db.Column(db.Text, nullable=True)
    details = db.Column(db.Text, nullable=False, default="")

"""Ocean AI certificate admin console backend (Flask + SQLite)."""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import secrets
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from flask import Flask, Response, g, jsonify, request, send_from_directory

BASE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BASE_DIR.parent
FRONTEND_DIR = PROJECT_ROOT / "front-end"

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS tenants (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    timezone TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS admins (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    email TEXT NOT NULL UNIQUE,
    token TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS courses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS learners (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    name TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_learners_tenant_name ON learners(tenant_id, name);

CREATE TABLE IF NOT EXISTS enrollments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    course_id INTEGER NOT NULL REFERENCES courses(id),
    learner_id INTEGER NOT NULL REFERENCES learners(id),
    status TEXT NOT NULL CHECK(status IN ('completed', 'incomplete')),
    UNIQUE(tenant_id, course_id, learner_id)
);

CREATE TABLE IF NOT EXISTS certificates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    course_id INTEGER NOT NULL REFERENCES courses(id),
    learner_id INTEGER NOT NULL REFERENCES learners(id),
    serial_number TEXT NOT NULL UNIQUE,
    issued_at_utc TEXT NOT NULL,
    issued_local_date TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('active', 'revoked')) DEFAULT 'active',
    revoked_at_utc TEXT NULL,
    UNIQUE(tenant_id, course_id, learner_id)
);
CREATE INDEX IF NOT EXISTS idx_certificates_tenant_date_id
    ON certificates(tenant_id, issued_local_date, id);

CREATE TABLE IF NOT EXISTS bulk_operations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    idempotency_key TEXT NOT NULL,
    request_fingerprint TEXT NOT NULL,
    response_json TEXT NOT NULL,
    created_at_utc TEXT NOT NULL,
    UNIQUE(tenant_id, idempotency_key)
);

CREATE TABLE IF NOT EXISTS audit_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    certificate_id INTEGER NOT NULL REFERENCES certificates(id),
    action TEXT NOT NULL CHECK(action IN ('issued', 'revoked')),
    actor_admin_id INTEGER NOT NULL REFERENCES admins(id),
    occurred_at_utc TEXT NOT NULL,
    operation_id INTEGER NULL REFERENCES bulk_operations(id),
    UNIQUE(certificate_id, action)
);
CREATE INDEX IF NOT EXISTS idx_audit_tenant_certificate
    ON audit_events(tenant_id, certificate_id);
"""

SORT_COLUMNS = {
    "issue_date": "c.issued_local_date",
    "learner_name": "l.name",
    "course_title": "co.title",
    "serial_number": "c.serial_number",
}
ALLOWED_SORTS = tuple(SORT_COLUMNS)
ALLOWED_ORDERS = ("asc", "desc")
CSV_HEADER = ["learner_name", "course_title", "serial_number", "issue_date"]


def get_db_path() -> str:
    override = os.environ.get("OCEAN_AI_DB_PATH")
    if override:
        return os.path.abspath(override)
    return str(BASE_DIR / "app.db")


def connect_db(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=10.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 10000")
    # Large generator/query operations must not depend on the OS temp directory
    # being available (for example, when TEMP/TMP points to a missing folder).
    conn.execute("PRAGMA temp_store = MEMORY")
    return conn


def iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def local_date_for(utc_str: str, tz_name: str) -> str:
    dt = datetime.fromisoformat(utc_str.replace("Z", "+00:00"))
    return dt.astimezone(ZoneInfo(tz_name)).date().isoformat()


def local_datetime_for(utc_str: str, tz_name: str) -> str:
    dt = datetime.fromisoformat(utc_str.replace("Z", "+00:00"))
    return dt.astimezone(ZoneInfo(tz_name)).strftime("%Y-%m-%d %H:%M")


def tenant_serial_prefix(tenant_name: str) -> str:
    mapping = {"East": "E", "West": "W"}
    if tenant_name in mapping:
        return mapping[tenant_name]
    return tenant_name[:1].upper() or "X"


def create_serial(tenant_name: str) -> str:
    return f"CERT-{tenant_serial_prefix(tenant_name)}-{secrets.token_hex(6).upper()}"


def insert_certificate(
    conn: sqlite3.Connection,
    *,
    tenant_id: int,
    tenant_name: str,
    course_id: int,
    learner_id: int,
    issued_dt: datetime,
    tz_name: str,
) -> tuple[int, str]:
    issued_at_utc = iso_utc(issued_dt)
    issued_local_date = local_date_for(issued_at_utc, tz_name)
    prefix = tenant_serial_prefix(tenant_name)
    last_error: Exception | None = None
    for _ in range(20):
        serial = f"CERT-{prefix}-{secrets.token_hex(6).upper()}"
        try:
            cur = conn.execute(
                """
                INSERT INTO certificates
                    (tenant_id, course_id, learner_id, serial_number,
                     issued_at_utc, issued_local_date, status, revoked_at_utc)
                VALUES (?, ?, ?, ?, ?, ?, 'active', NULL)
                """,
                (tenant_id, course_id, learner_id, serial, issued_at_utc, issued_local_date),
            )
            return int(cur.lastrowid), serial
        except sqlite3.IntegrityError as exc:
            last_error = exc
            if "certificates.serial_number" not in str(exc) and "serial_number" not in str(exc):
                raise
    raise sqlite3.IntegrityError(f"could not generate a unique serial: {last_error}")


def seed_if_empty(conn: sqlite3.Connection) -> None:
    if conn.execute("SELECT COUNT(*) FROM tenants").fetchone()[0] > 0:
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        tenants = [
            ("East", "Australia/Sydney"),
            ("West", "Australia/Perth"),
        ]
        conn.executemany("INSERT INTO tenants (name, timezone) VALUES (?, ?)", tenants)
        east = conn.execute("SELECT id, name, timezone FROM tenants WHERE name = 'East'").fetchone()
        west = conn.execute("SELECT id, name, timezone FROM tenants WHERE name = 'West'").fetchone()

        conn.executemany(
            "INSERT INTO admins (tenant_id, email, token) VALUES (?, ?, ?)",
            [
                (east["id"], "alice@east.test", "alice-east-token"),
                (west["id"], "bob@west.test", "bob-west-token"),
            ],
        )
        alice = conn.execute("SELECT id FROM admins WHERE email = 'alice@east.test'").fetchone()
        bob = conn.execute("SELECT id FROM admins WHERE email = 'bob@west.test'").fetchone()

        conn.executemany(
            "INSERT INTO courses (title) VALUES (?)",
            [("Safety 101",), ("First Aid 202",)],
        )
        safety = conn.execute("SELECT id FROM courses WHERE title = 'Safety 101'").fetchone()
        first_aid = conn.execute("SELECT id FROM courses WHERE title = 'First Aid 202'").fetchone()

        east_learners = ["Alex Lee", "Priya Nair", "Omar Haddad", "Mei Chen", "Sofia Rossi"]
        west_learners = ["Alex Lee", "Jordan Kim", "Sam Patel", "Noah Williams", "Taylor Brooks"]
        east_ids = {}
        for name in east_learners:
            cur = conn.execute(
                "INSERT INTO learners (tenant_id, name) VALUES (?, ?)", (east["id"], name)
            )
            east_ids[name] = cur.lastrowid
        west_ids = {}
        for name in west_learners:
            cur = conn.execute(
                "INSERT INTO learners (tenant_id, name) VALUES (?, ?)", (west["id"], name)
            )
            west_ids[name] = cur.lastrowid

        enrollment_rows = []
        for name, status in [
            ("Alex Lee", "completed"),
            ("Priya Nair", "completed"),
            ("Omar Haddad", "incomplete"),
            ("Mei Chen", "completed"),
        ]:
            enrollment_rows.append((east["id"], safety["id"], east_ids[name], status))
        enrollment_rows.append((east["id"], first_aid["id"], east_ids["Sofia Rossi"], "completed"))
        for name, status in [
            ("Alex Lee", "completed"),
            ("Jordan Kim", "completed"),
            ("Sam Patel", "incomplete"),
            ("Noah Williams", "completed"),
        ]:
            enrollment_rows.append((west["id"], safety["id"], west_ids[name], status))
        enrollment_rows.append((west["id"], first_aid["id"], west_ids["Taylor Brooks"], "completed"))
        conn.executemany(
            """
            INSERT INTO enrollments (tenant_id, course_id, learner_id, status)
            VALUES (?, ?, ?, ?)
            """,
            enrollment_rows,
        )

        seed_time = datetime(2026, 1, 10, 13, 30, tzinfo=timezone.utc)
        seeded_certificates = [
            (east, safety, east_ids["Mei Chen"], alice["id"], "CERT-E-001122334455"),
            (west, safety, west_ids["Noah Williams"], bob["id"], "CERT-W-001122334455"),
        ]
        for tenant, course, learner_id, actor_id, serial in seeded_certificates:
            issued_at_utc = iso_utc(seed_time)
            issued_local_date = local_date_for(issued_at_utc, tenant["timezone"])
            cur = conn.execute(
                """
                INSERT INTO certificates
                    (tenant_id, course_id, learner_id, serial_number,
                     issued_at_utc, issued_local_date, status, revoked_at_utc)
                VALUES (?, ?, ?, ?, ?, ?, 'active', NULL)
                """,
                (
                    tenant["id"],
                    course["id"],
                    learner_id,
                    serial,
                    issued_at_utc,
                    issued_local_date,
                ),
            )
            conn.execute(
                """
                INSERT INTO audit_events
                    (tenant_id, certificate_id, action, actor_admin_id,
                     occurred_at_utc, operation_id)
                VALUES (?, ?, 'issued', ?, ?, NULL)
                """,
                (tenant["id"], cur.lastrowid, actor_id, issued_at_utc),
            )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def init_db(path: str | None = None) -> str:
    db_path = path or get_db_path()
    conn = connect_db(db_path)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA_SQL)
        seed_if_empty(conn)
    finally:
        conn.close()
    return db_path


def error_response(status: int, code: str, message: str):
    return jsonify({"error": {"code": code, "message": message}}), status


def escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def parse_list_parameters():
    search = (request.args.get("search") or "").strip()
    sort = request.args.get("sort") or "issue_date"
    order = request.args.get("order") or "desc"
    if sort not in ALLOWED_SORTS:
        return None, error_response(400, "bad_request", "Invalid sort parameter")
    if order not in ALLOWED_ORDERS:
        return None, error_response(400, "bad_request", "Invalid order parameter")
    try:
        page = int(request.args.get("page", "1"))
        page_size = int(request.args.get("page_size", "20"))
    except (TypeError, ValueError):
        return None, error_response(400, "bad_request", "Invalid pagination parameter")
    if page < 1:
        return None, error_response(400, "bad_request", "Invalid page parameter")
    if page_size < 1 or page_size > 100:
        return None, error_response(400, "bad_request", "Invalid page_size parameter")
    return {
        "search": search,
        "sort": sort,
        "order": order,
        "page": page,
        "page_size": page_size,
    }, None


def certificate_where(tenant_id: int, search: str) -> tuple[str, list]:
    where = ["c.tenant_id = ?"]
    params: list = [tenant_id]
    if search:
        pattern = f"%{escape_like(search)}%"
        where.append("(l.name LIKE ? ESCAPE '\\' OR c.serial_number LIKE ? ESCAPE '\\')")
        params.extend([pattern, pattern])
    return " WHERE " + " AND ".join(where), params


def certificate_order(sort: str, order: str) -> str:
    direction = "DESC" if order == "desc" else "ASC"
    return f" ORDER BY {SORT_COLUMNS[sort]} {direction}, c.id ASC"


def summary_from_row(row: sqlite3.Row, tz_name: str) -> dict:
    return {
        "id": row["id"],
        "serial_number": row["serial_number"],
        "learner_id": row["learner_id"],
        "learner_name": row["learner_name"],
        "course_id": row["course_id"],
        "course_title": row["course_title"],
        "issued_at_utc": row["issued_at_utc"],
        "issued_at_local": local_datetime_for(row["issued_at_utc"], tz_name),
        "issue_date_local": row["issued_local_date"],
        "status": row["status"],
    }


def fetch_certificate_detail(conn: sqlite3.Connection, cert_id: int, tenant_id: int, tz_name: str):
    row = conn.execute(
        """
        SELECT c.id, c.serial_number, c.learner_id, l.name AS learner_name,
               c.course_id, co.title AS course_title, c.issued_at_utc,
               c.issued_local_date, c.status, c.revoked_at_utc
        FROM certificates c
        JOIN learners l ON l.id = c.learner_id
        JOIN courses co ON co.id = c.course_id
        WHERE c.id = ? AND c.tenant_id = ?
        """,
        (cert_id, tenant_id),
    ).fetchone()
    if row is None:
        return None
    return {
        "id": row["id"],
        "serial_number": row["serial_number"],
        "learner": {"id": row["learner_id"], "name": row["learner_name"]},
        "course": {"id": row["course_id"], "title": row["course_title"]},
        "issued_at_utc": row["issued_at_utc"],
        "issued_at_local": local_datetime_for(row["issued_at_utc"], tz_name),
        "issue_date_local": row["issued_local_date"],
        "status": row["status"],
        "revoked_at_utc": row["revoked_at_utc"],
        "revoked_at_local": (
            local_datetime_for(row["revoked_at_utc"], tz_name)
            if row["revoked_at_utc"]
            else None
        ),
    }


def create_app(db_path: str | None = None) -> Flask:
    resolved_db_path = init_db(db_path)
    app = Flask(__name__)
    app.config["DB_PATH"] = resolved_db_path

    @app.before_request
    def authenticate():
        if not request.path.startswith("/api/"):
            return None
        token = request.headers.get("X-Actor-Token")
        if not token:
            return error_response(401, "unauthorized", "Missing actor token")
        conn = connect_db(app.config["DB_PATH"])
        try:
            row = conn.execute(
                """
                SELECT a.id AS admin_id, a.email, a.tenant_id,
                       t.name AS tenant_name, t.timezone AS tenant_timezone
                FROM admins a
                JOIN tenants t ON t.id = a.tenant_id
                WHERE a.token = ?
                """,
                (token,),
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            return error_response(401, "unauthorized", "Invalid actor token")
        g.actor = {
            "id": row["admin_id"],
            "email": row["email"],
            "tenant_id": row["tenant_id"],
        }
        g.tenant = {
            "id": row["tenant_id"],
            "name": row["tenant_name"],
            "timezone": row["tenant_timezone"],
        }
        return None

    @app.errorhandler(404)
    def handle_404(exc):
        if request.path.startswith("/api/"):
            return error_response(404, "not_found", "Resource not found")
        return exc

    @app.errorhandler(405)
    def handle_405(exc):
        if request.path.startswith("/api/"):
            return error_response(405, "method_not_allowed", "Method not allowed")
        return exc

    @app.errorhandler(500)
    def handle_500(exc):
        if request.path.startswith("/api/"):
            return error_response(500, "internal_error", "Internal server error")
        return exc

    @app.get("/api/me")
    def get_me():
        return jsonify(
            {
                "admin": {"id": g.actor["id"], "email": g.actor["email"]},
                "tenant": {
                    "id": g.tenant["id"],
                    "name": g.tenant["name"],
                    "timezone": g.tenant["timezone"],
                },
            }
        )

    @app.get("/api/courses")
    def get_courses():
        conn = connect_db(app.config["DB_PATH"])
        try:
            rows = conn.execute("SELECT id, title FROM courses ORDER BY id ASC").fetchall()
        finally:
            conn.close()
        return jsonify({"courses": [{"id": r["id"], "title": r["title"]} for r in rows]})

    @app.get("/api/certificates")
    def list_certificates():
        params, error = parse_list_parameters()
        if error:
            return error
        where_sql, params_where = certificate_where(g.tenant["id"], params["search"])
        order_sql = certificate_order(params["sort"], params["order"])
        conn = connect_db(app.config["DB_PATH"])
        try:
            total = conn.execute(
                f"""
                SELECT COUNT(*)
                FROM certificates c
                JOIN learners l ON l.id = c.learner_id
                JOIN courses co ON co.id = c.course_id
                {where_sql}
                """,
                params_where,
            ).fetchone()[0]
            rows = conn.execute(
                f"""
                SELECT c.id, c.serial_number, c.learner_id, l.name AS learner_name,
                       c.course_id, co.title AS course_title, c.issued_at_utc,
                       c.issued_local_date, c.status
                FROM certificates c
                JOIN learners l ON l.id = c.learner_id
                JOIN courses co ON co.id = c.course_id
                {where_sql}
                {order_sql}
                LIMIT ? OFFSET ?
                """,
                params_where + [params["page_size"], (params["page"] - 1) * params["page_size"]],
            ).fetchall()
        finally:
            conn.close()
        total_pages = (
            (total + params["page_size"] - 1) // params["page_size"] if total else 0
        )
        return jsonify(
            {
                "items": [summary_from_row(row, g.tenant["timezone"]) for row in rows],
                "page": params["page"],
                "page_size": params["page_size"],
                "total": total,
                "total_pages": total_pages,
                "sort": params["sort"],
                "order": params["order"],
                "search": params["search"],
            }
        )

    @app.get("/api/certificates/export")
    def export_certificates():
        search = (request.args.get("search") or "").strip()
        sort = request.args.get("sort") or "issue_date"
        order = request.args.get("order") or "desc"
        if sort not in ALLOWED_SORTS:
            return error_response(400, "bad_request", "Invalid sort parameter")
        if order not in ALLOWED_ORDERS:
            return error_response(400, "bad_request", "Invalid order parameter")
        where_sql, params_where = certificate_where(g.tenant["id"], search)
        order_sql = certificate_order(sort, order)
        sql = f"""
            SELECT l.name AS learner_name, co.title AS course_title,
                   c.serial_number, c.issued_local_date
            FROM certificates c
            JOIN learners l ON l.id = c.learner_id
            JOIN courses co ON co.id = c.course_id
            {where_sql}
            {order_sql}
        """

        def generate_csv():
            conn = connect_db(app.config["DB_PATH"])
            try:
                conn.execute("PRAGMA query_only = ON")
                cursor = conn.execute(sql, params_where)
                buffer = io.StringIO()
                writer = csv.writer(buffer, lineterminator="\r\n")
                writer.writerow(CSV_HEADER)
                yield buffer.getvalue().encode("utf-8")
                buffer.seek(0)
                buffer.truncate(0)
                while True:
                    rows = cursor.fetchmany(1000)
                    if not rows:
                        break
                    for row in rows:
                        writer.writerow(
                            [
                                row["learner_name"],
                                row["course_title"],
                                row["serial_number"],
                                row["issued_local_date"],
                            ]
                        )
                    yield buffer.getvalue().encode("utf-8")
                    buffer.seek(0)
                    buffer.truncate(0)
            finally:
                conn.close()

        response = Response(generate_csv(), mimetype="text/csv")
        response.headers["Content-Type"] = "text/csv; charset=utf-8"
        response.headers["Content-Disposition"] = 'attachment; filename="certificates.csv"'
        return response

    @app.get("/api/certificates/<int:cert_id>")
    def get_certificate(cert_id: int):
        conn = connect_db(app.config["DB_PATH"])
        try:
            detail = fetch_certificate_detail(
                conn, cert_id, g.tenant["id"], g.tenant["timezone"]
            )
        finally:
            conn.close()
        if detail is None:
            return error_response(404, "not_found", "Certificate not found")
        return jsonify(detail)

    @app.post("/api/certificates/bulk-issue")
    def bulk_issue():
        idempotency_key = request.headers.get("Idempotency-Key")
        if (
            not idempotency_key
            or len(idempotency_key) > 255
            or not idempotency_key.strip()
        ):
            return error_response(400, "bad_request", "Missing or invalid Idempotency-Key")
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return error_response(400, "bad_request", "Request body must be a JSON object")
        fingerprint = hashlib.sha256(
            json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
                "utf-8"
            )
        ).hexdigest()
        conn = connect_db(app.config["DB_PATH"])
        try:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                """
                SELECT id, request_fingerprint, response_json
                FROM bulk_operations
                WHERE tenant_id = ? AND idempotency_key = ?
                """,
                (g.tenant["id"], idempotency_key),
            ).fetchone()
            if existing is not None:
                if existing["request_fingerprint"] != fingerprint:
                    conn.execute("ROLLBACK")
                    return error_response(
                        409, "idempotency_conflict", "Idempotency key reused with different payload"
                    )
                conn.execute("ROLLBACK")
                return jsonify(json.loads(existing["response_json"]))
            if set(body.keys()) != {"course_id"}:
                conn.execute("ROLLBACK")
                return error_response(
                    400, "bad_request", "Request body may only contain course_id"
                )
            course_id = body.get("course_id")
            if isinstance(course_id, bool) or not isinstance(course_id, int):
                conn.execute("ROLLBACK")
                return error_response(400, "bad_request", "course_id must be an integer")
            course = conn.execute(
                "SELECT id, title FROM courses WHERE id = ?", (course_id,)
            ).fetchone()
            if course is None:
                conn.execute("ROLLBACK")
                return error_response(404, "not_found", "Course not found")

            now = datetime.now(timezone.utc)
            created_at_utc = iso_utc(now)
            cur = conn.execute(
                """
                INSERT INTO bulk_operations
                    (tenant_id, idempotency_key, request_fingerprint, response_json, created_at_utc)
                VALUES (?, ?, ?, ?, ?)
                """,
                (g.tenant["id"], idempotency_key, fingerprint, "{}", created_at_utc),
            )
            operation_id = int(cur.lastrowid)
            rows = conn.execute(
                """
                SELECT e.learner_id, l.name AS learner_name, e.status AS enrollment_status
                FROM enrollments e
                JOIN learners l ON l.id = e.learner_id
                WHERE e.tenant_id = ? AND e.course_id = ? AND l.tenant_id = ?
                ORDER BY e.learner_id ASC
                """,
                (g.tenant["id"], course_id, g.tenant["id"]),
            ).fetchall()
            certified = {
                r["learner_id"]
                for r in conn.execute(
                    "SELECT learner_id FROM certificates WHERE tenant_id = ? AND course_id = ?",
                    (g.tenant["id"], course_id),
                ).fetchall()
            }
            outcomes = []
            summary = {"issued": 0, "skipped": 0, "failed": 0}
            for row in rows:
                learner_id = row["learner_id"]
                learner_name = row["learner_name"]
                outcome = {
                    "learner_id": learner_id,
                    "learner_name": learner_name,
                    "status": "skipped",
                    "reason": None,
                    "certificate_id": None,
                    "serial_number": None,
                }
                if row["enrollment_status"] == "incomplete":
                    outcome["reason"] = "incomplete_enrollment"
                elif learner_id in certified:
                    outcome["reason"] = "already_certified"
                else:
                    sp = "learner_issue"
                    conn.execute(f"SAVEPOINT {sp}")
                    try:
                        cert_id, serial = insert_certificate(
                            conn,
                            tenant_id=g.tenant["id"],
                            tenant_name=g.tenant["name"],
                            course_id=course_id,
                            learner_id=learner_id,
                            issued_dt=now,
                            tz_name=g.tenant["timezone"],
                        )
                        conn.execute(
                            """
                            INSERT INTO audit_events
                                (tenant_id, certificate_id, action, actor_admin_id,
                                 occurred_at_utc, operation_id)
                            VALUES (?, ?, 'issued', ?, ?, ?)
                            """,
                            (
                                g.tenant["id"],
                                cert_id,
                                g.actor["id"],
                                iso_utc(now),
                                operation_id,
                            ),
                        )
                        conn.execute(f"RELEASE SAVEPOINT {sp}")
                        outcome.update(
                            {
                                "status": "issued",
                                "reason": None,
                                "certificate_id": cert_id,
                                "serial_number": serial,
                            }
                        )
                        certified.add(learner_id)
                    except Exception:
                        conn.execute(f"ROLLBACK TO SAVEPOINT {sp}")
                        conn.execute(f"RELEASE SAVEPOINT {sp}")
                        outcome["status"] = "failed"
                        outcome["reason"] = "persistence_error"
                summary[outcome["status"]] += 1
                outcomes.append(outcome)
            response_payload = {
                "operation_id": operation_id,
                "idempotency_key": idempotency_key,
                "course_id": course_id,
                "course_title": course["title"],
                "outcomes": outcomes,
                "summary": summary,
            }
            conn.execute(
                "UPDATE bulk_operations SET response_json = ? WHERE id = ?",
                (
                    json.dumps(response_payload, ensure_ascii=False, separators=(",", ":")),
                    operation_id,
                ),
            )
            conn.execute("COMMIT")
            return jsonify(response_payload)
        except sqlite3.OperationalError as exc:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                return error_response(
                    503, "service_unavailable", "Database is busy; please retry"
                )
            app.logger.exception("bulk-issue failed")
            return error_response(500, "internal_error", "Internal server error")
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            app.logger.exception("bulk-issue failed")
            return error_response(500, "internal_error", "Internal server error")
        finally:
            conn.close()

    @app.post("/api/certificates/<int:cert_id>/revoke")
    def revoke_certificate(cert_id: int):
        conn = connect_db(app.config["DB_PATH"])
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT id, status FROM certificates WHERE id = ? AND tenant_id = ?",
                (cert_id, g.tenant["id"]),
            ).fetchone()
            if row is None:
                conn.execute("ROLLBACK")
                return error_response(404, "not_found", "Certificate not found")
            if row["status"] == "active":
                now = datetime.now(timezone.utc)
                now_utc = iso_utc(now)
                conn.execute(
                    """
                    UPDATE certificates
                    SET status = 'revoked', revoked_at_utc = ?
                    WHERE id = ? AND tenant_id = ? AND status = 'active'
                    """,
                    (now_utc, cert_id, g.tenant["id"]),
                )
                conn.execute(
                    """
                    INSERT INTO audit_events
                        (tenant_id, certificate_id, action, actor_admin_id,
                         occurred_at_utc, operation_id)
                    VALUES (?, ?, 'revoked', ?, ?, NULL)
                    """,
                    (g.tenant["id"], cert_id, g.actor["id"], now_utc),
                )
            conn.execute("COMMIT")
        except sqlite3.OperationalError as exc:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                return error_response(
                    503, "service_unavailable", "Database is busy; please retry"
                )
            app.logger.exception("revoke failed")
            return error_response(500, "internal_error", "Internal server error")
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            app.logger.exception("revoke failed")
            return error_response(500, "internal_error", "Internal server error")
        finally:
            conn.close()
        conn = connect_db(app.config["DB_PATH"])
        try:
            detail = fetch_certificate_detail(
                conn, cert_id, g.tenant["id"], g.tenant["timezone"]
            )
        finally:
            conn.close()
        return jsonify(detail)

    @app.get("/")
    def index():
        return send_from_directory(FRONTEND_DIR, "index.html")

    @app.get("/<path:filename>")
    def frontend_file(filename: str):
        if filename.startswith("api/"):
            return error_response(404, "not_found", "Resource not found")
        return send_from_directory(FRONTEND_DIR, filename)

    return app


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Run the Certificate Admin Console backend."
    )
    parser.add_argument(
        "--db",
        default=None,
        help="SQLite database path (default: OCEAN_AI_DB_PATH or back-end/app.db)",
    )
    return parser.parse_args(argv)


def main(argv=None) -> None:
    args = parse_args(argv)
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "5000"))
    threads = int(os.environ.get("THREADS", "8"))
    app = create_app(args.db)
    from waitress import serve

    print(
        f"Certificate Admin Console listening on http://{host}:{port} "
        f"(threads={threads}, db={app.config['DB_PATH']})"
    )
    serve(app, host=host, port=port, threads=threads)


if __name__ == "__main__":
    main()

"""Acceptance-oriented API tests for the Certificate Admin Console.

Run from the repository root with the backend virtual environment:

    back-end\\.venv\\Scripts\\python.exe -m unittest discover -s back-end\\tests -v
"""

from __future__ import annotations

import csv
import http.client
import io
import json
import socket
import sqlite3
import sys
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

TESTS_DIR = Path(__file__).resolve().parent
BACKEND_DIR = TESTS_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import generate_100k  # noqa: E402
from app import create_app  # noqa: E402

ALICE = "alice-east-token"
BOB = "bob-west-token"
UNSET = object()
CSV_HEADER = ["learner_name", "course_title", "serial_number", "issue_date"]


class LiveServer:
    def __init__(self, app, threads=8):
        from waitress.server import create_server

        self.server = create_server(app, host="127.0.0.1", port=0, threads=threads)
        self.port = self.server.effective_port
        self.thread = threading.Thread(target=self.server.run, name="test-waitress", daemon=True)
        self.thread.start()

    def close(self):
        self.server.close()
        self.thread.join(timeout=5)


def http_request(port, method, path, *, token=None, key=None, body=None, headers=None, timeout=70):
    hdrs = dict(headers or {})
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    if token is not None:
        hdrs["X-Actor-Token"] = token
    if key is not None:
        hdrs["Idempotency-Key"] = key
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", data=data, headers=hdrs, method=method
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


def http_json(port, method, path, *, token=None, key=None, body=None, headers=None, timeout=70):
    status, response_headers, payload = http_request(
        port, method, path, token=token, key=key, body=body, headers=headers, timeout=timeout
    )
    try:
        parsed = json.loads(payload.decode("utf-8"))
    except Exception:
        parsed = payload[:500].decode("utf-8", "replace")
    return status, response_headers, parsed


def remove_db_files(db_path):
    for suffix in ("", "-wal", "-shm"):
        Path(f"{db_path}{suffix}").unlink(missing_ok=True)


class ApiTestCase(unittest.TestCase):
    def setUp(self):
        self.db_path = str(TESTS_DIR / f".test-{uuid.uuid4().hex}.db")
        self.addCleanup(remove_db_files, self.db_path)
        self.app = create_app(self.db_path)
        self.client = self.app.test_client()
        courses = self.assert_json(
            self.api("GET", "/api/courses", ALICE), 200
        )["courses"]
        self.courses = courses
        self.safety_id = next(c["id"] for c in courses if c["title"] == "Safety 101")
        self.first_aid_id = next(c["id"] for c in courses if c["title"] == "First Aid 202")

    def api(self, method, path, token=ALICE, *, key=None, body=UNSET, raw=None, headers=None):
        hdrs = dict(headers or {})
        if token is not None:
            hdrs["X-Actor-Token"] = token
        if key is not None:
            hdrs["Idempotency-Key"] = key
        kwargs = {}
        if raw is not None:
            hdrs.setdefault("Content-Type", "application/json")
            kwargs["data"] = raw
        elif body is not UNSET:
            kwargs["json"] = body
        return self.client.open(path, method=method, headers=hdrs, **kwargs)

    def assert_json(self, response, status=200):
        self.assertEqual(
            response.status_code,
            status,
            f"expected {status}, got {response.status_code}: {response.get_data(as_text=True)[:500]}",
        )
        return response.get_json()

    def search(self, token, text):
        query = urllib.parse.urlencode({"search": text, "page_size": 100})
        return self.assert_json(self.api("GET", "/api/certificates?" + query, token))["items"]

    def bulk(self, token, key, course_id, raw=None, extra=None):
        body = {"course_id": course_id}
        if extra:
            body.update(extra)
        return self.api(
            "POST", "/api/certificates/bulk-issue", token, key=key, body=None if raw else body, raw=raw
        )

    def scalar(self, sql, params=()):
        conn = sqlite3.connect(self.db_path)
        try:
            return conn.execute(sql, params).fetchone()[0]
        finally:
            conn.close()

    def rows(self, sql, params=()):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            return [dict(row) for row in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()

    def tenant_id(self, name):
        return self.scalar("SELECT id FROM tenants WHERE name = ?", (name,))


class SeedAndAuthTests(ApiTestCase):
    def test_auth_required_for_api_and_export(self):
        before_certs = self.scalar("SELECT COUNT(*) FROM certificates")
        before_audits = self.scalar("SELECT COUNT(*) FROM audit_events")
        for path in ("/api/certificates", "/api/certificates/export"):
            body = self.assert_json(self.api("GET", path, None), 401)
            self.assertEqual(body["error"]["code"], "unauthorized")
            body = self.assert_json(self.api("GET", path, "invalid-token"), 401)
            self.assertEqual(body["error"]["code"], "unauthorized")
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM certificates"), before_certs)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM audit_events"), before_audits)

    def test_seed_data_and_shared_course_catalog(self):
        alice_me = self.assert_json(self.api("GET", "/api/me", ALICE))
        bob_me = self.assert_json(self.api("GET", "/api/me", BOB))
        self.assertEqual(alice_me["admin"]["email"], "alice@east.test")
        self.assertEqual(alice_me["tenant"], {"id": alice_me["tenant"]["id"], "name": "East", "timezone": "Australia/Sydney"})
        self.assertEqual(bob_me["admin"]["email"], "bob@west.test")
        self.assertEqual(bob_me["tenant"]["name"], "West")
        self.assertEqual(bob_me["tenant"]["timezone"], "Australia/Perth")

        alice_courses = self.assert_json(self.api("GET", "/api/courses", ALICE))["courses"]
        bob_courses = self.assert_json(self.api("GET", "/api/courses", BOB))["courses"]
        self.assertEqual(alice_courses, bob_courses)
        self.assertEqual([c["title"] for c in alice_courses], ["Safety 101", "First Aid 202"])
        columns = [row["name"] for row in self.rows("PRAGMA table_info(courses)")]
        self.assertNotIn("tenant_id", columns)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM courses"), 2)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM tenants"), 2)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM admins"), 2)

        east_id = self.tenant_id("East")
        west_id = self.tenant_id("West")
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM certificates WHERE tenant_id = ?", (east_id,)), 1)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM certificates WHERE tenant_id = ?", (west_id,)), 1)
        self.assertEqual(
            self.scalar(
                "SELECT COUNT(*) FROM learners WHERE tenant_id = ? AND name = 'Alex Lee'", (east_id,)
            ),
            1,
        )
        self.assertEqual(
            self.scalar(
                "SELECT COUNT(*) FROM learners WHERE tenant_id = ? AND name = 'Alex Lee'", (west_id,)
            ),
            1,
        )
        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM courses WHERE title LIKE 'Load Course%'"), 0
        )
        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM learners WHERE name = 'Load Learner'"), 0
        )
        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM certificates WHERE serial_number LIKE 'LOAD-%'"), 0
        )

        east_statuses = {
            row["name"]: row["status"]
            for row in self.rows(
                """
                SELECT l.name, e.status
                FROM enrollments e JOIN learners l ON l.id = e.learner_id
                WHERE e.tenant_id = ? AND e.course_id = ?
                """,
                (east_id, self.safety_id),
            )
        }
        self.assertEqual(
            east_statuses,
            {
                "Alex Lee": "completed",
                "Priya Nair": "completed",
                "Omar Haddad": "incomplete",
                "Mei Chen": "completed",
            },
        )
        east_certs = self.rows(
            """
            SELECT l.name AS learner_name, c.serial_number, c.issued_at_utc,
                   c.issued_local_date, c.status
            FROM certificates c JOIN learners l ON l.id = c.learner_id
            WHERE c.tenant_id = ?
            """,
            (east_id,),
        )
        self.assertEqual(len(east_certs), 1)
        self.assertEqual(east_certs[0]["learner_name"], "Mei Chen")
        self.assertEqual(east_certs[0]["issued_at_utc"], "2026-01-10T13:30:00Z")
        self.assertEqual(east_certs[0]["issued_local_date"], "2026-01-11")
        self.assertEqual(
            self.scalar(
                "SELECT COUNT(*) FROM audit_events WHERE tenant_id = ? AND action = 'issued'",
                (east_id,),
            ),
            1,
        )
        self.assertEqual(
            self.scalar(
                "SELECT COUNT(*) FROM audit_events WHERE tenant_id = ? AND action = 'issued'",
                (west_id,),
            ),
            1,
        )

    def test_frontend_is_served_without_build(self):
        for path, expected in (
            ("/", b'id="app"'),
            ("/app.js", b"const { createApp } = Vue"),
            ("/styles.css", b".layout"),
            ("/vendor/vue.global.prod.js", b"Vue"),
        ):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200, path)
            self.assertIn(expected, response.data, path)
            response.close()


class IsolationTests(ApiTestCase):
    def test_list_and_export_are_tenant_isolated(self):
        self.assertEqual(self.assert_json(self.bulk(ALICE, "iso-east-1", self.safety_id))["summary"]["issued"], 2)
        self.assertEqual(self.assert_json(self.bulk(BOB, "iso-west-1", self.safety_id))["summary"]["issued"], 2)

        bob_alex = self.search(BOB, "Alex Lee")
        self.assertEqual(len(bob_alex), 1)
        self.assertEqual(bob_alex[0]["learner_name"], "Alex Lee")
        self.assertTrue(bob_alex[0]["serial_number"].startswith("CERT-W-"))

        bob_all = self.assert_json(
            self.api("GET", "/api/certificates?page_size=100", BOB)
        )["items"]
        east_all = self.assert_json(
            self.api("GET", "/api/certificates?page_size=100", ALICE)
        )["items"]
        self.assertEqual({item["learner_name"] for item in bob_all}, {"Alex Lee", "Jordan Kim", "Noah Williams"})
        self.assertEqual({item["learner_name"] for item in east_all}, {"Alex Lee", "Priya Nair", "Mei Chen"})
        for item in bob_all:
            self.assertTrue(item["serial_number"].startswith("CERT-W-"))
        for item in east_all:
            self.assertTrue(item["serial_number"].startswith("CERT-E-"))

        export = self.api("GET", "/api/certificates/export?sort=issue_date&order=asc", BOB)
        self.assertEqual(export.status_code, 200)
        rows = list(csv.reader(io.StringIO(export.data.decode("utf-8"))))
        self.assertEqual(rows[0], CSV_HEADER)
        self.assertEqual(len(rows) - 1, len(bob_all))
        exported_serials = {row[2] for row in rows[1:]}
        self.assertEqual(exported_serials, {item["serial_number"] for item in bob_all})
        self.assertFalse(any("Mei Chen" == row[0] or "Priya Nair" == row[0] for row in rows[1:]))

    def test_cross_tenant_detail_and_revoke_are_404(self):
        east_cert = self.search(ALICE, "Mei Chen")[0]
        east_id = self.tenant_id("East")
        before_audits = self.scalar("SELECT COUNT(*) FROM audit_events WHERE tenant_id = ?", (east_id,))
        before_revoked = self.scalar(
            "SELECT COUNT(*) FROM audit_events WHERE certificate_id = ? AND action = 'revoked'",
            (east_cert["id"],),
        )
        detail = self.assert_json(self.api("GET", f"/api/certificates/{east_cert['id']}", BOB), 404)
        self.assertEqual(detail["error"]["code"], "not_found")
        revoked = self.assert_json(
            self.api("POST", f"/api/certificates/{east_cert['id']}/revoke", BOB), 404
        )
        self.assertEqual(revoked["error"]["code"], "not_found")
        self.assertEqual(
            self.scalar(
                "SELECT status FROM certificates WHERE id = ?", (east_cert["id"],)
            ),
            "active",
        )
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM audit_events WHERE tenant_id = ?", (east_id,)), before_audits)
        self.assertEqual(
            self.scalar(
                "SELECT COUNT(*) FROM audit_events WHERE certificate_id = ? AND action = 'revoked'",
                (east_cert["id"],),
            ),
            before_revoked,
        )

    def test_cross_tenant_bulk_extra_tenant_id_is_rejected(self):
        east_id = self.tenant_id("East")
        east_certs = self.scalar("SELECT COUNT(*) FROM certificates WHERE tenant_id = ?", (east_id,))
        east_audits = self.scalar("SELECT COUNT(*) FROM audit_events WHERE tenant_id = ?", (east_id,))
        west_id = self.tenant_id("West")
        west_certs = self.scalar("SELECT COUNT(*) FROM certificates WHERE tenant_id = ?", (west_id,))
        west_audits = self.scalar("SELECT COUNT(*) FROM audit_events WHERE tenant_id = ?", (west_id,))

        rejected = self.assert_json(
            self.bulk(BOB, "cross-1", self.safety_id, extra={"tenant_id": east_id}), 400
        )
        self.assertEqual(rejected["error"]["code"], "bad_request")
        self.assertEqual(
            self.scalar(
                "SELECT COUNT(*) FROM bulk_operations WHERE tenant_id = ? AND idempotency_key = 'cross-1'",
                (west_id,),
            ),
            0,
        )
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM certificates WHERE tenant_id = ?", (east_id,)), east_certs)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM audit_events WHERE tenant_id = ?", (east_id,)), east_audits)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM certificates WHERE tenant_id = ?", (west_id,)), west_certs)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM audit_events WHERE tenant_id = ?", (west_id,)), west_audits)

        accepted = self.assert_json(self.bulk(BOB, "cross-2", self.safety_id), 200)
        self.assertEqual(accepted["summary"], {"issued": 2, "skipped": 2, "failed": 0})
        reasons = {o["learner_name"]: o["reason"] for o in accepted["outcomes"] if o["status"] == "skipped"}
        self.assertEqual(reasons, {"Sam Patel": "incomplete_enrollment", "Noah Williams": "already_certified"})
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM certificates WHERE tenant_id = ?", (west_id,)), 3)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM certificates WHERE tenant_id = ?", (east_id,)), 1)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM audit_events WHERE tenant_id = ?", (east_id,)), 1)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM audit_events WHERE tenant_id = ?", (west_id,)), 3)
        self.assertEqual(
            self.scalar(
                "SELECT COUNT(*) FROM bulk_operations WHERE tenant_id = ? AND idempotency_key = 'cross-2'",
                (west_id,),
            ),
            1,
        )


class ListAndTimezoneTests(ApiTestCase):
    def test_search_pagination_fields_and_empty(self):
        self.assert_json(self.bulk(ALICE, "list-1", self.safety_id), 200)
        page1_resp = self.assert_json(
            self.api(
                "GET",
                "/api/certificates?page=1&page_size=2&sort=serial_number&order=asc",
                ALICE,
            )
        )
        page2_resp = self.assert_json(
            self.api(
                "GET",
                "/api/certificates?page=2&page_size=2&sort=serial_number&order=asc",
                ALICE,
            )
        )
        self.assertEqual(page1_resp["total"], 3)
        self.assertEqual(page1_resp["total_pages"], 2)
        self.assertEqual(len(page1_resp["items"]), 2)
        self.assertEqual(len(page2_resp["items"]), 1)
        self.assertEqual(
            {item["id"] for item in page1_resp["items"]}
            & {item["id"] for item in page2_resp["items"]},
            set(),
        )
        expected_fields = {
            "id",
            "serial_number",
            "learner_id",
            "learner_name",
            "course_id",
            "course_title",
            "issued_at_utc",
            "issued_at_local",
            "issue_date_local",
            "status",
        }
        for item in page1_resp["items"] + page2_resp["items"]:
            self.assertEqual(set(item), expected_fields)
            self.assertEqual(item["course_title"], "Safety 101")
        self.assertEqual(
            [i["serial_number"] for i in page1_resp["items"] + page2_resp["items"]],
            sorted(i["serial_number"] for i in page1_resp["items"] + page2_resp["items"]),
        )

        alex = self.search(ALICE, "alex")
        self.assertEqual(len(alex), 1)
        self.assertEqual(alex[0]["learner_name"], "Alex Lee")
        substring = alex[0]["serial_number"][-6:]
        self.assertEqual([i["id"] for i in self.search(ALICE, substring)], [alex[0]["id"]])

        empty = self.assert_json(
            self.api("GET", "/api/certificates?search=zzzz-no-match", ALICE), 200
        )
        self.assertEqual(empty["items"], [])
        self.assertEqual(empty["total"], 0)
        self.assertEqual(empty["total_pages"], 0)

    def test_sort_ties_and_parameters(self):
        self.assert_json(self.bulk(ALICE, "list-2", self.safety_id), 200)
        asc = self.assert_json(
            self.api("GET", "/api/certificates?sort=course_title&order=asc&page_size=100", ALICE)
        )["items"]
        desc = self.assert_json(
            self.api("GET", "/api/certificates?sort=course_title&order=desc&page_size=100", ALICE)
        )["items"]
        self.assertEqual([i["id"] for i in asc], sorted(i["id"] for i in asc))
        self.assertEqual([i["id"] for i in desc], sorted(i["id"] for i in desc))
        self.assertEqual(asc, desc)

        by_name = self.assert_json(
            self.api("GET", "/api/certificates?sort=learner_name&order=asc&page_size=100", ALICE)
        )["items"]
        self.assertEqual([i["learner_name"] for i in by_name], sorted(i["learner_name"] for i in by_name))
        repeat = self.assert_json(
            self.api("GET", "/api/certificates?sort=course_title&order=asc&page_size=100", ALICE)
        )["items"]
        self.assertEqual([i["id"] for i in repeat], [i["id"] for i in asc])

        for query in (
            "page=0",
            "page=abc",
            "page_size=0",
            "page_size=101",
            "sort=unknown",
            "order=sideways",
        ):
            body = self.assert_json(self.api("GET", f"/api/certificates?{query}", ALICE), 400)
            self.assertEqual(body["error"]["code"], "bad_request")
        beyond = self.assert_json(
            self.api("GET", "/api/certificates?page=999&page_size=20", ALICE)
        )
        self.assertEqual(beyond["items"], [])
        self.assertEqual(beyond["total"], 3)

    def test_local_time_in_detail_list_and_export(self):
        east_cert = self.search(ALICE, "Mei Chen")[0]
        west_cert = self.search(BOB, "Noah Williams")[0]
        east_detail = self.assert_json(self.api("GET", f"/api/certificates/{east_cert['id']}", ALICE))
        west_detail = self.assert_json(self.api("GET", f"/api/certificates/{west_cert['id']}", BOB))
        self.assertEqual(
            {
                key: east_detail[key]
                for key in ("issued_at_utc", "issued_at_local", "issue_date_local", "status")
            },
            {
                "issued_at_utc": "2026-01-10T13:30:00Z",
                "issued_at_local": "2026-01-11 00:30",
                "issue_date_local": "2026-01-11",
                "status": "active",
            },
        )
        self.assertEqual(east_detail["learner"]["name"], "Mei Chen")
        self.assertEqual(east_detail["course"]["title"], "Safety 101")
        self.assertEqual(west_detail["issued_at_utc"], "2026-01-10T13:30:00Z")
        self.assertEqual(west_detail["issued_at_local"], "2026-01-10 21:30")
        self.assertEqual(west_detail["issue_date_local"], "2026-01-10")
        self.assertIsNone(east_detail["revoked_at_utc"])
        self.assertIsNone(east_detail["revoked_at_local"])

        self.assertEqual(east_cert["issue_date_local"], "2026-01-11")
        self.assertEqual(east_cert["issued_at_local"], "2026-01-11 00:30")
        self.assertEqual(west_cert["issue_date_local"], "2026-01-10")
        self.assertEqual(west_cert["issued_at_local"], "2026-01-10 21:30")

        for token, search_text, expected_date in (
            (ALICE, "Mei Chen", "2026-01-11"),
            (BOB, "Noah Williams", "2026-01-10"),
        ):
            export = self.api(
                "GET",
                "/api/certificates/export?" + urllib.parse.urlencode(
                    {"search": search_text, "sort": "issue_date", "order": "desc"}
                ),
                token,
            )
            rows = list(csv.reader(io.StringIO(export.data.decode("utf-8"))))
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[1][3], expected_date)


class BulkIssueTests(ApiTestCase):
    def test_normal_bulk_issue_outcomes_and_audits(self):
        response = self.assert_json(self.bulk(ALICE, "a4-key-1", self.safety_id), 200)
        self.assertIsInstance(response["operation_id"], int)
        self.assertEqual(response["course_id"], self.safety_id)
        self.assertEqual(response["course_title"], "Safety 101")
        self.assertEqual(response["summary"], {"issued": 2, "skipped": 2, "failed": 0})
        outcomes = response["outcomes"]
        self.assertEqual(
            [o["learner_name"] for o in outcomes],
            ["Alex Lee", "Priya Nair", "Omar Haddad", "Mei Chen"],
        )
        self.assertEqual([o["learner_id"] for o in outcomes], sorted(o["learner_id"] for o in outcomes))
        for name in ("Alex Lee", "Priya Nair"):
            outcome = next(o for o in outcomes if o["learner_name"] == name)
            self.assertEqual(outcome["status"], "issued")
            self.assertIsNone(outcome["reason"])
            self.assertTrue(outcome["certificate_id"])
            self.assertTrue(outcome["serial_number"])
            detail = self.assert_json(
                self.api("GET", f"/api/certificates/{outcome['certificate_id']}", ALICE)
            )
            self.assertEqual(detail["learner"]["name"], name)
            self.assertEqual(detail["status"], "active")
        omar = next(o for o in outcomes if o["learner_name"] == "Omar Haddad")
        self.assertEqual((omar["status"], omar["reason"]), ("skipped", "incomplete_enrollment"))
        mei = next(o for o in outcomes if o["learner_name"] == "Mei Chen")
        self.assertEqual((mei["status"], mei["reason"]), ("skipped", "already_certified"))
        east_id = self.tenant_id("East")
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM certificates WHERE tenant_id = ?", (east_id,)), 3)
        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM audit_events WHERE tenant_id = ? AND action = 'issued'", (east_id,)),
            3,
        )
        for name in ("Alex Lee", "Priya Nair"):
            cert_id = next(o["certificate_id"] for o in outcomes if o["learner_name"] == name)
            audit = self.rows(
                "SELECT action, actor_admin_id, tenant_id FROM audit_events WHERE certificate_id = ?",
                (cert_id,),
            )
            self.assertEqual(audit, [{"action": "issued", "actor_admin_id": 1, "tenant_id": east_id}])
        unsplash = self.rows(
            "SELECT c.id FROM certificates c JOIN learners l ON l.id = c.learner_id WHERE l.name = 'Omar Haddad'"
        )
        self.assertEqual(unsplash, [])

    def test_invalid_idempotency_key(self):
        before_ops = self.scalar("SELECT COUNT(*) FROM bulk_operations")
        before_certs = self.scalar("SELECT COUNT(*) FROM certificates")
        for key in (None, "   ", "x" * 256):
            body = self.assert_json(self.bulk(ALICE, key, self.safety_id), 400)
            self.assertEqual(body["error"]["code"], "bad_request")
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM bulk_operations"), before_ops)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM certificates"), before_certs)

    def test_sequential_replay_returns_same_result(self):
        first_resp = self.bulk(ALICE, "a2-seq-1", self.first_aid_id)
        first = self.assert_json(first_resp, 200)
        second = self.assert_json(self.bulk(ALICE, "a2-seq-1", self.first_aid_id), 200)
        self.assertEqual(first, second)
        self.assertEqual(first["summary"], {"issued": 1, "skipped": 0, "failed": 0})
        east_id = self.tenant_id("East")
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM certificates WHERE tenant_id = ?", (east_id,)), 2)
        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM audit_events WHERE tenant_id = ? AND action = 'issued'", (east_id,)),
            2,
        )
        self.assertEqual(
            self.scalar(
                "SELECT COUNT(*) FROM bulk_operations WHERE tenant_id = ? AND idempotency_key = 'a2-seq-1'",
                (east_id,),
            ),
            1,
        )

    def test_key_conflicts_and_canonical_payload(self):
        first = self.assert_json(self.bulk(ALICE, "a3-payload-1", self.first_aid_id), 200)
        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM certificates WHERE tenant_id = ? AND course_id = ?", (self.tenant_id("East"), self.first_aid_id)),
            1,
        )

        conflict_course = self.assert_json(
            self.bulk(ALICE, "a3-payload-1", self.safety_id), 409
        )
        self.assertEqual(conflict_course["error"]["code"], "idempotency_conflict")

        conflict_extra = self.assert_json(
            self.bulk(ALICE, "a3-payload-1", self.first_aid_id, extra={"note": "changed"}), 409
        )
        self.assertEqual(conflict_extra["error"]["code"], "idempotency_conflict")

        raw_equivalent = ("{ \"course_id\" : %d }" % self.first_aid_id).encode("utf-8")
        canonical = self.assert_json(
            self.bulk(ALICE, "a3-payload-1", self.first_aid_id, raw=raw_equivalent), 200
        )
        self.assertEqual(canonical, first)

        fresh_extra = self.assert_json(
            self.bulk(ALICE, "a3-extra-1", self.first_aid_id, extra={"note": "changed"}), 400
        )
        self.assertEqual(fresh_extra["error"]["code"], "bad_request")
        east_id = self.tenant_id("East")
        self.assertEqual(
            self.rows(
                "SELECT idempotency_key FROM bulk_operations WHERE tenant_id = ? ORDER BY id",
                (east_id,),
            ),
            [{"idempotency_key": "a3-payload-1"}],
        )
        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM certificates WHERE tenant_id = ?", (east_id,)),
            2,
        )

    def test_new_key_skips_already_certified(self):
        self.assert_json(self.bulk(ALICE, "iss-1", self.safety_id), 200)
        second = self.assert_json(self.bulk(ALICE, "iss-3-key", self.safety_id), 200)
        self.assertEqual(second["summary"], {"issued": 0, "skipped": 4, "failed": 0})
        reasons = {o["learner_name"]: o["reason"] for o in second["outcomes"]}
        self.assertEqual(
            reasons,
            {
                "Alex Lee": "already_certified",
                "Priya Nair": "already_certified",
                "Omar Haddad": "incomplete_enrollment",
                "Mei Chen": "already_certified",
            },
        )
        self.assertNotEqual(second["operation_id"], 1)
        east_id = self.tenant_id("East")
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM certificates WHERE tenant_id = ?", (east_id,)), 3)
        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM bulk_operations WHERE tenant_id = ?", (east_id,)),
            2,
        )

    def test_body_validation_creates_no_operations(self):
        cases = [
            ({"course_id": self.safety_id, "extra": 1}, 400),
            ({"course_id": True}, 400),
            ({"course_id": str(self.safety_id)}, 400),
            ({}, 400),
            ({"course_id": 999999}, 404),
        ]
        for index, (body, status) in enumerate(cases):
            response = self.assert_json(
                self.api(
                    "POST",
                    "/api/certificates/bulk-issue",
                    ALICE,
                    key=f"bad-body-{index}",
                    body=body,
                ),
                status,
            )
            self.assertIn("error", response)
        invalid_json = self.assert_json(
            self.api("POST", "/api/certificates/bulk-issue", ALICE, key="bad-json", raw=b"{not-json"), 400
        )
        self.assertEqual(invalid_json["error"]["code"], "bad_request")
        array_body = self.assert_json(
            self.api("POST", "/api/certificates/bulk-issue", ALICE, key="bad-array", body=[1]), 400
        )
        self.assertEqual(array_body["error"]["code"], "bad_request")
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM bulk_operations"), 0)

    def test_idempotency_keys_are_per_tenant(self):
        east = self.assert_json(self.bulk(ALICE, "shared-key", self.safety_id), 200)
        west = self.assert_json(self.bulk(BOB, "shared-key", self.safety_id), 200)
        self.assertEqual(east["summary"], {"issued": 2, "skipped": 2, "failed": 0})
        self.assertEqual(west["summary"], {"issued": 2, "skipped": 2, "failed": 0})
        self.assertNotEqual(east["operation_id"], west["operation_id"])
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM bulk_operations"), 2)


class RevokeAndExportTests(ApiTestCase):
    def test_revoke_is_idempotent_and_audited(self):
        east_cert = self.search(ALICE, "Mei Chen")[0]
        east_id = self.tenant_id("East")
        self.assertEqual(
            self.scalar(
                "SELECT COUNT(*) FROM audit_events WHERE certificate_id = ? AND action = 'revoked'",
                (east_cert["id"],),
            ),
            0,
        )
        first = self.assert_json(
            self.api("POST", f"/api/certificates/{east_cert['id']}/revoke", ALICE), 200
        )
        second = self.assert_json(
            self.api("POST", f"/api/certificates/{east_cert['id']}/revoke", ALICE), 200
        )
        self.assertEqual(first["status"], "revoked")
        self.assertEqual(second["status"], "revoked")
        self.assertTrue(first["revoked_at_utc"])
        self.assertEqual(first["revoked_at_utc"], second["revoked_at_utc"])
        self.assertEqual(first["revoked_at_local"], second["revoked_at_local"])
        revoked_dt = datetime.fromisoformat(first["revoked_at_utc"].replace("Z", "+00:00"))
        expected_local = revoked_dt.astimezone(ZoneInfo("Australia/Sydney")).strftime("%Y-%m-%d %H:%M")
        self.assertEqual(first["revoked_at_local"], expected_local)
        detail = self.assert_json(self.api("GET", f"/api/certificates/{east_cert['id']}", ALICE))
        self.assertEqual(detail["status"], "revoked")
        self.assertEqual(detail["revoked_at_utc"], first["revoked_at_utc"])
        audit = self.rows(
            """
            SELECT action, actor_admin_id, tenant_id, occurred_at_utc
            FROM audit_events WHERE certificate_id = ? ORDER BY action
            """,
            (east_cert["id"],),
        )
        self.assertEqual(
            [row["action"] for row in audit], ["issued", "revoked"]
        )
        revoked_row = next(row for row in audit if row["action"] == "revoked")
        self.assertEqual(revoked_row["tenant_id"], east_id)
        self.assertEqual(revoked_row["actor_admin_id"], 1)
        self.assertEqual(revoked_row["occurred_at_utc"], first["revoked_at_utc"])
        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM audit_events WHERE tenant_id = ?", (east_id,)),
            2,
        )

    def test_audit_summary_matches_operations(self):
        bulk = self.assert_json(self.bulk(ALICE, "audit-1", self.safety_id), 200)
        self.assert_json(self.bulk(ALICE, "audit-1", self.safety_id), 200)
        new_ids = [o["certificate_id"] for o in bulk["outcomes"] if o["status"] == "issued"]
        self.assertEqual(len(new_ids), 2)
        self.assert_json(self.api("POST", f"/api/certificates/{new_ids[0]}/revoke", ALICE), 200)
        self.assert_json(self.api("POST", f"/api/certificates/{new_ids[0]}/revoke", ALICE), 200)
        east_id = self.tenant_id("East")
        totals = {
            row["action"]: row["count"]
            for row in self.rows(
                "SELECT action, COUNT(*) AS count FROM audit_events WHERE tenant_id = ? GROUP BY action",
                (east_id,),
            )
        }
        self.assertEqual(totals, {"issued": 3, "revoked": 1})
        per_cert = self.rows(
            "SELECT certificate_id, action, COUNT(*) AS count FROM audit_events WHERE tenant_id = ? GROUP BY certificate_id, action",
            (east_id,),
        )
        for row in per_cert:
            self.assertEqual(row["count"], 1)
        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM certificates WHERE tenant_id = ?", (east_id,)), 3
        )

    def test_export_format_search_sort_and_escaping(self):
        self.assert_json(self.bulk(ALICE, "exp-1", self.safety_id), 200)
        all_rows = self.assert_json(
            self.api("GET", "/api/certificates?sort=issue_date&order=asc&page_size=100", ALICE)
        )["items"]
        export = self.api(
            "GET", "/api/certificates/export?sort=issue_date&order=asc", ALICE
        )
        self.assertEqual(export.status_code, 200)
        self.assertEqual(export.headers["Content-Type"], "text/csv; charset=utf-8")
        self.assertEqual(
            export.headers["Content-Disposition"], 'attachment; filename="certificates.csv"'
        )
        raw = export.data
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
        self.assertIn(b"\r\n", raw)
        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))
        parsed = list(csv.reader(io.StringIO(raw.decode("utf-8"), newline="")))
        self.assertEqual(parsed[0], CSV_HEADER)
        expected = [
            [item["learner_name"], item["course_title"], item["serial_number"], item["issue_date_local"]]
            for item in all_rows
        ]
        self.assertEqual(parsed[1:], expected)

        alex_export = self.api(
            "GET", "/api/certificates/export?search=Alex&sort=learner_name&order=asc", ALICE
        )
        alex_rows = list(csv.reader(io.StringIO(alex_export.data.decode("utf-8"))))
        self.assertEqual(len(alex_rows), 2)
        self.assertEqual(alex_rows[1][0], "Alex Lee")

        again = self.api("GET", "/api/certificates/export?sort=course_title&order=asc", ALICE)
        repeated = self.api("GET", "/api/certificates/export?sort=course_title&order=asc", ALICE)
        self.assertEqual(again.data, repeated.data)
        repeated_rows = list(csv.reader(io.StringIO(again.data.decode("utf-8"))))
        self.assertEqual(
            [row[2] for row in repeated_rows[1:]],
            [row["serial_number"] for row in sorted(all_rows, key=lambda item: (item["course_title"], item["id"]))],
        )

        # Optional QA fixture: a name requiring CSV quoting.
        conn = sqlite3.connect(self.db_path)
        try:
            east_id = self.tenant_id("East")
            conn.execute(
                "INSERT INTO learners (tenant_id, name) VALUES (?, ?)",
                (east_id, 'Lee, "A"'),
            )
            learner_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute(
                """
                INSERT INTO certificates
                    (tenant_id, course_id, learner_id, serial_number,
                     issued_at_utc, issued_local_date, status, revoked_at_utc)
                VALUES (?, ?, ?, 'CERT-E-ESCAPE001',
                        '2026-01-10T13:30:00Z', '2026-01-11', 'active', NULL)
                """,
                (east_id, self.safety_id, learner_id),
            )
            conn.commit()
        finally:
            conn.close()
        escaped = self.api(
            "GET",
            "/api/certificates/export?" + urllib.parse.urlencode({"search": 'Lee, "A"'}),
            ALICE,
        )
        escaped_rows = list(csv.reader(io.StringIO(escaped.data.decode("utf-8"))))
        self.assertEqual(len(escaped_rows), 2)
        self.assertEqual(escaped_rows[1][0], 'Lee, "A"')
        self.assertEqual(escaped_rows[1][1], "Safety 101")
        self.assertEqual(escaped_rows[1][2], "CERT-E-ESCAPE001")
        self.assertEqual(escaped_rows[1][3], "2026-01-11")
        self.assertIn(b'"Lee, ""A"""', escaped.data)


class ConcurrencyTests(ApiTestCase):
    def setUp(self):
        super().setUp()
        self.server = LiveServer(self.app, threads=8)
        self.addCleanup(self.server.close)

    @staticmethod
    def run_concurrently(functions):
        barrier = threading.Barrier(len(functions))

        def make_call(function):
            def call():
                barrier.wait(timeout=10)
                return function()

            return call

        with ThreadPoolExecutor(max_workers=len(functions)) as executor:
            futures = [executor.submit(make_call(function)) for function in functions]
            return [future.result(timeout=30) for future in futures]

    def test_concurrent_same_key(self):
        path = "/api/certificates/bulk-issue"
        results = self.run_concurrently(
            [
                lambda: http_json(
                    self.server.port,
                    "POST",
                    path,
                    token=ALICE,
                    key="a2-conc-1",
                    body={"course_id": self.first_aid_id},
                )
                for _ in range(5)
            ]
        )
        self.assertTrue(all(status == 200 for status, _, _ in results), results)
        first_body = results[0][2]
        self.assertTrue(all(body == first_body for _, _, body in results))
        east_id = self.tenant_id("East")
        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM certificates WHERE tenant_id = ?", (east_id,)),
            2,
        )
        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM audit_events WHERE tenant_id = ? AND action = 'issued'", (east_id,)),
            2,
        )
        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM bulk_operations WHERE tenant_id = ? AND idempotency_key = 'a2-conc-1'", (east_id,)),
            1,
        )
        cert_id = next(o["certificate_id"] for o in first_body["outcomes"] if o["status"] == "issued")
        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM audit_events WHERE certificate_id = ?", (cert_id,)),
            1,
        )

    def test_concurrent_different_keys_same_course(self):
        path = "/api/certificates/bulk-issue"
        results = self.run_concurrently(
            [
                lambda key=key: http_json(
                    self.server.port,
                    "POST",
                    path,
                    token=ALICE,
                    key=key,
                    body={"course_id": self.first_aid_id},
                )
                for key in ("iss-4-a", "iss-4-b")
            ]
        )
        self.assertTrue(all(status == 200 for status, _, _ in results), results)
        issued_total = 0
        statuses = []
        for _, _, body in results:
            issued_total += body["summary"]["issued"]
            sofia = next(o for o in body["outcomes"] if o["learner_name"] == "Sofia Rossi")
            statuses.append((sofia["status"], sofia["reason"]))
        self.assertEqual(issued_total, 1)
        self.assertEqual(
            sorted(statuses, key=lambda item: item[0] == "issued"),
            [("skipped", "already_certified"), ("issued", None)],
        )
        east_id = self.tenant_id("East")
        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM certificates WHERE tenant_id = ? AND course_id = ?", (east_id, self.first_aid_id)),
            1,
        )
        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM bulk_operations WHERE tenant_id = ? AND idempotency_key IN ('iss-4-a','iss-4-b')", (east_id,)),
            2,
        )

    def test_concurrent_revoke_writes_one_audit(self):
        issued = self.assert_json(self.bulk(ALICE, "a7-conc-setup", self.first_aid_id), 200)
        cert_id = next(o["certificate_id"] for o in issued["outcomes"] if o["status"] == "issued")
        path = f"/api/certificates/{cert_id}/revoke"
        results = self.run_concurrently(
            [lambda: http_json(self.server.port, "POST", path, token=ALICE) for _ in range(5)]
        )
        self.assertTrue(all(status == 200 for status, _, _ in results), results)
        bodies = [body for _, _, body in results]
        self.assertTrue(all(body["status"] == "revoked" for body in bodies))
        self.assertEqual(len({body["revoked_at_utc"] for body in bodies}), 1)
        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM audit_events WHERE certificate_id = ? AND action = 'revoked'", (cert_id,)),
            1,
        )
        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM audit_events WHERE certificate_id = ? AND action = 'issued'", (cert_id,)),
            1,
        )


class LargeDataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db_path = str(TESTS_DIR / f".test-large-{uuid.uuid4().hex}.db")
        cls.server = None
        try:
            cls.app = create_app(cls.db_path)
            cls.server = LiveServer(cls.app, threads=8)
            cls.summary = generate_100k.generate("East", 100000, cls.db_path)
        except Exception:
            if cls.server is not None:
                cls.server.close()
            remove_db_files(cls.db_path)
            raise

    @classmethod
    def tearDownClass(cls):
        cls.server.close()
        remove_db_files(cls.db_path)

    def scalar(self, sql, params=()):
        conn = sqlite3.connect(self.db_path)
        try:
            return conn.execute(sql, params).fetchone()[0]
        finally:
            conn.close()

    def query(self, sql, params=()):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            return [tuple(row) for row in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()

    def test_generated_dataset(self):
        east_id = self.scalar("SELECT id FROM tenants WHERE name = 'East'")
        west_id = self.scalar("SELECT id FROM tenants WHERE name = 'West'")
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM certificates WHERE tenant_id = ?", (east_id,)), 100001)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM certificates WHERE tenant_id = ?", (west_id,)), 1)
        self.assertEqual(
            self.scalar(
                "SELECT COUNT(*) FROM certificates WHERE tenant_id = ? AND serial_number LIKE 'LOAD-E-%'",
                (east_id,),
            ),
            100000,
        )
        self.assertEqual(
            self.scalar(
                "SELECT COUNT(*) FROM certificates c JOIN learners l ON l.id = c.learner_id WHERE c.tenant_id = ? AND l.name = 'Load Learner'",
                (east_id,),
            ),
            100000,
        )
        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM learners WHERE tenant_id = ? AND name = 'Load Learner'", (east_id,)),
            1000,
        )
        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM courses WHERE title LIKE 'Load Course%'"),
            100,
        )
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM courses"), 102)
        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM audit_events WHERE tenant_id = ? AND action = 'issued'", (east_id,)),
            100001,
        )
        self.assertEqual(
            self.scalar(
                "SELECT COUNT(*) FROM certificates c JOIN learners l ON l.id = c.learner_id WHERE c.tenant_id = ? AND l.name = 'Load Learner' AND c.issued_local_date BETWEEN '2026-02-01' AND '2026-02-10'",
                (east_id,),
            ),
            100000,
        )
        self.assertEqual(
            self.scalar("SELECT COUNT(DISTINCT issued_local_date) FROM certificates WHERE tenant_id = ? AND serial_number LIKE 'LOAD-E-%'", (east_id,)),
            10,
        )
        self.assertEqual(
            self.scalar("SELECT COUNT(DISTINCT course_id) FROM certificates WHERE tenant_id = ? AND serial_number LIKE 'LOAD-E-%'", (east_id,)),
            100,
        )
        self.assertEqual(
            self.scalar("SELECT MIN(serial_number) FROM certificates WHERE tenant_id = ? AND serial_number LIKE 'LOAD-E-%'", (east_id,)),
            "LOAD-E-000001",
        )
        self.assertEqual(
            self.scalar("SELECT MAX(serial_number) FROM certificates WHERE tenant_id = ? AND serial_number LIKE 'LOAD-E-%'", (east_id,)),
            "LOAD-E-100000",
        )
        self.assertEqual(
            self.scalar("SELECT COUNT(DISTINCT serial_number) FROM certificates"), 100002
        )
        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM learners WHERE tenant_id = ? AND name = 'Load Learner'", (west_id,)),
            0,
        )
        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM certificates WHERE tenant_id = ? AND serial_number LIKE 'LOAD-W-%'", (west_id,)),
            0,
        )
        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM certificates c JOIN learners l ON l.id = c.learner_id WHERE l.name = 'Mei Chen' AND c.tenant_id = ?", (east_id,)),
            1,
        )
        status, _, courses = http_json(
            self.server.port, "GET", "/api/courses", token=BOB
        )
        self.assertEqual(status, 200)
        titles = [course["title"] for course in courses["courses"]]
        self.assertEqual(len(titles), 102)
        self.assertIn("Load Course 001", titles)
        self.assertIn("Load Course 100", titles)

    def test_export_100k_twice_and_list_during_export(self):
        export_path = "/api/certificates/export?" + urllib.parse.urlencode(
            {"search": "Load Learner", "sort": "issue_date", "order": "asc"}
        )
        expected_query = """
            SELECT l.name, co.title, c.serial_number, c.issued_local_date
            FROM certificates c
            JOIN learners l ON l.id = c.learner_id
            JOIN courses co ON co.id = c.course_id
            WHERE c.tenant_id = (SELECT id FROM tenants WHERE name = 'East')
              AND l.name LIKE '%Load Learner%'
            ORDER BY c.issued_local_date ASC, c.id ASC
        """
        expected = self.query(expected_query)
        self.assertEqual(len(expected), 100000)

        started = time.monotonic()
        status, headers, payload1 = http_request(
            self.server.port, "GET", export_path, token=ALICE, timeout=70
        )
        duration1 = time.monotonic() - started
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Content-Type"), "text/csv; charset=utf-8")
        self.assertLess(duration1, 60)
        rows1 = list(csv.reader(io.StringIO(payload1.decode("utf-8"))))
        self.assertEqual(rows1[0], CSV_HEADER)
        self.assertEqual(len(rows1), 100001)
        self.assertEqual([tuple(row) for row in rows1[1:]], expected)

        started = time.monotonic()
        status2, _, payload2 = http_request(
            self.server.port, "GET", export_path, token=ALICE, timeout=70
        )
        duration2 = time.monotonic() - started
        self.assertEqual(status2, 200)
        self.assertLess(duration2, 60)
        self.assertEqual(payload1, payload2)

        # A6-02: hold an export response open with a slow reader while list works.
        result = {}
        first_chunk = threading.Event()
        finished = threading.Event()

        def slow_export():
            conn = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=70)
            try:
                conn.request("GET", export_path, headers={"X-Actor-Token": ALICE})
                response = conn.getresponse()
                result["status"] = response.status
                chunks = []
                while True:
                    chunk = response.read(8192)
                    if not chunk:
                        break
                    chunks.append(chunk)
                    if not first_chunk.is_set():
                        first_chunk.set()
                    time.sleep(0.001)
                result["body"] = b"".join(chunks)
                result["finished"] = True
            finally:
                conn.close()
                finished.set()

        thread = threading.Thread(target=slow_export, daemon=True)
        thread.start()
        self.assertTrue(first_chunk.wait(timeout=15), "export did not start")
        self.assertFalse(finished.is_set(), "export finished before the list request")
        started = time.monotonic()
        status, _, body = http_json(
            self.server.port,
            "GET",
            "/api/certificates?page=1&page_size=20&sort=issue_date&order=asc",
            token=ALICE,
            timeout=15,
        )
        list_duration = time.monotonic() - started
        self.assertEqual(status, 200)
        self.assertEqual(body["total"], 100001)
        self.assertEqual(len(body["items"]), 20)
        self.assertLess(list_duration, 15)
        self.assertFalse(finished.is_set(), "list request ran after export completed")
        thread.join(timeout=70)
        self.assertFalse(thread.is_alive(), "export thread did not finish")
        self.assertEqual(result.get("status"), 200)
        self.assertEqual(len(list(csv.reader(io.StringIO(result["body"].decode("utf-8"))))), 100001)

    def test_generator_rerun_is_idempotent(self):
        east_id = self.scalar("SELECT id FROM tenants WHERE name = 'East'")
        west_id = self.scalar("SELECT id FROM tenants WHERE name = 'West'")
        before = (
            self.scalar("SELECT COUNT(*) FROM certificates WHERE tenant_id = ?", (east_id,)),
            self.scalar("SELECT COUNT(*) FROM certificates WHERE tenant_id = ?", (west_id,)),
            self.scalar("SELECT COUNT(*) FROM audit_events WHERE tenant_id = ?", (east_id,)),
            self.scalar("SELECT COUNT(*) FROM courses"),
            self.scalar("SELECT COUNT(*) FROM learners WHERE tenant_id = ?", (east_id,)),
        )
        generate_100k.generate("East", 100000, self.db_path)
        after = (
            self.scalar("SELECT COUNT(*) FROM certificates WHERE tenant_id = ?", (east_id,)),
            self.scalar("SELECT COUNT(*) FROM certificates WHERE tenant_id = ?", (west_id,)),
            self.scalar("SELECT COUNT(*) FROM audit_events WHERE tenant_id = ?", (east_id,)),
            self.scalar("SELECT COUNT(*) FROM courses"),
            self.scalar("SELECT COUNT(*) FROM learners WHERE tenant_id = ?", (east_id,)),
        )
        self.assertEqual(before, after)
        self.assertEqual(after, (100001, 1, 100001, 102, 1005))
        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM certificates WHERE tenant_id = ? AND serial_number LIKE 'LOAD-E-%'", (east_id,)),
            100000,
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)

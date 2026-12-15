"""Generate large, repeatable certificate data for a single tenant.

By default the generator writes to the dedicated ``back-end/loadtest.db`` and
never modifies the default ``back-end/app.db``. Pass ``--db PATH`` to target
another database.

Usage:
    .\\generate-100k.cmd
    back-end\\.venv\\Scripts\\python.exe back-end\\generate_100k.py --tenant East --count 100000
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from app import connect_db, init_db, iso_utc, local_date_for, tenant_serial_prefix

DEFAULT_DB_PATH = Path(__file__).resolve().parent / "loadtest.db"
GENERATED_COURSE_COUNT = 100
GENERATED_LEARNER_NAME = "Load Learner"
UTC_BASE = datetime(2026, 2, 1, 0, 0, tzinfo=timezone.utc)


def chunked(rows, size: int = 5000):
    chunk = []
    for row in rows:
        chunk.append(row)
        if len(chunk) >= size:
            yield chunk
            chunk = []
    if chunk:
        yield chunk


def ensure_generated_courses(conn):
    titles = [f"Load Course {i:03d}" for i in range(1, GENERATED_COURSE_COUNT + 1)]
    conn.executemany(
        "INSERT OR IGNORE INTO courses (title) VALUES (?)",
        [(title,) for title in titles],
    )
    placeholders = ",".join("?" for _ in titles)
    rows = conn.execute(
        f"SELECT id, title FROM courses WHERE title IN ({placeholders})",
        titles,
    ).fetchall()
    by_title = {row["title"]: row["id"] for row in rows}
    return [by_title[title] for title in titles]


def clean_generated_data(conn, tenant_id: int, serial_like: str) -> None:
    """Remove only this tenant's generated rows; global courses are left intact."""
    conn.execute(
        """
        DELETE FROM audit_events
        WHERE tenant_id = ?
          AND certificate_id IN (
              SELECT id FROM certificates
              WHERE tenant_id = ? AND serial_number LIKE ?
          )
        """,
        (tenant_id, tenant_id, serial_like),
    )
    conn.execute(
        "DELETE FROM certificates WHERE tenant_id = ? AND serial_number LIKE ?",
        (tenant_id, serial_like),
    )
    conn.execute(
        """
        DELETE FROM enrollments
        WHERE tenant_id = ?
          AND learner_id IN (
              SELECT id FROM learners
              WHERE tenant_id = ? AND name = ?
          )
        """,
        (tenant_id, tenant_id, GENERATED_LEARNER_NAME),
    )
    conn.execute(
        "DELETE FROM learners WHERE tenant_id = ? AND name = ?",
        (tenant_id, GENERATED_LEARNER_NAME),
    )


def generate(tenant_name: str, count: int, db_path: str | None = None) -> dict:
    if count <= 0:
        raise ValueError("count must be a positive integer")
    resolved_db = init_db(db_path or str(DEFAULT_DB_PATH))
    conn = connect_db(resolved_db)
    try:
        tenant = conn.execute(
            "SELECT id, name, timezone FROM tenants WHERE name = ?", (tenant_name,)
        ).fetchone()
        if tenant is None:
            tenants = [r["name"] for r in conn.execute("SELECT name FROM tenants ORDER BY name")]
            raise ValueError(f"unknown tenant {tenant_name!r}; available: {', '.join(tenants)}")

        admin = conn.execute(
            "SELECT id FROM admins WHERE tenant_id = ? ORDER BY id LIMIT 1",
            (tenant["id"],),
        ).fetchone()
        if admin is None:
            raise ValueError(f"tenant {tenant_name!r} has no administrator")

        prefix = tenant_serial_prefix(tenant["name"])
        serial_like = f"LOAD-{prefix}-%"
        tz = ZoneInfo(tenant["timezone"])
        times = []
        for offset in range(10):
            utc_dt = UTC_BASE + timedelta(days=offset)
            utc_s = iso_utc(utc_dt)
            local_date = local_date_for(utc_s, tenant["timezone"])
            # Sanity check that the tenant-timezone conversion respects DST rules.
            assert utc_dt.astimezone(tz).date().isoformat() == local_date
            times.append((utc_s, local_date))

        conn.execute("BEGIN IMMEDIATE")
        try:
            clean_generated_data(conn, tenant["id"], serial_like)
            course_ids = ensure_generated_courses(conn)

            learner_count = (count + GENERATED_COURSE_COUNT - 1) // GENERATED_COURSE_COUNT
            learner_ids = []
            for chunk in chunked(
                ((tenant["id"], GENERATED_LEARNER_NAME) for _ in range(learner_count))
            ):
                conn.executemany(
                    "INSERT INTO learners (tenant_id, name) VALUES (?, ?)", chunk
                )
            # Query the generated learner ids explicitly (they are not guaranteed to be
            # contiguous if other data exists).
            learner_ids = [
                row["id"]
                for row in conn.execute(
                    """
                    SELECT id FROM learners
                    WHERE tenant_id = ? AND name = ?
                    ORDER BY id ASC
                    """,
                    (tenant["id"], GENERATED_LEARNER_NAME),
                ).fetchall()
            ]
            if len(learner_ids) != learner_count:
                raise RuntimeError(f"expected {learner_count} learners, found {len(learner_ids)}")

            def assignment(index: int):
                return learner_ids[index // GENERATED_COURSE_COUNT], course_ids[
                    index % GENERATED_COURSE_COUNT
                ]

            enrollment_rows = (
                (tenant["id"], assignment(i)[1], assignment(i)[0], "completed")
                for i in range(count)
            )
            for chunk in chunked(enrollment_rows):
                conn.executemany(
                    """
                    INSERT INTO enrollments (tenant_id, course_id, learner_id, status)
                    VALUES (?, ?, ?, ?)
                    """,
                    chunk,
                )

            certificate_rows = (
                (
                    tenant["id"],
                    assignment(i)[1],
                    assignment(i)[0],
                    f"LOAD-{prefix}-{i + 1:06d}",
                    times[i % 10][0],
                    times[i % 10][1],
                    "active",
                )
                for i in range(count)
            )
            for chunk in chunked(certificate_rows):
                conn.executemany(
                    """
                    INSERT INTO certificates
                        (tenant_id, course_id, learner_id, serial_number,
                         issued_at_utc, issued_local_date, status, revoked_at_utc)
                    VALUES (?, ?, ?, ?, ?, ?, ?, NULL)
                    """,
                    chunk,
                )

            conn.execute(
                """
                INSERT INTO audit_events
                    (tenant_id, certificate_id, action, actor_admin_id,
                     occurred_at_utc, operation_id)
                SELECT tenant_id, id, 'issued', ?, issued_at_utc, NULL
                FROM certificates
                WHERE tenant_id = ? AND serial_number LIKE ?
                """,
                (admin["id"], tenant["id"], serial_like),
            )
            summary = {
                "tenant": tenant["name"],
                "timezone": tenant["timezone"],
                "courses": GENERATED_COURSE_COUNT,
                "learners": learner_count,
                "enrollments": count,
                "certificates": count,
                "audit_events": count,
                "used_utc_times": 10,
                "db_path": resolved_db,
            }
            conn.execute("COMMIT")
            return summary
        except Exception:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant", default="East", help="Tenant name, e.g. East or West (default: East)")
    parser.add_argument("--count", type=int, default=100000, help="Number of generated certificates")
    parser.add_argument(
        "--db",
        default=None,
        help="Target SQLite DB path (default: back-end/loadtest.db; app.db is not modified)",
    )
    args = parser.parse_args(argv)
    try:
        summary = generate(args.tenant, args.count, args.db)
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(", ".join(f"{key}={value}" for key, value in summary.items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

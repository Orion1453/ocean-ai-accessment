# Certificate Admin Console

A multi-tenant training-platform administration console for viewing, issuing,
revoking, and exporting certificates. Built for the Ocean AI Labs technical
interview assessment.

## Technology choices

- **Backend:** Python 3 + Flask, served by Waitress.
- **Persistence:** SQLite (disk database, WAL mode). The default database
  `back-end/app.db` is included in the repository; if it is missing, the app
  recreates and seeds it on first start.
- **Frontend:** Vue 3 without a build step. The production Vue global build is
  vendored at `front-end/vendor/vue.global.prod.js`; Flask serves the static
  files, so no Node.js or frontend toolchain is required.
- **Authentication model:** no login UI. A demo actor is selected in the UI and
  identified to the API through the `X-Actor-Token` header.

## Prerequisites

- Windows command shell/PowerShell (the helper scripts are `.cmd` files)
- Python 3.12 with the standard `venv` module

The backend virtual environment, if missing, is created by the scripts. Python
dependencies are declared in `back-end/requirements.txt`:

```
Flask==3.1.3
waitress==3.0.2
tzdata==2026.6
```

## Start the complete application (one command)

From the repository root:

```powershell
.\start.cmd
```

The script:

1. uses `back-end\.venv\Scripts\python.exe` (creating the virtual environment
   and installing `back-end\requirements.txt` if needed),
2. starts the Flask app with Waitress,
3. uses `back-end/app.db` (included in the repository; seeded automatically if
   it is missing).

Then open <http://127.0.0.1:5000>. Pick an actor in the top-right selector.

Configuration can be overridden with environment variables:

- `HOST` (default `127.0.0.1`)
- `PORT` (default `5000`)
- `THREADS` (default `8`)
- `OCEAN_AI_DB_PATH` (default `back-end/app.db`)

The database can also be selected per invocation with `--db`. It takes
precedence over `OCEAN_AI_DB_PATH`, and extra arguments passed to `start.cmd`
are forwarded to `back-end/app.py`:

```powershell
.\start.cmd --db back-end\loadtest.db
```

Equivalent direct commands when the environment is already set up:

```powershell
.\back-end\.venv\Scripts\python.exe back-end\app.py
.\back-end\.venv\Scripts\python.exe back-end\app.py --db back-end\loadtest.db
```

## Verify the application (one command)

From the repository root:

```powershell
.\verify.cmd
```

This runs the acceptance test suite in `back-end/tests/test_app.py` (25 tests,
including concurrent requests and the 100,000-row dataset). The tests use
isolated SQLite database files under `back-end/tests/` and do not modify
`back-end/app.db`. A full run takes roughly 20 seconds on the development
machine.

The suite covers:

| Area | Tests |
|---|---|
| Demo seed, auth header, no-build frontend serving | `SeedAndAuthTests` |
| A1 tenant isolation (list, detail, revoke, bulk, export) | `IsolationTests` |
| List/search/pagination/sorting/validation and A5 timezones | `ListAndTimezoneTests` |
| A2/A3/A4 bulk issue outcomes, idempotency, replay, key conflicts | `BulkIssueTests` |
| A7 revocation, idempotent audit, A5 CSV format and ordering | `RevokeAndExportTests` |
| A2/A7 concurrent same-key, different-key, and revoke calls | `ConcurrencyTests` |
| A6 100k generation, repeated export, export while listing | `LargeDataTests` |

## Demo data

First initialization seeds:

- Tenants: **East** (`Australia/Sydney`) and **West** (`Australia/Perth`).
- Admins/actors:
  - Alice — `alice-east-token` (East)
  - Bob — `bob-west-token` (West)
- Shared course catalog: `Safety 101`, `First Aid 202`.
- Learners such as `Alex Lee` in both tenants, `Mei Chen` (East, certified),
  `Noah Williams` (West, certified), plus completed and incomplete enrollments.
- Seeded certificate `CERT-E-001122334455` displayed as `2026-01-11 00:30`
  (East) and `CERT-W-001122334455` displayed as `2026-01-10 21:30` (West) for
  the same UTC instant.

Courses are global (`id`, `title` only); enrollments, certificates, learners,
audit events, and idempotency records are tenant-scoped. The API resolves the
tenant exclusively from `X-Actor-Token`; request bodies cannot select a tenant.

To reset to the fresh demo dataset, stop the server, delete `back-end/app.db`
and its `-wal`/`-shm` sidecars, and start again.

## Generate 100,000 certificates (A6)

From the repository root, run one command:

```powershell
.\generate-100k.cmd
```

The script prepares the backend virtual environment if needed, then runs the
generator with defaults: tenant `East`, count `100000`, and database
`back-end/loadtest.db`. It does not modify `back-end/app.db`. If
`back-end/loadtest.db` does not exist, the generator creates it and seeds the
demo data before adding the generated rows. On success the last line reports
the generated counts:

```text
tenant=East, timezone=Australia/Sydney, courses=100, learners=1000, enrollments=100000, certificates=100000, audit_events=100000, used_utc_times=10, db_path=...\back-end\loadtest.db
```

To open the generated dataset, start the app against that database:

```powershell
.\start.cmd --db back-end\loadtest.db
```

The default `.\start.cmd` continues to use `back-end/app.db` and is not
affected by the generator. The server does not need to be running during
generation; if it is already running against `back-end/loadtest.db`, the
generated data is visible on the next request after the command finishes. Then
open <http://127.0.0.1:5000>.

Optional arguments are forwarded to the generator (use `--db` to create or
update a different database):

```powershell
.\generate-100k.cmd --tenant West --count 100000
.\generate-100k.cmd --db back-end\other-loadtest.db --count 100000
```

The generator writes to the selected database and only replaces the generated
rows for that tenant (`LOAD-E-*` or `LOAD-W-*`): prior generated certificates,
audit events, enrollments, and `Load Learner` records are removed before the
requested number of completed enrollments, certificates, and issued-audit
events is inserted. For the default 100,000 rows, this creates 1,000 generated
learners and uses 100 shared `Load Course NNN` courses. Normal demo rows are
left in place. Re-running is repeatable for the generated subset; the 100
generated courses remain in the shared catalog after the first run. Generated
rows include ties on the sortable fields (`issued_local_date`, course title,
and learner name).

To exercise A6 in the UI: after generation, start with
`.\start.cmd --db back-end\loadtest.db`, open the app, search for `LOAD` or sort
by `issue_date`/`course_title`, trigger an export twice, and use the list while
the export is running. `.\verify.cmd` covers the same large-data flows
automatically. To remove all generated data, stop the server and delete
`back-end/loadtest.db` with its `-wal`/`-shm` sidecars; `back-end/app.db` is
untouched.

## API summary

All `/api/*` endpoints require `X-Actor-Token`. JSON errors use
`{"error":{"code":"...","message":"..."}}`.

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/me` | Current admin and tenant |
| GET | `/api/courses` | Shared course catalog |
| GET | `/api/certificates` | List/search (`search`, `page`, `page_size`, `sort`, `order`) |
| GET | `/api/certificates/<id>` | Certificate detail (tenant-scoped) |
| POST | `/api/certificates/bulk-issue` | Issue to all eligible learners in `course_id`; requires `Idempotency-Key` |
| POST | `/api/certificates/<id>/revoke` | Revoke an active certificate |
| GET | `/api/certificates/export` | CSV export using current `search`, `sort`, `order` |

Supported sort fields: `issue_date`, `learner_name`, `course_title`,
`serial_number`; `order` is `asc` or `desc`. Ties are broken by certificate
`id`, so equal sort values have a stable relative order across repeated
exports.

Bulk-issue requests must contain a JSON object with only `course_id` (an
integer). The idempotency record is scoped to the tenant. Reusing the same key
with the same normalized payload replays the stored result; reusing it with a
different payload returns `409 idempotency_conflict`. Each learner receives at
most one certificate per course (enforced by a database constraint), and each
certificate has at most one `issued` and one `revoked` audit event.

Example with PowerShell 7:

```powershell
$headers = @{ 'X-Actor-Token' = 'alice-east-token'; 'Idempotency-Key' = 'demo-001' }
$body = @{ course_id = 2 } | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:5000/api/certificates/bulk-issue' `
  -Headers $headers -ContentType 'application/json' -Body $body
```

## Acceptance criteria A1-A7

`.\verify.cmd` is the authoritative, repeatable verification. The main manual
flows in the UI are:

- **A1:** switch between Alice and Bob; each sees only their tenant's
  certificates, and the API rejects cross-tenant detail/revoke access with an
  equivalent non-leaking 404.
- **A2/A3/A4:** bulk-issue the same course; the UI disables duplicate submits,
  retains a retryable idempotency key, and shows per-learner `issued`,
  `skipped` (`incomplete_enrollment` / `already_certified`), or `failed`
  outcomes. The automated suite checks sequential and concurrent replay and
  `409` key-conflict behavior.
- **A5:** the seeded East/West certificates above display the tenant-local
  times and dates; list and CSV use tenant-local issue dates.
- **A6:** run the generator command, start with
  `.\start.cmd --db back-end\loadtest.db`, then search/sort and export twice,
  with a list request during export. The automated test verifies 100k-row
  exports, matching East rows, stable tie ordering, and a successful concurrent
  list.
- **A7:** open an active certificate, revoke it (confirmation required), and
  repeat; only the first call changes the state and writes a revocation audit
  event.

## Design notes and limits

- SQLite uses WAL plus `BEGIN IMMEDIATE` for bulk-issue and revoke transactions.
  The database's unique constraints and the `bulk_operations` response store
  are the final guards for idempotency and duplicate issuance under concurrency.
- SQLite connections set `PRAGMA temp_store = MEMORY`, so large generator and
  query operations do not depend on the OS `TEMP`/`TMP` directory being usable.
- CSV export streams rows with `fetchmany(1000)`; listing remains available
  while an export is running.
- Certificate dates are stored as UTC and converted with the tenant timezone
  from the `zoneinfo` database; `tzdata` is declared for environments without a
  system timezone database.
- This is a demo admin console: authentication is a token-to-tenant mapping,
  not production auth; there are no cloud deployment, notification, or
  unrelated features.

## AI interaction evidence

The required AI evidence is stored under `ai/`:

- `ai/sessions/session-0f1339d4-e265-46e8-bc5c-72fccb214d7b.jsonl` — the native
  DeepSeek Harness session export, decompressed from the live session store
  without editing its records. It contains user prompts, assistant responses,
  tool calls and results, commands, edits, errors, timestamps, and model
  metadata.
- `ai/session-index.csv` — the session inventory, including tool/model, start
  and end timestamps, purpose, export path, and related git commits.
- `ai/decision-log.md` — accepted, corrected, and tradeoff decisions with their
  rationale, verification evidence, session ID, and related commits.
- `ai/completeness-declaration.md` — tool inventory, provenance, and the
  limitations of the snapshot.

The transcript is a point-in-time snapshot identified by `ended_at` in the
index. Before final submission, export the live session again after the last
AI interaction and update the index and commit references.

## Known defects and unfinished work

- No known functional defects in A1–A7; `.\verify.cmd` reports 25 tests passing.
- `written-answers.md` (Section 6) is intentionally not created by AI. The
  candidate must write it independently, without AI drafting, outlining,
  translation, rewriting, or proofreading, and confirm that boundary before
  submission.
- The AI evidence is a snapshot; refresh the session export and update the
  related commit references after the final implementation commit.

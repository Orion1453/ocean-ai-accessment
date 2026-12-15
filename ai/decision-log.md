# AI Decision Log

Session: `session-0f1339d4-e265-46e8-bc5c-72fccb214d7b`
Native transcript: `ai/sessions/session-0f1339d4-e265-46e8-bc5c-72fccb214d7b.jsonl`
All times: Asia/Shanghai (`+08:00`).

## 1. Shared global course catalog (AI suggestion corrected)

- **Decision:** Keep `courses` as a global catalog with only `id` and `title`;
  do not bind courses to a tenant. Tenants share the catalog, while learners,
  enrollments, certificates, audit events, and idempotency records remain
  tenant-scoped.
- **What happened:** The initial design/requirements treated courses as
  tenant-owned. The user rejected that suggestion and asked for `id` and
  `title` only. The AI updated `requirements.md`, `tech-sepc.md`, `qa-cases.md`,
  and the schema/API/UI accordingly.
- **Verification:** `.\verify.cmd` passed all 25 tests on 2026-12-15, including
  `SeedAndAuthTests.test_seed_data_and_shared_course_catalog`,
  `IsolationTests.test_cross_tenant_bulk_extra_tenant_id_is_rejected`, and the
  tenant-isolation list/detail/export cases.
- **Related commit:** `f55b81d` (spec and QA cases finalized with global
  courses); `dc914f3` (implementation with the matching schema).

## 2. Database-enforced idempotency and uniqueness (AI suggestion accepted)

- **Decision:** Let the SQLite transaction and schema enforce the concurrency
  guarantees instead of relying on an in-process lock or a cache. Bulk issue
  runs in a `BEGIN IMMEDIATE` transaction, stores the response under
  `(tenant_id, idempotency_key)`, rejects a reused key with a different payload
  with `409`, and relies on unique constraints for one certificate per
  learner/course and one issuance/revocation audit event per certificate.
- **Why:** The app must serve concurrent retries (A2), key misuse (A3), and
  repeated revocations (A7) without duplicate rows or lost audit events. SQLite
  is the single durable store and is sufficient for the one-instance assessment
  deployment.
- **Verification:** `.\verify.cmd` passed all 25 tests, including
  `ConcurrencyTests.test_concurrent_same_key`,
  `ConcurrencyTests.test_concurrent_different_keys_same_course`,
  `ConcurrencyTests.test_concurrent_revoke_writes_one_audit`,
  `BulkIssueTests.test_key_conflicts_and_canonical_payload`, and
  `RevokeAndExportTests.test_revoke_is_idempotent_and_audited`.
- **Related commit:** `f55b81d` (design captured in `tech-sepc.md` and
  `qa-cases.md`); `dc914f3` (transaction, uniqueness, and test implementation).

## 3. No-build Vue 3 frontend with a vendored runtime (scope and design tradeoff)

- **Decision:** Use Vue 3 in its lightest form: static `front-end/index.html`,
  `app.js`, and CSS, with the production Vue global build vendored at
  `front-end/vendor/vue.global.prod.js`. Flask serves the static files; there
  is no Node/Vite build step.
- **Why / tradeoff:** The assessment permits Vue 3 or React and makes Vite
  optional. This satisfies the user's "lightest mode" requirement and removes a
  toolchain from startup, at the cost of no hot reload, manual vendor updates,
  and a single larger JS payload. Visual polish is intentionally secondary to
  core behavior.
- **Verification:** `node --check front-end/app.js` passed;
  `SeedAndAuthTests.test_frontend_is_served_without_build` passed; a startup
  smoke test with `start.cmd` returned `GET /` 200 (11,111 bytes) and
  `GET /api/me` as the East admin.
- **Related commit:** `f55b81d` (frontend technology direction recorded in the
  approved requirements/spec); `dc914f3` (no-build Vue frontend and static
  serving).

## 4. Single-command 100,000-row generator (user request)

- **Decision:** Add the root wrapper `generate-100k.cmd`, which bootstraps the
  backend virtual environment and forwards optional arguments to
  `back-end/generate_100k.py`. With no arguments it generates tenant `East`,
  count `100000`, into `back-end/app.db`. The README records the command,
  options, output, data-replacement behavior, A6 UI checks, and reset steps.
- **What happened:** The user asked for the 100,000-row steps to be runnable as
  one command and for the related operating instructions to be in `README.md`.
  The generator's `--tenant` argument now defaults to `East` so the wrapper
  works without arguments.
- **Verification:** The wrapper ran successfully with a temporary database and
  with its default arguments (before cleanup); both runs reported
  `courses=100, learners=1000, enrollments=100000, certificates=100000,
  audit_events=100000`. The test workspace and default test database were
  removed after the runs.
- **Related commit:** `dc914f3` (single-command generator and README updates).

## 5. SQLite temp-store failure in verification (user-reported bug)

- **Decision:** Set `PRAGMA temp_store = MEMORY` on every connection opened by
  `app.connect_db`, and make `LargeDataTests.setUpClass` close the test server
  and remove its `.test-large-*.db` files if setup fails.
- **What happened:** The user reported `.\verify.cmd` failing in
  `LargeDataTests.setUpClass` at `generate_100k.py`'s audit `INSERT ... SELECT`
  with `sqlite3.OperationalError: unable to open database file`. The AI
  reproduced the exact traceback by pointing `TEMP` and `TMP` at a missing
  directory: the large statement requires SQLite temporary storage, so SQLite
  could not open its temp file. The fix avoids OS-temp-file dependence and
  prevents leftover test databases after a failed class setup.
- **Verification:** With `TEMP`/`TMP` set to a missing directory,
  `.\verify.cmd` passed `Ran 25 tests in 19.832s` / `OK` and left no
  `.test-*` files; the generator command also succeeded in that environment.
  The leftover `.test-large-256436a185264dd5bc9554dd367f6485.db` from the
  reported failed run was removed.
- **Related commit:** `dc914f3` (SQLite temp-store fix and test cleanup).

## Additional correction recorded during verification

The AI-generated tests initially used `tempfile.TemporaryDirectory` under the
workspace sandbox; Python could create but then not open files in those
directories (`WinError 5` / `sqlite3.OperationalError: unable to open database
file`). They were changed to unique `.test-*.db` files directly under
`back-end/tests/`, with cleanup helpers, and the concurrent different-key test
also caught a late-binding lambda bug in the test (`AssertionError: 2 != 1`).
After correcting the test code, `.\verify.cmd` reported `Ran 25 tests in
19.816s` and `OK`. The product transaction/constraint logic did not need a
behavioral change. The final test-code corrections are included in `dc914f3`.

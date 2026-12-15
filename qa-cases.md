# QA 测试用例（qa-cases.md）

- 状态：已确认
- 依据：[requirements.md](requirements.md)、[tech-sepc.md](tech-sepc.md)
- 说明：每个用例都包含前置条件（Precondition）与预期输出（Expected）。验收场景 A1–A7 的覆盖关系见文末。

## 0. 测试约定

### 0.1 环境与数据

- 服务：按后续阶段提供的启动命令启动 Flask 应用；下文以 `http://127.0.0.1:5000` 为基地址（以实际配置为准）
- 默认数据库：`back-end/app.db`（或 `OCEAN_AI_DB_PATH` / `--db` 指定路径；`--db` 优先）
- 10 万行生成脚本默认写入独立数据库 `back-end/loadtest.db`；A6 相关用例通过 `.\start.cmd --db back-end\loadtest.db`（或直接给 `back-end/app.py` 传 `--db`）访问该库。生成脚本可用 `--db` 指定其他数据库。
- **fresh seed**：删除数据库文件后重新启动应用，得到默认 Demo 数据（不含任何 10 万行生成数据）
- 账号 token（请求头 `X-Actor-Token`）：
  - Alice（East，`alice@east.test`）：`alice-east-token`
  - Bob（West，`bob@west.test`）：`bob-west-token`
- `courses` 为全局共享课程目录：默认仅含 `Safety 101`、`First Aid 202`（课程 id 全局唯一，不绑定租户）；Alice 与 Bob 的 `GET /api/courses` 返回完全相同的列表。下文提到的 East/West 的 `Safety 101` 均指各自租户的 enrollment/证书引用同一门全局课程。
- 默认 Demo 数据中（详见 tech-sepc.md 第 5.1 节）：
  - East `/ Australia/Sydney`：Safety 101（Alex Lee completed、Priya Nair completed、Omar Haddad incomplete、Mei Chen completed 且已有 active 证书），First Aid 202（Sofia Rossi completed）
  - West `/ Australia/Perth`：Safety 101（Alex Lee completed、Jordan Kim completed、Sam Patel incomplete、Noah Williams completed 且已有 active 证书），First Aid 202（Taylor Brooks completed）
  - 预置证书：East Mei Chen 与 West Noah Williams 的 `issued_at_utc` 均为 `2026-01-10T13:30:00Z`；East 本地 `2026-01-11 00:30`（日期 `2026-01-11`），West 本地 `2026-01-10 21:30`（日期 `2026-01-10`）
  - 预置证书各有一条 `issued` 审计事件
- 下文用 `SAFETY_ID`、`FIRST_AID_ID`（全局课程 id，两租户相同）、`EAST_CERT_MEI`、`WEST_CERT_NOAH`（租户内的证书 id）、`EAST_TENANT_ID` 等表示运行中通过 `/api/courses`、`/api/me`、列表接口或数据库查到的实际 ID，不能假设固定值
- 审计无独立 API，需通过数据库查询验证（可用 SQLite 客户端或虚拟环境 Python 的 `sqlite3`）：
  - 某证书审计：`SELECT action, COUNT(*) FROM audit_events WHERE certificate_id = ? GROUP BY action;`
  - 租户审计总数：`SELECT action, COUNT(*) FROM audit_events WHERE tenant_id = ? GROUP BY action;`
  - 幂等记录：`SELECT tenant_id, idempotency_key, request_fingerprint, response_json FROM bulk_operations;`
- 除特别说明外，每个用例从 fresh seed 开始；需要创建数据的用例已写在 Precondition/Steps 中

---

## 1. 认证与 Demo 数据

### AUTH-01 缺失或无效 token

- **Precondition**：fresh seed，应用已启动。
- **Steps**：
  1. 不带 `X-Actor-Token` 请求 `GET /api/certificates`。
  2. 带 `X-Actor-Token: invalid-token` 请求 `GET /api/certificates`。
  3. 不带 token 请求 `GET /api/certificates/export`。
- **Expected**：
  - 三次请求均返回 `401`，响应体为 JSON，`error.code = "unauthorized"`；不返回任何证书或 CSV 数据。
  - 数据库无任何变化（证书数、审计数不变）。

### DATA-01 默认 Demo 数据与管理员绑定

- **Precondition**：fresh seed。
- **Steps**：
  1. Alice 请求 `GET /api/me`；Bob 请求 `GET /api/me`。
  2. Alice、Bob 分别请求 `GET /api/courses`。
  3. 检查数据库（或通过接口/数据库核对）全局课程、两租户的学员、enrollment、证书与审计。
- **Expected**：
  - Alice：`admin.email = alice@east.test`，`tenant.name = East`，`tenant.timezone = Australia/Sydney`。
  - Bob：`admin.email = bob@west.test`，`tenant.name = West`，`tenant.timezone = Australia/Perth`。
  - Alice 与 Bob 的 `GET /api/courses` 响应完全一致（相同 id 与顺序），均包含 `Safety 101` 与 `First Aid 202`；全局 `courses` 表中只有这两门默认课程（每种课程只有一条记录，不按租户重复），且没有 `tenant_id` 字段。
  - 两租户的 enrollment 均引用相同的全局课程 id（Safety 101 为同一 `SAFETY_ID`，First Aid 202 为同一 `FIRST_AID_ID`）；两租户各有自己的学员 `Alex Lee`。
  - East Safety 101 enrollments：Alex Lee completed（无证书）、Priya Nair completed（无证书）、Omar Haddad incomplete、Mei Chen completed 且有一张 active 证书（UTC `2026-01-10T13:30:00Z`，`issued_local_date = 2026-01-11`）。
  - West Safety 101 enrollments：Alex Lee completed（无证书）、Jordan Kim completed（无证书）、Sam Patel incomplete、Noah Williams completed 且有一张 active 证书（UTC 同上，`issued_local_date = 2026-01-10`）。
  - 默认数据集：East 证书数 = 1，West 证书数 = 1；不存在名称为 `Load Course ...` 的课程、姓名为 `Load Learner` 的学员，也不存在 `LOAD-` 前缀编号的证书。
  - 预置的两张证书各有且仅有 1 条 `issued` 审计事件，actor 分别为对应租户管理员。

---

## 2. 租户隔离（A1）

### A1-01 列表与搜索的租户隔离

- **Precondition**：
  - fresh seed。
  - Alice 为 East Safety 101 批量颁发（`Idempotency-Key: iso-east-1`），生成 East 的 Alex Lee 证书。
  - Bob 为 West Safety 101 批量颁发（`Idempotency-Key: iso-west-1`），生成 West 的 Alex Lee 证书。
- **Steps**：
  1. Bob 请求 `GET /api/certificates?search=Alex%20Lee&page_size=100`。
  2. Bob 请求 `GET /api/certificates?page_size=100`。
  3. Alice 请求 `GET /api/certificates?page_size=100`。
- **Expected**：
  - Bob 的搜索仅返回 West 的 Alex Lee 证书，绝不包含 East 的 Alex Lee 证书或 East 的其他证书（如 Mei Chen）。
  - Bob 的全部结果只属于 West；Alice 的全部结果只属于 East（包含 East 的 Alex Lee、Priya Nair、Mei Chen，不包含 West 的 Noah Williams、Alex Lee 等）。
  - 响应中不存在其他租户的学员、证书编号等信息；课程标题来自全局共享目录（如 Safety 101），不属于租户私有信息。

### A1-02 跨租户详情与撤销

- **Precondition**：fresh seed；通过 Alice 的列表找到 East 预置证书 `EAST_CERT_MEI`（Mei Chen），确认其状态为 `active`、该证书 `revoked` 审计数为 0，记录 East 审计总数。
- **Steps**：
  1. Bob 请求 `GET /api/certificates/{EAST_CERT_MEI}`。
  2. Bob 请求 `POST /api/certificates/{EAST_CERT_MEI}/revoke`。
- **Expected**：
  - 两次请求均返回 `404`，`error.code = "not_found"`；响应不包含 East 证书的任何字段（不发散存在性信息）。
  - East 证书状态仍为 `active`；其 `revoked` 审计数仍为 0；East 审计总数不变。

### A1-03 跨租户批量请求被拒绝且只作用本租户

- **Precondition**：fresh seed；Alice 的 `GET /api/me` 得到 `EAST_TENANT_ID`，Bob 的 `GET /api/courses` 得到全局 `SAFETY_ID`；记录 East 证书数（1）与 `issued` 审计数（1）、West 证书数（1）与 `issued` 审计数（1）；Bob 准备新幂等键 `cross-1`、`cross-2`。
- **Steps**：
  1. Bob 请求 `POST /api/certificates/bulk-issue`，Headers：`X-Actor-Token: bob-west-token`、`Idempotency-Key: cross-1`；Body：`{"course_id": <SAFETY_ID>, "tenant_id": <EAST_TENANT_ID>}`（试图指定 East 租户）。
  2. Bob 使用新幂等键 `cross-2` 请求 `POST /api/certificates/bulk-issue`，Body：`{"course_id": <SAFETY_ID>}`。
- **Expected**：
  - 第 1 步返回 `400`（`error.code = "bad_request"`）：请求体只允许 `course_id`，不接受 `tenant_id` 等额外字段；East 与 West 的证书/审计数均不变，不产生任何证书、审计事件或 `bulk_operations` 记录（`cross-1` 无记录）。
  - 第 2 步返回 `200`，但只处理 West 的 enrollment：West 的 Alex Lee、Jordan Kim 为 `issued`，Sam Patel 为 `skipped/incomplete_enrollment`，Noah Williams 为 `skipped/already_certified`；`summary = {"issued": 2, "skipped": 2, "failed": 0}`。
  - 第 2 步后 West 证书数为 3，新增 2 条 `issued` 审计（tenant 为 West、actor 为 Bob）；East 证书数仍为 1，East 审计数/数据完全不变；不存在 East 证书或审计变化。`cross-2` 对应 1 条操作记录。

### A1-04 跨租户导出隔离

- **Precondition**：fresh seed（East 有预置 Mei Chen 证书，West 有预置 Noah Williams 证书；或沿用 A1-01 的数据）。
- **Steps**：
  1. Bob 请求 `GET /api/certificates/export?sort=issue_date&order=asc`。
  2. 将导出的 CSV 与 Bob 同参数下列表的 `total` 及全部行对比。
- **Expected**：
  - 返回 `200`，`Content-Type` 为 CSV；CSV 仅包含 West 数据（如 Noah Williams；若沿用 A1-01 则还有 West Alex Lee）。
  - 不包含任何 East 独有学员（Mei Chen、Priya Nair、Omar Haddad 等）或 East 证书编号；CSV 数据行数等于 Bob 同过滤条件下的列表 `total`。

---

## 3. 证书列表

### LIST-01 搜索、分页与空结果

- **Precondition**：fresh seed；Alice 对 East Safety 101 批量颁发（`Idempotency-Key: list-1`）。此时 East 有 3 张证书：预置 Mei Chen、新发 Alex Lee 与 Priya Nair。
- **Steps**：
  1. Alice 请求 `GET /api/certificates?page=1&page_size=2&sort=serial_number&order=asc`。
  2. Alice 请求 `GET /api/certificates?page=2&page_size=2&sort=serial_number&order=asc`。
  3. Alice 请求 `GET /api/certificates?search=alex&page_size=20`。
  4. 取第 3 步返回的某张证书编号中的一段（如后 6 位），以该子串作为 `search` 请求。
  5. Alice 请求 `GET /api/certificates?search=zzzz-no-match`。
- **Expected**：
  - 第 1、2 步：`total = 3`、`total_pages = 2`；第 1 页 2 条、第 2 页 1 条，两页 id 不重复；按 `serial_number` 升序排列，且并列时按 id 升序。
  - 每条 item 含 `id/serial_number/learner_id/learner_name/course_id/course_title/issued_at_utc/issued_at_local/issue_date_local/status`。
  - 第 3 步：大小写不敏感匹配，仅返回 Alex Lee 的证书（不应返回不含 `alex` 的学员）；第 4 步能通过证书编号子串找到对应证书。
  - 第 5 步：`items = []`，`total = 0`，`total_pages = 0`，HTTP 200（空态而非错误）。

### LIST-02 排序与并列处理的确定性

- **Precondition**：沿用 LIST-01 的 East 数据（3 张证书的 `course_title` 均为 `Safety 101`；`learner_name` 不同；issue date 不全相同）。
- **Steps**：
  1. Alice 请求 `GET /api/certificates?sort=course_title&order=asc&page_size=100`。
  2. Alice 请求 `GET /api/certificates?sort=course_title&order=desc&page_size=100`。
  3. Alice 请求 `GET /api/certificates?sort=learner_name&order=asc&page_size=100`。
  4. 重复第 1 步一次，比较两次返回的 id 顺序。
- **Expected**：
  - 第 1、2 步：3 张证书课程标题相同，按既定规则并列时 **id 升序**（即使 `order=desc`，tiebreaker 仍为 `id ASC`）；两次结果的 Safety 101 组内 id 严格升序。
  - 第 3 步：按 `learner_name` 升序，同名时 id 升序；返回的排序结果与 `order` 参数一致。
  - 第 4 步：两次响应完全一致（顺序确定、可重复）。
  - 所有结果的 `issue_date` 排序基于租户本地日历日期（见 TZ-01）。

### LIST-03 参数校验

- **Precondition**：fresh seed；Alice token 有效。
- **Steps**：
  1. Alice 请求 `GET /api/certificates?page=0`。
  2. Alice 请求 `GET /api/certificates?page=abc`。
  3. Alice 请求 `GET /api/certificates?page_size=0`。
  4. Alice 请求 `GET /api/certificates?page_size=101`。
  5. Alice 请求 `GET /api/certificates?sort=unknown`。
  6. Alice 请求 `GET /api/certificates?order=sideways`。
  7. Alice 请求 `GET /api/certificates?page=999&page_size=20`（该租户只有少量数据）。
- **Expected**：
  - 第 1–6 步均返回 `400`，`error.code = "bad_request"`，无数据泄漏。
  - 第 7 步返回 `200`，`items = []`，`total` 为实际总数，不报错。

---

## 4. 批量颁发与幂等（A2、A3、A4）

### ISS-01 正常批量颁发（A4）

- **Precondition**：fresh seed；East Safety 101 有 Alex Lee（completed、无证书）、Priya Nair（completed、无证书）、Omar Haddad（incomplete）、Mei Chen（completed、已有 active 证书）。记录 East 证书数 = 1，issued 审计数 = 1。
- **Steps**：
  1. Alice 请求 `POST /api/certificates/bulk-issue`，Headers：`X-Actor-Token: alice-east-token`、`Idempotency-Key: a4-key-1`；Body：`{"course_id": <SAFETY_ID>}`。
  2. 查看响应中的 `outcomes` 与 `summary`。
  3. 查询数据库新生成的证书与审计事件；再查询新增证书的详情接口。
- **Expected**：
  - HTTP 200；返回 `operation_id`、`course_id`、`course_title = "Safety 101"`，`outcomes` 覆盖全部 4 名 enrollment 学员，按 `learner_id ASC` 排序。
  - 结果：
    - Alex Lee：`status = "issued"`，有非空 `certificate_id` 与 `serial_number`，`reason = null`。
    - Priya Nair：`status = "issued"`，有非空 `certificate_id` 与 `serial_number`，`reason = null`。
    - Omar Haddad：`status = "skipped"`，`reason = "incomplete_enrollment"`，无证书。
    - Mei Chen：`status = "skipped"`，`reason = "already_certified"`，无新证书。
  - `summary = {"issued": 2, "skipped": 2, "failed": 0}`。
  - 数据库 East 证书数变为 3（新增 2 张，状态均 active）；每个新增证书各有且仅有 1 条 `issued` 审计事件（actor 为 Alice、tenant 为 East）；Omar/Mei 无新增证书、无新增审计；Mei 原有证书与审计不变。
  - 新证书时间字段与 East 时区一致；serial 唯一；同一学员同一课程没有重复证书。

### ISS-02 缺少或非法幂等键

- **Precondition**：fresh seed；记录证书/审计/操作记录数量。
- **Steps**：
  1. Alice 请求 `POST /api/certificates/bulk-issue`，仅带 token、不带 `Idempotency-Key`，Body `{"course_id": <SAFETY_ID>}`。
  2. 重复请求，但 `Idempotency-Key` 为全空白。
- **Expected**：
  - 两次均返回 `400`，`error.code = "bad_request"`。
  - 不产生任何证书、审计事件或 `bulk_operations` 记录。

### A2-01 顺序重放同一批量请求（A2）

- **Precondition**：fresh seed；East First Aid 202（仅 Sofia Rossi 为 eligible）。Alice 先发送一次：`Idempotency-Key: a2-seq-1`，Body `{"course_id": <FIRST_AID_ID>}`，记录响应 `R1`、证书数（East 2）、审计数、操作记录数。
- **Steps**：
  1. Alice 原样重发相同请求（同 token、同 key、同 body）。
  2. 比较 `R1` 与重放响应；再次查询数据库计数与 `bulk_operations`。
- **Expected**：
  - 两次均返回 `200`，响应 JSON 完全一致（`operation_id`、outcomes、summary、证书 id/serial 均相同）。
  - 数据库没有新增证书或审计事件；Sofia 只有 1 张证书、1 条 `issued` 审计。
  - 该 key 在 `bulk_operations` 中只有 1 条记录。

### A2-02 并发重放同一批量请求（A2）

- **Precondition**：fresh seed；East First Aid 202 仅 Sofia Rossi eligible。准备 N=5 个完全相同的请求（同 token、`Idempotency-Key: a2-conc-1`、同 body `{"course_id": <FIRST_AID_ID>}`）。
- **Steps**：
  1. 使用线程/并发客户端同时发送 5 个请求，收集全部 HTTP 状态与响应体。
  2. 查询数据库：Sofia 的证书数量、该证书的审计数量、该 key 的操作记录数量。
- **Expected**：
  - 5 个请求全部返回 `200`（无 500/503），响应 JSON 全部一致（同一 `operation_id`、同一证书 id/serial、同一 outcomes 与 summary）。
  - 只生成 1 张新证书（Sofia）；该证书只有 1 条 `issued` 审计事件；只存在 1 条该 key 的 `bulk_operations` 记录。
  - 没有多余证书、审计或重复操作。

### A3-01 同一幂等键用于不同课程（A3）

- **Precondition**：fresh seed。Alice 先请求 East Safety 101（`Idempotency-Key: a3-key-1`）并记录响应 `R1`、East 证书/审计数；East First Aid 202 此时证书数为 0。
- **Steps**：
  1. Alice 使用同一个 key `a3-key-1` 请求 East First Aid 202（Body `{"course_id": <FIRST_AID_ID>}`）。
  2. 查询 East 证书/审计数、`bulk_operations` 中该 key 的记录。
  3. 再用原 key + 原 Safety 101 body 重放。
- **Expected**：
  - 第 1 步返回 `409`，`error.code = "idempotency_conflict"`；不执行第二次操作。
  - First Aid 202 仍为 0 张证书；East 证书/审计总数与第 1 次操作后一致；该 key 仍只有 1 条操作记录，且其 `response_json` 未被覆盖。
  - 第 3 步返回 `200`，响应与 `R1` 一致；无新增证书/审计。

### A3-02 同一幂等键用于不同载荷（A3）

- **Precondition**：fresh seed。Alice 先请求 East First Aid 202，`Idempotency-Key: a3-payload-1`，Body `{"course_id": <FIRST_AID_ID>}`，得到 `200` 响应 `R1`。
- **Steps**：
  1. Alice 用同一 key，Body 改为 `{"course_id": <FIRST_AID_ID>, "note": "changed"}` 请求。
  2. Alice 用同一 key，Body 仍为等价载荷但改变 JSON 空白/键顺序（例如 `{ "course_id" : <FIRST_AID_ID> }`）请求。
  3. Alice 使用新 key `a3-extra-1`，Body 为 `{"course_id": <FIRST_AID_ID>, "note": "changed"}`。
- **Expected**：
  - 第 1 步返回 `409`，`error.code = "idempotency_conflict"`；不新增证书/审计，不覆盖原响应。
  - 第 2 步（语义相同、仅 JSON 格式不同的载荷）指纹相同，返回 `200` 且响应与 `R1` 一致；不新增证书/审计。
  - 第 3 步（新 key 但含额外字段）返回 `400`，`error.code = "bad_request"`；不新增证书/审计，不产生 `a3-extra-1` 的 `bulk_operations` 记录。
  - 原操作记录与 `R1` 保持一致。

### ISS-03 新幂等键重复颁发同一课程

- **Precondition**：fresh seed；已执行 ISS-01（East Safety 101 的 completed 学员 Alex Lee、Priya Nair、Mei Chen 均有证书，Omar 仍 incomplete）。
- **Steps**：
  1. Alice 请求 `POST /api/certificates/bulk-issue`，`Idempotency-Key: iss-3-key`，Body `{"course_id": <SAFETY_ID>}`。
- **Expected**：
  - 返回 `200`；新操作记录生成（operation_id 不同于 ISS-01）。
  - 所有 completed 学员（Alex Lee、Priya Nair、Mei Chen）均为 `skipped`，`reason = "already_certified"`；Omar Haddad 为 `skipped`，`reason = "incomplete_enrollment"`。
  - `summary = {"issued": 0, "skipped": 4, "failed": 0}`；不新增证书或审计事件。

### ISS-04 不同幂等键并发颁发同一课程（加固）

- **Precondition**：fresh seed；East First Aid 202 仅 Sofia Rossi eligible；记录 East 证书数 = 1、审计数 = 1。
- **Steps**：
  1. 同时发送两个批量颁发请求（均指向 East First Aid 202）：key 分别为 `iss-4-a`、`iss-4-b`。
  2. 检查两个响应及数据库。
- **Expected**：
  - 两个请求均返回 `200`；数据库只新增 1 张 Sofia 证书、1 条 `issued` 审计。
  - 一个响应中 Sofia 为 `issued`，另一个响应中 Sofia 为 `skipped`、`reason = "already_certified"`（顺序可能互换），`issued` 总数为 1。
  - `bulk_operations` 中两条 key 各有一条记录；无重复证书或重复审计。

---

## 5. 详情、时间与撤销（A5、A7）

### DET-01 证书详情与租户本地时间（A5）

- **Precondition**：fresh seed。Alice 通过列表搜索 `Mei Chen` 找到 East 预置证书 `EAST_CERT_MEI`；Bob 通过列表搜索 `Noah Williams` 找到 West 预置证书 `WEST_CERT_NOAH`。
- **Steps**：
  1. Alice 请求 `GET /api/certificates/{EAST_CERT_MEI}`。
  2. Bob 请求 `GET /api/certificates/{WEST_CERT_NOAH}`。
- **Expected**：
  - East（Mei Chen）：`course.title = "Safety 101"`、`learner.name = "Mei Chen"`、`issued_at_utc = "2026-01-10T13:30:00Z"`、`issued_at_local = "2026-01-11 00:30"`、`issue_date_local = "2026-01-11"`、`status = "active"`、`revoked_at_utc = null`、`revoked_at_local = null`。
  - West（Noah Williams）：`issued_at_utc = "2026-01-10T13:30:00Z"`、`issued_at_local = "2026-01-10 21:30"`、`issue_date_local = "2026-01-10"`、`status = "active"`。
  - 两张证书的 `serial_number` 非空且各自唯一。

### TZ-01 列表与 CSV 的本地日期（A5）

- **Precondition**：fresh seed；Alice 搜索 `Mei Chen`，Bob 搜索 `Noah Williams`。
- **Steps**：
  1. Alice 请求 `GET /api/certificates?search=Mei%20Chen&sort=issue_date&order=desc`。
  2. Bob 请求 `GET /api/certificates?search=Noah%20Williams&sort=issue_date&order=desc`。
  3. Alice 请求导出 `GET /api/certificates/export?search=Mei%20Chen&sort=issue_date&order=desc`；Bob 对 `Noah%20Williams` 做同样请求。
- **Expected**：
  - East 列表：`issue_date_local = "2026-01-11"`、`issued_at_local = "2026-01-11 00:30"`，`issued_at_utc = "2026-01-10T13:30:00Z"`。
  - West 列表：`issue_date_local = "2026-01-10"`、`issued_at_local = "2026-01-10 21:30"`。
  - CSV 的 `issue_date` 列：East 行为 `2026-01-11`，West 行为 `2026-01-10`；导出保留搜索条件（各 1 条数据行）。

### A7-01 首次撤销并写入审计（A7）

- **Precondition**：fresh seed；East 预置证书 `EAST_CERT_MEI` 为 `active`，该证书 `issued` 审计数 = 1、`revoked` 审计数 = 0。
- **Steps**：
  1. Alice 请求 `POST /api/certificates/{EAST_CERT_MEI}/revoke`。
  2. 再请求 `GET /api/certificates/{EAST_CERT_MEI}`。
  3. 查询该证书的审计事件与 East 审计总数。
- **Expected**：
  - 撤销响应为 `200`，返回的证书详情 `status = "revoked"`，`revoked_at_utc` 与 `revoked_at_local` 非空且格式正确（UTC 与 East 本地时间一致）。
  - 详情接口返回同样为 `revoked`，`revoked_at_utc` 与撤销响应一致。
  - 数据库该证书 `revoked` 审计恰为 1 条，actor 为 Alice、tenant 为 East、`action = "revoked"`、`occurred_at_utc = revoked_at_utc`；原 `issued` 审计仍为 1 条。

### A7-02 重复撤销不产生重复审计（A7）

- **Precondition**：接着 A7-01（`EAST_CERT_MEI` 已 revoked）；或使用另一张已撤销的证书。记录该证书 `revoked` 审计数 = 1、`revoked_at_utc`。
- **Steps**：
  1. Alice 再次请求 `POST /api/certificates/{EAST_CERT_MEI}/revoke`（可连续执行两次）。
  2. 再次查询证书详情与审计。
- **Expected**：
  - 每次均返回 `200`，状态仍为 `revoked`，`revoked_at_utc` 与首次撤销一致（不被更新）。
  - 该证书 `revoked` 审计数始终为 1；East 审计总数不变。

### A7-03 并发撤销只产生一条审计

- **Precondition**：fresh seed；Alice 先对 East First Aid 202 批量颁发（`Idempotency-Key: a7-conc-setup`），得到 Sofia Rossi 的 active 证书；记录其 `revoked` 审计数 = 0。
- **Steps**：
  1. 并发发送 5 个相同请求：Alice 对 Sofia 的证书执行 `POST /api/certificates/{id}/revoke`。
  2. 收集所有响应与数据库审计。
- **Expected**：
  - 5 个请求全部返回 `200`，无 500/503；所有响应中的 `revoked_at_utc` 相同，`status = "revoked"`。
  - 该证书 `revoked` 审计恰为 1 条，`issued` 审计仍为 1 条；无重复审计。

### AUD-01 审计规则汇总核对

- **Precondition**：fresh seed；Alice 执行：① East Safety 101 批量颁发（key `audit-1`，新增 2 张证书，跳过 2 人）；② 用同 key 重放；③ 撤销其中 1 张新证书；④ 再次撤销同一证书。
- **Steps**：
  1. 查询 East 租户全部 `audit_events`，按 action 分组计数，并逐证书检查审计条数。
- **Expected**：
  - 预置 Mei 证书的 `issued` 审计 1 条；新增的 2 张证书各恰好 1 条 `issued` 审计；被跳过学员无审计。
  - 被撤销的 1 张新证书恰好 1 条 `revoked` 审计；重复撤销/重放不增加审计。
  - East 租户 `issued` 审计总数 = 3（预置 1 + 新增 2），`revoked` 总数 = 1。
  - 每条审计的 `tenant_id`、`certificate_id`、`actor_admin_id`、`action`、`occurred_at_utc` 均正确；不存在已颁发但无 `issued` 审计的证书，也不存在 skipped 学员的证书。

---

## 6. CSV 导出

### EXP-01 基础 CSV 导出、搜索排序保留与转义

- **Precondition**：fresh seed；Alice 对 East Safety 101 批量颁发（`Idempotency-Key: exp-1`），East 有 3 张证书（Mei Chen、Alex Lee、Priya Nair）。
- **Steps**：
  1. Alice 请求 `GET /api/certificates?sort=issue_date&order=asc&page_size=1`，并（分页）记录全部 3 行的顺序；再请求 `GET /api/certificates/export?sort=issue_date&order=asc`。
  2. Alice 请求 `GET /api/certificates/export?search=Alex&sort=learner_name&order=asc`。
  3. 检查响应头、BOM/编码、行尾、列结构。
  4. （可选，使用测试夹具）在数据库插入一名姓名为 `Lee, "A"` 的学员并为其生成证书，然后导出并检查该行。
- **Expected**：
  - 第 1 步：CSV 表头恰为 `learner_name,course_title,serial_number,issue_date`；数据行 3 行（忽略 `page_size=1`），顺序与列表中同 sort/order 的全量顺序一致（并列时 id 升序）。
  - 第 2 步：仅导出匹配 `Alex` 的 1 行；保留搜索与排序参数。
  - 响应头：`Content-Type: text/csv; charset=utf-8`、`Content-Disposition: attachment; filename="certificates.csv"`；UTF-8 无 BOM；行尾为 CRLF。
  - `issue_date` 为 `YYYY-MM-DD` 租户本地日期。
  - （可选夹具）姓名 `Lee, "A"` 正确输出为 `"Lee, ""A"""`，列数不被打乱。

### EXP-02 排序字段等值的行在重复导出中顺序一致

- **Precondition**：沿用 EXP-01 的 East 数据（3 张证书的 `course_title` 均为 `Safety 101`，存在排序字段等值行）。
- **Steps**：
  1. Alice 请求 `GET /api/certificates/export?sort=course_title&order=asc&page_size=100`，保存为 CSV1。
  2. 以完全相同参数再请求一次，保存为 CSV2。
  3. 比较 CSV1 与 CSV2，并核对 Safety 101 并列组内的 serial/id 顺序。
- **Expected**：
  - CSV1 与 CSV2 字节完全一致。
  - 排序字段值相等（course_title 同为 `Safety 101`）的行相对顺序稳定，按 `certificates.id ASC` 排列；无随机顺序。

---

## 7. 10 万行数据与 A6

### GEN-01 默认快速启动数据集

- **Precondition**：删除默认数据库 `back-end/app.db`，执行默认启动/初始化流程（不运行生成脚本）。
- **Steps**：
  1. 检查数据库与管理员的列表/导出。
- **Expected**：
  - East 证书数 = 1（Mei Chen），West 证书数 = 1（Noah Williams）；均无 `Load Course ...` 课程、`Load Learner` 学员或 `LOAD-` 编号证书。
  - 默认数据满足 DATA-01 与第 4 节 Demo 数据要求，说明 10 万行生成不改变默认快速启动数据集。

### GEN-02 首次运行 10 万行生成脚本

- **Precondition**：默认 `back-end/app.db` 为 fresh seed（East 证书数 = 1、West 证书数 = 1）；记录 `app.db` 的校验和及完整计数；确认 `back-end/loadtest.db` 不存在。
- **Steps**：
  1. 在项目根目录运行默认生成命令：
     `.\generate-100k.cmd`（等价于 `back-end\.venv\Scripts\python.exe back-end\generate_100k.py --tenant East --count 100000`，默认目标为 `back-end/loadtest.db`）。
  2. 检查 `back-end/loadtest.db` 已创建，查询该库的全局课程计数、East 学员/enrollment/证书/审计计数及排序字段分布；确认 Demo 行仍存在；确认 West 的学员/enrollment/证书/审计未变化；确认 Bob 的 `GET /api/courses` 也返回新增的全局生成课程（可带 `--db back-end\loadtest.db` 启动应用验证接口）。
  3. 检查原 `back-end/app.db` 的校验和及完整内容/计数，确认生成过程未修改默认数据库。
- **Expected**：
  - 脚本成功退出（退出码 0），输出行包含 `db_path=...\back-end\loadtest.db`。
  - `back-end/loadtest.db` 的全局 `courses` 表新增 100 门生成课程（`Load Course 001` … `Load Course 100`，只插入一次、不按租户重复）；East 生成学员 1000 名（姓名均为 `Load Learner`）、生成 completed enrollment 100,000 条、生成证书 100,000 张（serial 为 `LOAD-E-000001` … `LOAD-E-100000`，唯一）、对应 `issued` 审计 100,000 条（actor 为 Alice）。
  - 生成证书均为 active，`issued_local_date` 为 East 本地日期；存在等值行：`learner_name` 全部相同、每门课程标题重复 1000 次、所有行仅落在 10 个不同本地日期上。
  - `loadtest.db` 中 East 总证书数 = 100,001（该库默认 1 + 生成 100,000）；原有 Demo 课程/学员/证书/审计未被删除或修改；West 仍为 1 张证书，且无生成学员/enrollment/证书/审计。
  - 原 `back-end/app.db` 与运行前完全一致，仍只有默认 Demo 数据（无 `Load Course` / `Load Learner` / `LOAD-` 数据）。
  - 因课程目录全局共享，Bob 的 `GET /api/courses`（连接 `loadtest.db` 时）也能看到 `Load Course 001` … `Load Course 100`；这属于预期行为，不改变 West 的学员/证书数据。
  - 默认启动流程不会自动运行生成脚本（对照 GEN-01）。

### GEN-03 重复运行生成脚本不重复生成

- **Precondition**：已完成 GEN-02（`back-end/loadtest.db` 中 East 生成证书 100,000 张，总证书 100,001 张）；记录 `back-end/app.db` 的校验和。
- **Steps**：
  1. 以相同参数再次运行生成脚本。
  2. 查询 `back-end/loadtest.db` 中 East 生成证书数、总证书数、serial 唯一性及 Demo 数据，并检查 `back-end/app.db` 校验和。
- **Expected**：
  - 脚本成功退出；`loadtest.db` 中 East 生成证书数仍为 100,000（不是 200,000），总证书数仍为 100,001。
  - 全局生成课程仍为 100 门且无重复标题；`LOAD-` 前缀编号无重复；Demo 证书/课程/学员仍在；West 的学员/enrollment/证书/审计仍未变化。
  - 生成数据分布（10 个日期、100 门课程、1000 名同名学员）保持一致。
  - `back-end/app.db` 未被修改（校验和不变）。

### A6-01 10 万行导出两次与并列顺序稳定（A6）

- **Precondition**：已完成 GEN-02；通过 `.\start.cmd --db back-end\loadtest.db` 启动应用，`loadtest.db` 中 East 有 100,000 条 `Load Learner` 生成证书 + 1 条 Demo 证书；Alice token 有效。选择 `search=Load Learner`（仅匹配生成学员，共 100,000 行），`sort=issue_date&order=asc`（10 个日期，存在大量等值行，并列按 id 升序）。
- **Steps**：
  1. 记录开始时间，Alice 请求 `GET /api/certificates/export?search=Load%20Learner&sort=issue_date&order=asc`，完整接收并保存 CSV1，记录耗时。
  2. 相同参数再次导出，保存 CSV2，记录耗时。
  3. 校验 CSV1/CSV2：数据行数、表头、行内容集合、排序（含并列顺序）及两者一致性。
  4. 与同参数的列表结果（或直接按相同 ORDER BY 查询数据库）对比。
- **Expected**：
  - 两次导出均在 **60 秒内**完成（HTTP 200，完整 CSV）。
  - 每次 CSV 恰有 1 行表头 + **100,000** 行数据；不包含 Demo 行（不匹配 `Load Learner`）或其他租户行。
  - 每行包含正确列 `learner_name,course_title,serial_number,issue_date`；数据与 DB 中匹配的 East 生成证书精确一致（编号集合一致），顺序为 `issue_date ASC, id ASC`。
  - 排序字段等值的行（同一日期）相对顺序在 CSV1 与 CSV2 中一致；理想情况下 CSV1 与 CSV2 字节完全一致。
  - 导出过程无 500/503，无数据截断。

### A6-02 导出进行中列表请求成功（A6）

- **Precondition**：已完成 GEN-02；应用以 `--db back-end\loadtest.db` 启动且 Alice token 有效；启动一个与 A6-01 相同的 10 万行导出请求（在独立线程/客户端连接中，读取响应流并保持到完成）。
- **Steps**：
  1. 发起 `GET /api/certificates/export?search=Load%20Learner&sort=issue_date&order=asc`，在收到响应头/开始接收流后（例如等待 0.2–0.5 秒，确保导出尚未完成，或使用慢速读取）保持导出进行中。
  2. 在导出尚未完成期间，由另一个连接请求 `GET /api/certificates?page=1&page_size=20&sort=issue_date&order=asc`（Alice token）。
  3. 等待导出完成。
- **Expected**：
  - 导出进行期间列表请求返回 `200` 且为合法 JSON（含 `items`、`total` 等字段），请求成功，不出现 500、数据库 locked 或长时间阻塞。
  - 导出仍正常完成，耗时 ≤60 秒，CSV 数据正确（可由 A6-01 同步验证）；两者互不破坏。
  - 列表请求在导出期间可正常返回（不要求与导出串行）。

### GEN-04 通过 `--db` 指定独立数据库并由应用访问

- **Precondition**：`back-end/app.db` 为 fresh seed 并记录其校验和；`back-end/custom-loadtest.db` 不存在。
- **Steps**：
  1. 运行 `.\generate-100k.cmd --db back-end\custom-loadtest.db --count 5`。
  2. 检查 `back-end/custom-loadtest.db` 已创建，包含 5 张 East 生成证书和默认 Demo 数据；检查 `back-end/app.db` 校验和不变。
  3. 以 `.\start.cmd --db back-end\custom-loadtest.db`（或 `back-end\.venv\Scripts\python.exe back-end\app.py --db back-end\custom-loadtest.db`）启动应用，使用 Alice 调用 `GET /api/certificates`。
- **Expected**：
  - 生成脚本成功，输出 `db_path=...\back-end\custom-loadtest.db`；指定库中生成证书数为 5，`back-end/app.db` 未被修改。
  - 应用连接到指定库：Alice 列表可见 5 张 `LOAD-E-` 生成证书及 Demo 证书；West 数据仍为默认 Demo；未传 `--db` 时应用仍使用默认 `back-end/app.db`。

---

## 8. 前端 UI 测试

> 说明：浏览器打开后端托管的页面；DevTools Network 可验证请求头与请求次数。

### UI-01 Actor 选择与租户数据切换

- **Precondition**：fresh seed；页面正常加载。
- **Steps**：
  1. 在 Actor 选择器选择 `Alice (East)`，观察页面数据与 Network 请求头。
  2. 切换到 `Bob (West)`，观察列表、课程下拉与请求头；再切回 Alice。
- **Expected**：
  - 选择器包含 Alice（East）与 Bob（West）两个可选 actor。
  - 每次 API 请求都携带所选 actor 的 `X-Actor-Token`（Alice 为 `alice-east-token`，Bob 为 `bob-west-token`）。
  - 切换后列表/详情数据完全属于新租户，不残留上一租户数据；Alice 可见 East 学员（Mei Chen 等），Bob 只可见 West 数据（Noah Williams 等）。
  - 课程下拉来自全局目录，Alice 与 Bob 看到相同的课程列表（如默认的 Safety 101、First Aid 202；生成数据后两租户也都会看到全局 Load Course），切换 actor 不会出现租户专属课程。

### UI-02 列表 loading、empty、error 状态

- **Precondition**：fresh seed；打开浏览器，可使用 DevTools 网络限速/阻断或停止后端模拟异常。
- **Steps**：
  1. 刷新列表（在网络延迟下观察加载状态）。
  2. 搜索不存在的字符串（如 `zzzz-no-match`）。
  3. 模拟请求失败（停止后端或阻断 `/api/certificates` 请求）。
- **Expected**：
  - 加载中显示明确的 loading 状态（不把旧数据当新结果）。
  - 搜索无结果显示 empty 状态。
  - 请求失败显示 error 状态及错误信息，并提供重试入口；恢复后重试可正常加载。

### UI-03 批量颁发防重复提交与逐学员结果

- **Precondition**：fresh seed；Alice 选中；East Safety 101 尚未颁发。
- **Steps**：
  1. 选择课程 `Safety 101`，点击提交；在请求进行中快速多次点击提交按钮（可配合网络限速）。
  2. 查看 Network 请求数、操作状态与结果区域；等待完成后查看列表。
- **Expected**：
  - 请求期间提交按钮禁用/显示进行中状态；重复点击不会发送多个请求（仅一次批量颁发请求）。
  - 展示操作状态（进行中 → 成功）与逐学员结果：Alex Lee issued、Priya Nair issued、Omar Haddad skipped（incomplete_enrollment）、Mei Chen skipped（already_certified）；summary 为 issued=2、skipped=2、failed=0。
  - 完成后列表刷新出现新证书；没有重复证书或重复操作。

### UI-04 证书详情与撤销确认

- **Precondition**：fresh seed；Alice 选中；存在 active 证书（如 Mei Chen 的预置证书）。
- **Steps**：
  1. 搜索/打开 Mei Chen 的证书详情，核对字段。
  2. 点击撤销，观察确认对话框；选择取消。
  3. 再次点击撤销并确认；查看详情状态、列表和数据库审计（可选）。
- **Expected**：
  - 详情展示证书编号、课程 Safety 101、学员 Mei Chen、本地颁发时间 `2026-01-11 00:30`、状态 active。
  - 点击撤销先出现确认框；取消时不发送撤销请求、状态不变。
  - 确认后发送一次撤销请求，进行中按钮禁用；完成后状态更新为 revoked（显示撤销时间）；审计新增 1 条 revoked，重复确认不会重复写审计。

### UI-05 CSV 导出保留搜索排序与导出期间列表可用

- **Precondition**：fresh seed + Alice 已有若干证书；或已完成 GEN-02 以便观察较长导出。页面中设置搜索条件（如 `Alex`）与排序（如 `learner_name asc`），可设置较小分页大小（如 10）。
- **Steps**：
  1. 点击导出按钮，观察导出请求的 query 参数与导出进行中 UI 状态。
  2. 等待下载完成后检查 CSV 行与顺序。
  3. （有 10 万行数据时）导出期间在页面上执行列表分页/搜索，观察列表是否仍可成功请求。
- **Expected**：
  - 导出请求携带当前搜索/排序参数，下载的 CSV 包含全部匹配行（不仅仅是当前页），顺序与当前排序一致。
  - 导出按钮显示进行中状态并禁用；下载触发文件名 `certificates.csv`。
  - 导出进行中列表仍可操作/请求成功，不出现阻塞或错误；如导出失败则显示错误信息。

---

## 9. 验收场景覆盖矩阵

| 验收场景 | 覆盖用例 |
|---|---|
| A1 租户隔离 | A1-01、A1-02、A1-03、A1-04、UI-01 |
| A2 重试安全（顺序与并发幂等） | A2-01、A2-02、ISS-04、UI-03 |
| A3 幂等键误用 | A3-01、A3-02 |
| A4 学员结果 | ISS-01、ISS-03、UI-03 |
| A5 DST 与本地日期 | DET-01、TZ-01 |
| A6 导出增长（10 万行） | GEN-01、GEN-02、GEN-03、A6-01、A6-02 |
| A7 撤销审计 | A7-01、A7-02、A7-03、AUD-01、UI-04 |

功能层面覆盖：

- 列表 loading/empty/error：UI-02
- 批量颁发防重复提交与逐学员结果：UI-03
- 撤销确认与审计：UI-04、A7-01、A7-02、A7-03
- 导出保留搜索与排序：EXP-01、UI-05
- Demo 数据与 10 万行生成：DATA-01、GEN-01、GEN-02、GEN-03

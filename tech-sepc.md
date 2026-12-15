# 技术方案（tech-sepc.md）

- 状态：已确认
- 依据：[requirements.md](requirements.md)（已确认）
- 范围：总体架构、数据模型、API 设计、租户隔离/幂等/并发/时区/导出方案、种子数据与 100,000 行生成、前端实现方案

## 1. 总体架构

- **后端**：Python 3.12 + Flask，SQLite 文件数据库（默认 `back-end/app.db` 并纳入仓库；可通过 `--db` 或环境变量 `OCEAN_AI_DB_PATH` 覆盖，`--db` 优先）
- **服务方式**：Waitress 多线程 WSGI（线程数 ≥ 8），保证导出、列表、并发批量请求可同时处理
- **前端**：Vue 3 全局构建版本（本地 vendored，无构建步骤、无 Node 依赖），静态文件放在 `front-end/`，由 Flask 托管
- **依赖**：Flask、waitress、tzdata（Windows 下 `zoneinfo` 需要 tzdata 提供 IANA 时区数据）
- **目录规划**：

```
back-end/
  app.py              # Flask 应用、路由、静态托管
  db.py               # 连接、PRAGMA、事务、schema 初始化
  auth.py             # X-Actor-Token -> admin + tenant
  services/           # 证书列表/批量颁发/撤销/导出逻辑
  schema.sql
  seed.py             # 默认 Demo 数据
  generate_100k.py    # 10 万行生成脚本
front-end/
  index.html
  app.js
  styles.css
  vendor/vue.global.prod.js
```

### SQLite 运行配置

- 每个请求/线程使用独立连接（不跨线程共享连接），请求结束时关闭
- 连接初始化：`PRAGMA foreign_keys = ON`、`PRAGMA journal_mode = WAL`、`PRAGMA synchronous = NORMAL`、`PRAGMA busy_timeout = 10000`
- 写操作使用显式 `BEGIN IMMEDIATE` 事务，异常时回滚；避免先读后写的锁升级问题
- 读操作不获取写锁；导出使用只读连接与流式查询，WAL 保证导出进行时列表仍可读

## 2. 数据模型（SQLite）

除全局共享的 `courses` 外，所有租户拥有的表都包含 `tenant_id`，相关查询都以 actor 的 `tenant_id` 过滤。时间统一以 UTC ISO 8601 字符串存储（如 `2026-01-10T13:30:00Z`）。

### 2.1 tenants

| 字段 | 类型/约束 |
|---|---|
| id | INTEGER PRIMARY KEY AUTOINCREMENT |
| name | TEXT NOT NULL UNIQUE |
| timezone | TEXT NOT NULL（IANA 时区，如 `Australia/Sydney`） |

### 2.2 admins

| 字段 | 类型/约束 |
|---|---|
| id | INTEGER PRIMARY KEY AUTOINCREMENT |
| tenant_id | INTEGER NOT NULL REFERENCES tenants(id) |
| email | TEXT NOT NULL UNIQUE |
| token | TEXT NOT NULL UNIQUE（用于 `X-Actor-Token`） |

### 2.3 courses

| 字段 | 类型/约束 |
|---|---|
| id | INTEGER PRIMARY KEY AUTOINCREMENT |
| title | TEXT NOT NULL |
| — | UNIQUE(title) |

`courses` 是全局共享的课程目录，不绑定租户；所有租户读取同一份课程列表（仍要求认证）。

### 2.4 learners

| 字段 | 类型/约束 |
|---|---|
| id | INTEGER PRIMARY KEY AUTOINCREMENT |
| tenant_id | INTEGER NOT NULL REFERENCES tenants(id) |
| name | TEXT NOT NULL（不要求租户内唯一） |

索引：`(tenant_id, name)`。

### 2.5 enrollments

| 字段 | 类型/约束 |
|---|---|
| id | INTEGER PRIMARY KEY AUTOINCREMENT |
| tenant_id | INTEGER NOT NULL REFERENCES tenants(id) |
| course_id | INTEGER NOT NULL REFERENCES courses(id) |
| learner_id | INTEGER NOT NULL REFERENCES learners(id) |
| status | TEXT NOT NULL CHECK(status IN ('completed','incomplete')) |
| — | UNIQUE(tenant_id, course_id, learner_id) |

### 2.6 certificates

| 字段 | 类型/约束 |
|---|---|
| id | INTEGER PRIMARY KEY AUTOINCREMENT |
| tenant_id | INTEGER NOT NULL REFERENCES tenants(id) |
| course_id | INTEGER NOT NULL REFERENCES courses(id) |
| learner_id | INTEGER NOT NULL REFERENCES learners(id) |
| serial_number | TEXT NOT NULL UNIQUE |
| issued_at_utc | TEXT NOT NULL |
| issued_local_date | TEXT NOT NULL（`YYYY-MM-DD`，租户本地日历日期，写入时计算） |
| status | TEXT NOT NULL CHECK(status IN ('active','revoked')) DEFAULT 'active' |
| revoked_at_utc | TEXT NULL |
| — | UNIQUE(tenant_id, course_id, learner_id)（保证同一学员同一课程最多一张证书） |

索引：`(tenant_id, issued_local_date, id)`、`(tenant_id, course_id, learner_id)` 由唯一约束提供。

`serial_number` 由服务端生成：`CERT-{E|W}-{12位十六进制随机串}`，冲突时重试。

### 2.7 audit_events

| 字段 | 类型/约束 |
|---|---|
| id | INTEGER PRIMARY KEY AUTOINCREMENT |
| tenant_id | INTEGER NOT NULL REFERENCES tenants(id) |
| certificate_id | INTEGER NOT NULL REFERENCES certificates(id) |
| action | TEXT NOT NULL CHECK(action IN ('issued','revoked')) |
| actor_admin_id | INTEGER NOT NULL REFERENCES admins(id) |
| occurred_at_utc | TEXT NOT NULL |
| operation_id | INTEGER NULL REFERENCES bulk_operations(id)（批量颁发产生的事件） |
| — | UNIQUE(certificate_id, action)（每个证书至多一条 issued、至多一条 revoked） |

索引：`(tenant_id, certificate_id)`。唯一约束在数据库层保证 A2/A7 的“恰好一条审计”。

### 2.8 bulk_operations

| 字段 | 类型/约束 |
|---|---|
| id | INTEGER PRIMARY KEY AUTOINCREMENT |
| tenant_id | INTEGER NOT NULL REFERENCES tenants(id) |
| idempotency_key | TEXT NOT NULL |
| request_fingerprint | TEXT NOT NULL（SHA-256） |
| response_json | TEXT NOT NULL（完整响应快照） |
| created_at_utc | TEXT NOT NULL |
| — | UNIQUE(tenant_id, idempotency_key) |

### 2.9 时间处理

- 写入时用 `datetime.now(timezone.utc)` 得到 UTC 时间
- 通过 `zoneinfo.ZoneInfo(tenant.timezone)` 换算租户本地时间：
  - `issued_at_local = utc.astimezone(tz).strftime("%Y-%m-%d %H:%M")`
  - `issued_local_date = utc.astimezone(tz).date().isoformat()`
- `issued_local_date` 在写入时计算并存储，用于列表排序与 CSV 导出（可走索引）；租户时区视为不可变
- 示例：UTC `2026-01-10T13:30:00Z`
  - East（Australia/Sydney，DST 期间 UTC+11）→ `2026-01-11 00:30`，本地日期 `2026-01-11`
  - West（Australia/Perth，UTC+8）→ `2026-01-10 21:30`，本地日期 `2026-01-10`

## 3. 认证与租户隔离

- 所有 `/api/*` 接口（除静态页面）都要求请求头 `X-Actor-Token`
  - 缺失或无效 → `401`，错误体 `{"error":{"code":"unauthorized","message":"..."}}`
  - 有效 token 对应唯一管理员及其租户；此后所有查询用该 `tenant_id`
- 请求中不接收、不信任任何租户标识，租户一律由 token 决定（query/header 中的租户字段不参与筛选；`bulk-issue` 新 key 的请求体只允许 `course_id`，含 `tenant_id` 等多余字段返回 400）
- 租户内数据访问统一模式：
  - 证书列表/导出/详情/撤销：`WHERE tenant_id = :actor_tenant`（按 ID 时再加 `id = :id`）
  - 课程：全局课程表，只校验存在性；批量处理的 enrollment/证书仍以 actor 的 `tenant_id` 限定
  - 不存在与跨租户统一返回 `404`（`not_found`），不泄露资源是否存在
- 写入的证书与审计事件必须带 actor 的 `tenant_id` 和 `actor_admin_id`
- 跨租户请求或携带租户字段的非法批量请求被拒绝时，不产生任何证书、审计事件或幂等操作记录

种子 token：

- `alice@east.test` → `alice-east-token`
- `bob@west.test` → `bob-west-token`

## 4. API 设计

通用约定：

- 基础路径 `/api`，请求/响应均为 JSON（CSV 导出除外），UTF-8
- 错误体统一为：

```json
{
  "error": {
    "code": "bad_request",
    "message": "Human readable message"
  }
}
```

| HTTP | code | 触发场景 |
|---|---|---|
| 401 | `unauthorized` | 缺失/无效 `X-Actor-Token` |
| 400 | `bad_request` | 参数缺失/类型或枚举非法、JSON 非法、缺少 `Idempotency-Key` |
| 404 | `not_found` | 资源不存在或属于其他租户 |
| 409 | `idempotency_conflict` | 同一幂等键对应不同请求载荷 |
| 500 | `internal_error` | 未预期的服务端错误 |
| 503 | `service_unavailable` | 数据库写入锁等待超时（非预期路径） |

通用响应模型：

**CertificateSummary**（列表项）

```json
{
  "id": 3,
  "serial_number": "CERT-E-AB12CD34EF56",
  "learner_id": 1,
  "learner_name": "Alex Lee",
  "course_id": 1,
  "course_title": "Safety 101",
  "issued_at_utc": "2026-12-15T12:00:00Z",
  "issued_at_local": "2026-12-15 23:00",
  "issue_date_local": "2026-12-15",
  "status": "active"
}
```

**CertificateDetail**（详情/撤销响应）

```json
{
  "id": 3,
  "serial_number": "CERT-E-AB12CD34EF56",
  "learner": { "id": 1, "name": "Alex Lee" },
  "course": { "id": 1, "title": "Safety 101" },
  "issued_at_utc": "2026-12-15T12:00:00Z",
  "issued_at_local": "2026-12-15 23:00",
  "issue_date_local": "2026-12-15",
  "status": "active",
  "revoked_at_utc": null,
  "revoked_at_local": null
}
```

### 4.1 `GET /api/me`

- **用途**：获取当前 actor 与租户信息
- **Request**：仅 `X-Actor-Token`
- **Response 200**：

```json
{
  "admin": { "id": 1, "email": "alice@east.test" },
  "tenant": { "id": 1, "name": "East", "timezone": "Australia/Sydney" }
}
```

- **隔离**：身份完全由 token 决定

### 4.2 `GET /api/courses`

- **用途**：批量颁发时选择课程（全局课程目录，所有租户相同）
- **Response 200**：

```json
{
  "courses": [
    { "id": 1, "title": "Safety 101" },
    { "id": 2, "title": "First Aid 202" }
  ]
}
```

- **隔离**：返回全局 `courses` 表全部课程（按 `id ASC`），不按租户过滤；Alice 与 Bob 得到相同的课程列表
- **幂等**：只读，天然幂等

### 4.3 `GET /api/certificates`（证书列表）

**Query 参数**：

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `search` | string | 空 | 按学员姓名或证书编号做不区分大小写的子串匹配；自动 trim；转义 `%`、`_`、`\`（`LIKE ... ESCAPE '\'`） |
| `page` | integer ≥1 | 1 | 页码；非法返回 400；超出范围返回空列表（total 仍为实际数量） |
| `page_size` | integer 1..100 | 20 | 每页数量；非法返回 400 |
| `sort` | enum | `issue_date` | `issue_date` / `learner_name` / `course_title` / `serial_number`；非法返回 400 |
| `order` | enum | `desc` | `asc` / `desc`；非法返回 400 |

**排序规则**：

- `issue_date` → `certificates.issued_local_date`（租户本地日历日期）
- 主排序字段按 `order` 升/降；**并列时固定按 `certificates.id ASC` 作为最终 tiebreaker**，列表与导出使用完全相同的 ORDER BY
- 例如 `sort=learner_name&order=desc` → `ORDER BY learners.name DESC, certificates.id ASC`

**Response 200**：

```json
{
  "items": [
    {
      "id": 1,
      "serial_number": "CERT-E-001122334455",
      "learner_id": 4,
      "learner_name": "Mei Chen",
      "course_id": 1,
      "course_title": "Safety 101",
      "issued_at_utc": "2026-01-10T13:30:00Z",
      "issued_at_local": "2026-01-11 00:30",
      "issue_date_local": "2026-01-11",
      "status": "active"
    }
  ],
  "page": 1,
  "page_size": 20,
  "total": 1,
  "total_pages": 1,
  "sort": "issue_date",
  "order": "desc",
  "search": ""
}
```

`total` 为当前过滤条件下（不限制租户外的）总行数；`total_pages = ceil(total / page_size)`（total 为 0 时为 0）。

- **隔离**：所有 JOIN 与 WHERE 都以 `certificates.tenant_id = actor.tenant_id` 限定；不返回其他租户任何行
- **幂等**：只读，无副作用

### 4.4 `GET /api/certificates/<id>`（证书详情）

- **Response 200**：`CertificateDetail`
- **404**：id 不存在或属于其他租户，统一返回 `404 not_found`
- **隔离**：`SELECT ... WHERE id = ? AND tenant_id = ?`
- **幂等**：只读

### 4.5 `POST /api/certificates/bulk-issue`（批量颁发）

**Headers**：

- `X-Actor-Token`（必需）
- `Idempotency-Key`（必需，1–255 个字符，不能为空或全空白；缺失/非法返回 400）

**Request Body**：

```json
{ "course_id": 1 }
```

只允许对象且仅包含 `course_id` 字段；`course_id` 必须为整数（非 bool）。指纹覆盖**完整请求体**（见幂等设计）。

**Response 200**：

```json
{
  "operation_id": 12,
  "idempotency_key": "a4-key-1",
  "course_id": 1,
  "course_title": "Safety 101",
  "outcomes": [
    {
      "learner_id": 1,
      "learner_name": "Alex Lee",
      "status": "issued",
      "reason": null,
      "certificate_id": 3,
      "serial_number": "CERT-E-AB12CD34EF56"
    },
    {
      "learner_id": 3,
      "learner_name": "Omar Haddad",
      "status": "skipped",
      "reason": "incomplete_enrollment",
      "certificate_id": null,
      "serial_number": null
    },
    {
      "learner_id": 4,
      "learner_name": "Mei Chen",
      "status": "skipped",
      "reason": "already_certified",
      "certificate_id": null,
      "serial_number": null
    }
  ],
  "summary": { "issued": 1, "skipped": 2, "failed": 0 }
}
```

**资格与结果规则**：

- 处理对象：该课程下当前租户的全部 enrollment（按 `learner_id ASC` 排序返回 outcomes）
- `incomplete` enrollment → `skipped`，`reason = "incomplete_enrollment"`
- 该学员在该租户该课程已有任意状态证书（`active` 或 `revoked`）→ `skipped`，`reason = "already_certified"`
- 否则 → `issued`：创建证书（status `active`，UTC 时间、本地日期、serial）并写入一条 `issued` 审计事件
- 单个学员处理异常 → `failed`，`reason` 为错误代码（如 `persistence_error`）；使用 SQLite SAVEPOINT 隔离，不影响其他学员；不写审计
- `skipped`/`failed` 不写审计事件，不创建证书
- `summary` 为各状态计数

**幂等与并发设计**：

1. 认证并获取 `tenant_id`；读取并校验 `Idempotency-Key`
2. 解析请求体为 JSON 对象（否则 400）；计算指纹：
   `sha256(json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False))`
3. 开启 `BEGIN IMMEDIATE` 写事务，查询 `bulk_operations WHERE tenant_id = ? AND idempotency_key = ?`
   - 已存在且指纹**相同**：直接返回存储的 `response_json`（HTTP 200），不产生任何新证书/审计/操作
   - 已存在且指纹**不同**：回滚并返回 `409 idempotency_conflict`，不执行、不覆盖原结果
   - 不存在：校验请求体仅含 `course_id` 且为整数（额外字段或非法类型返回 400）；再检查全局课程存在（`SELECT id FROM courses WHERE id = ?`，不存在返回 404 且回滚，不创建操作记录）
4. 创建 `bulk_operations` 记录（占位），遍历该课程 enrollment，逐学员处理（必要时 SAVEPOINT）
5. 完成全部学员后把完整响应（含 operation_id、outcomes、summary）写入 `response_json`，提交事务并返回 200
6. **并发重复请求**：SQLite `BEGIN IMMEDIATE` 将写请求串行化（`busy_timeout=10000`）；后到的同一幂等键请求在获得写锁后能看到前一个已提交的记录并返回同一响应，因此所有调用方得到相同结果。`UNIQUE(tenant_id, idempotency_key)` 作为数据库层兜底
7. **不同幂等键并发**：写事务串行化 + `UNIQUE(tenant_id, course_id, learner_id)`，后到者将已有证书学员判为 `already_certified`，不会产生重复证书或重复颁发审计
8. **重放语义**：即使后续证书状态发生变化，相同 key + 相同载荷仍返回首次存储的结果快照，不重新执行
9. **隔离**：课程为全局记录，仅校验存在；实际颁发/跳过对象只来自 actor 租户的 enrollment；新 key 请求体含租户字段等额外字段直接 400；校验失败不产生任何证书/审计/操作记录；重复 key + 不同载荷优先判定为 409

**错误响应**：

- 400 `bad_request`：缺少/非法幂等键、请求体非法、`course_id` 非法、新 key 请求体含 `tenant_id` 等额外字段
- 404 `not_found`：全局课程不存在（仅新 key 时）
- 409 `idempotency_conflict`：同 key 不同载荷
- 401 `unauthorized`

### 4.6 `POST /api/certificates/<id>/revoke`（撤销证书）

**Request**：仅 `X-Actor-Token`，无需请求体

**处理流程**：

1. `BEGIN IMMEDIATE`
2. `SELECT` 证书：`WHERE id = ? AND tenant_id = ?`；不存在 → 404（不写任何数据）
3. 若 `status = 'active'`：更新 `status='revoked'`、`revoked_at_utc=now`，写入一条 `revoked` 审计（action=`revoked`、证书 id、actor、tenant、occurred_at=now）；提交
4. 若已 `revoked`：不做任何修改、不写审计；提交 no-op
5. 返回 `CertificateDetail`（HTTP 200）

**幂等与并发**：

- 首次撤销与重复撤销均返回 200 + 当前证书详情；重复调用不新增审计（A7）
- 并发撤销通过 `BEGIN IMMEDIATE` 串行化；`UNIQUE(certificate_id, action)` 保证最多一条 `revoked` 审计
- 跨租户/不存在统一 404，不写审计，不改变状态

### 4.7 `GET /api/certificates/export`（CSV 导出）

**Query 参数**：`search`、`sort`、`order` 与列表完全一致；`page`、`page_size` 被忽略；不支持的 sort/order 返回 400（在开始流式输出前校验）

**Response 200**：

- `Content-Type: text/csv; charset=utf-8`
- `Content-Disposition: attachment; filename="certificates.csv"`
- UTF-8（无 BOM），CRLF 换行，RFC 4180 转义（含逗号/引号/换行的字段加引号，内部引号翻倍）
- 表头与行：

```csv
learner_name,course_title,serial_number,issue_date
Alex Lee,Safety 101,CERT-E-AB12CD34EF56,2026-12-15
Mei Chen,Safety 101,CERT-E-001122334455,2026-01-11
```

- `issue_date` 为租户本地日历日期（`issued_local_date`，`YYYY-MM-DD`）
- 导出当前过滤条件下**全部匹配行**（忽略分页），顺序与列表使用同一 ORDER BY（含 `id ASC` tiebreaker）

**隔离**：只导出 actor 所属租户的数据；查询以 `certificates.tenant_id = actor.tenant_id` 过滤

**流式与并发**：

- 在生成器内创建只读 SQLite 连接并执行单条 JOIN 查询，`fetchmany(1000)` 分批写出 CSV chunk
- 不在导出期间持有写锁；WAL 模式下导出读取快照的同时，其他连接可正常执行列表查询（独立连接、无共享状态）
- Waitress 多线程保证导出与列表请求并行处理
- 导出查询只访问一次数据库，不做 N+1 查询；依赖 `(tenant_id, issued_local_date, id)` 等索引支撑 100,000 行导出在 60 秒内完成

### 4.8 幂等/隔离设计汇总

| 端点 | 隔离方式 | 幂等/并发处理 |
|---|---|---|
| GET /api/me | token → admin/tenant | 只读 |
| GET /api/courses | 全局共享课程目录（认证后相同列表） | 只读 |
| GET /api/certificates | `certificates.tenant_id = actor.tenant_id` | 只读 |
| GET /api/certificates/{id} | `id + tenant_id`，跨租户 404 | 只读 |
| POST /api/certificates/bulk-issue | 课程为全局目录，仅校验存在；只处理 actor 租户 enrollment；新 key 含 `tenant_id` 等额外字段 400 且无副作用；同 key 冲突优先 409 | 幂等键（租户内）+ 指纹 + `BEGIN IMMEDIATE` + 唯一约束 |
| POST /api/certificates/{id}/revoke | `id + tenant_id`，跨租户 404 | 状态机条件更新 + `UNIQUE(certificate_id, action)` |
| GET /api/certificates/export | `certificates.tenant_id = actor.tenant_id` | 只读快照 + 流式输出，不阻塞列表 |

## 5. Demo 数据与 100,000 行生成

### 5.1 默认 Seed 数据

初始化逻辑：建表；仅当 `tenants` 为空时写入 seed（重复启动不重复写入）。

**租户与管理员**：

| 租户 | 时区 | 管理员 | token |
|---|---|---|---|
| East | Australia/Sydney | alice@east.test | `alice-east-token` |
| West | Australia/Perth | bob@west.test | `bob-west-token` |

**课程、学员、enrollment 与预置证书**：

`courses` 全局表只写入两门课程：`Safety 101`、`First Aid 202`（不按租户重复、不绑定租户）。下表的 enrollment 与证书按租户归属，均引用这两门全局课程。

| 租户 | 课程 | 学员 | enrollment 状态 | 证书 |
|---|---|---|---|---|
| East | Safety 101 | Alex Lee | completed | 无（eligible） |
| East | Safety 101 | Priya Nair | completed | 无（eligible） |
| East | Safety 101 | Omar Haddad | incomplete | 无 |
| East | Safety 101 | Mei Chen | completed | 已获证：active，`issued_at_utc = 2026-01-10T13:30:00Z`，本地 `2026-01-11 00:30`，`issued_local_date = 2026-01-11` |
| East | First Aid 202 | Sofia Rossi | completed | 无（eligible） |
| West | Safety 101 | Alex Lee | completed | 无（eligible） |
| West | Safety 101 | Jordan Kim | completed | 无（eligible） |
| West | Safety 101 | Sam Patel | incomplete | 无 |
| West | Safety 101 | Noah Williams | completed | 已获证：active，`issued_at_utc = 2026-01-10T13:30:00Z`，本地 `2026-01-10 21:30`，`issued_local_date = 2026-01-10` |
| West | First Aid 202 | Taylor Brooks | completed | 无（eligible） |

- 两个租户的 enrollment 都引用全局课程 `Safety 101` 与 `First Aid 202`（供 A3 使用“不同课程”场景）；两个租户各有自己的 `Alex Lee` learner 记录
- 两个预置证书各写入一条对应的 `issued` 审计事件（actor 为该租户管理员）
- 默认快速启动数据集不包含任何 100,000 行生成数据

### 5.2 100,000 行生成脚本

- 脚本：`back-end/generate_100k.py`，独立手动执行（默认启动不调用）；用虚拟环境 Python 运行
- 参数：`--tenant East --count 100000`（默认 East、100000）；`--db` 指定目标数据库，默认写入独立数据库 `back-end/loadtest.db`（不是 `back-end/app.db`）
- 若目标数据库不存在/为空，先执行建表与默认 seed，再追加生成数据
- 应用访问生成数据：`back-end\app.py --db back-end\loadtest.db` 或根目录 `.\start.cmd --db back-end\loadtest.db`；`--db` 优先于 `OCEAN_AI_DB_PATH`
- 生成数据（East 租户）：
  - 100 门生成课程写入全局 `courses` 表：`Load Course 001` … `Load Course 100`（全局共享，只插入一次，不按租户重复）
  - 1000 个生成学员：姓名均为 `Load Learner`
  - 1000 × 100 = 100,000 条 completed enrollment
  - 100,000 张证书：serial 为 `LOAD-E-000001` … `LOAD-E-100000`（唯一）；10 个不同的 UTC 签发时间循环使用（对应 East 本地日期，存在大量相同日期）；status 均为 active
  - 每条生成证书对应一条 `issued` 审计事件（actor 为 alice，operation_id 为空）
  - 排序字段等值行：`learner_name` 全相同；每门 `course_title` 重复 1000 次；`issue_date` 仅 10 个不同值（serial 保持唯一）
- 重复执行：确保全局生成课程存在（缺失时补齐，已有则复用，不删除、不重复插入）；删除目标租户此前生成的证书/审计/enrollment/生成学员（按课程名前缀 `Load Course `、学员名 `Load Learner`、serial 前缀 `LOAD-` 识别），再重新插入，最终该租户生成证书数保持 100,000，不产生重复；不删除默认 Demo 数据或其他租户数据
- 保证默认快速启动数据集不变的机制：seed 逻辑与生成脚本完全分离；生成脚本默认写入独立的 `back-end/loadtest.db`，不触碰默认 `back-end/app.db`；启动流程不调用生成脚本

## 6. 前端技术方案

- `front-end/index.html` 引入本地 `vendor/vue.global.prod.js`、`app.js`、`styles.css`；无构建步骤
- 单页应用，不引入路由/状态库；使用 Vue 3 `createApp` + 响应式状态

### 6.1 Actor 选择器

- 顶部选择器列出：`Alice (East)`（token `alice-east-token`）、`Bob (West)`（token `bob-west-token`）
- 当前 actor 保存在前端状态（可选 localStorage），切换后清空/刷新列表与详情；课程目录来自全局 `GET /api/courses`，切换 actor 后课程列表相同
- API 封装 `apiFetch(path, options)` 自动附加 `X-Actor-Token: <selected token>`；解析错误体用于提示

### 6.2 证书列表

- 搜索框（学员姓名或证书编号）、排序选择（issue_date / learner_name / course_title / serial_number + asc/desc）、分页控件
- 页面状态：`loading`（请求中显示加载态）、`empty`（total=0 且无错误）、`error`（显示错误信息与重试按钮）
- 列表展示编号、学员、课程、本地颁发时间、状态（active/revoked）；点击行进入详情
- 搜索/排序/页码状态保存在前端，供导出使用

### 6.3 批量颁发

- 课程下拉来自全局 `GET /api/courses`（所有 actor 相同）
- 提交时生成一个幂等键（`crypto.randomUUID()`），并在请求进行中设置 `submitting=true`，按钮禁用且忽略重复点击
- 若同一课程请求失败后重试（网络错误），复用同一幂等键；成功后刷新列表并生成新键（切换课程也生成新键）
- 展示操作状态（进行中/成功/失败）、`summary` 与每个学员的 `issued/skipped/failed` 结果及原因
- 409/404 等错误以明确消息展示

### 6.4 证书详情与撤销

- 详情视图/弹窗展示 `CertificateDetail` 全部字段（含 `issued_at_local`、状态）
- 撤销按钮先弹出确认（`window.confirm` 或自定义确认框）；取消不发请求
- 确认后请求撤销接口；进行中禁用按钮；成功后刷新详情与列表；失败显示错误

### 6.5 CSV 导出

- 导出按钮使用当前列表的 `search`/`sort`/`order` 调用导出接口
- 通过 `fetch` 携带 `X-Actor-Token` 获取 CSV（`blob`），用临时 `<a download>` 触发下载
- 导出进行中显示状态并禁用导出按钮；列表请求不阻塞、仍可操作；失败显示错误

## 7. 验证思路（对应 qa-cases.md）

- API 层使用 Flask 测试客户端或启动 Waitress 后进行真实 HTTP 请求
- A2 并发幂等、A7 并发撤销使用多线程并行请求；A6 使用生成脚本后并发发起导出与列表请求并计时
- 审计与数据计数直接查询 SQLite（`audit_events`、`certificates`、`bulk_operations`）验证
- UI 流程按 qa-cases.md 的 UI 用例在浏览器中验证（或后续阶段用浏览器自动化）

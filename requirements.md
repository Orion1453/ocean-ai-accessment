# 项目需求文档（requirements.md）

- 状态：**待确认**（作为起始需求文档，确认后再开始实现）
- 依据：技术面试需求 PDF（Certificate Admin Console）+ 已确认技术选型
- 范围：后端（数据模型与接口）、前端、Demo 数据与大数据量生成（对应任务 2–5）
- 说明：一条命令启动、验证命令、README、AI 证据、git 仓库及 `written-answers.md` 在后续阶段另行处理

## 1. 技术栈与通用约束

- 后端：**Python Flask + SQLite**（磁盘文件数据库，不能用内存库）；使用 `back-end/.venv` 虚拟环境
- 前端：**Vue 3 无构建模式**（不使用 Vite / Node 构建链），静态文件由 Flask 托管；Vue 3 资源本地存放，不依赖运行时访问 CDN
- 多租户：所有数据访问严格按 actor 所属 tenant 隔离，请求中不接收也不信任客户端传入的租户标识
- 身份：不做登录 UI；通过请求头 `X-Actor-Token` 识别 actor，缺失或无效返回 401；actor 绑定的租户即其数据范围
- 时间：数据库统一存 UTC，展示/排序/导出按租户时区（IANA，如 `Australia/Sydney`）换算，正确处理 DST
- 不做生产认证、云部署、通知及无关功能；核心行为正确优先于视觉打磨

## 2. 数据模型（SQLite）

| 实体 | 关键字段与约束 |
|---|---|
| tenants | id、name、timezone（IANA 时区名） |
| admins | id、tenant_id、email、token（唯一）；每个租户一个种子管理员 |
| courses | id、tenant_id、title |
| learners | id、tenant_id、name |
| enrollments | id、tenant_id、course_id、learner_id、status（`completed` / `incomplete`） |
| certificates | id、tenant_id、course_id、learner_id、serial_number（唯一）、issued_at_utc、status（`active` / `revoked`）、revoked_at_utc；唯一约束 `(tenant_id, course_id, learner_id)`，保证同一学员同一课程最多一张证书 |
| audit_events | id、tenant_id、certificate_id、action（`issued` / `revoked`）、actor_id、occurred_at_utc |
| bulk_operations | id、tenant_id、idempotency_key、request_fingerprint（课程/请求载荷指纹）、result（每学员结果与操作状态）、created_at；唯一约束 `(tenant_id, idempotency_key)`，用于重试安全和并发去重 |

## 3. 后端 API 需求

通用约定：JSON API，路径前缀 `/api`；未认证 401；不存在或跨租户资源统一返回 404（不泄露存在性）；参数错误 400；幂等键冲突 409。

### 3.1 元信息与课程

- `GET /api/me`：返回当前 actor 的 email、租户 id/name/timezone
- `GET /api/courses`：返回当前租户的课程列表（供前端批量颁发选择课程），含可选学员统计

### 3.2 证书列表

`GET /api/certificates`

- 查询参数：
  - `search`：按学员姓名或证书编号搜索（不区分大小写，子串匹配）
  - `page`（默认 1）、`page_size`（默认 20，设上限，如 100）
  - `sort`：`issue_date`（租户本地日历日期）、`learner_name`、`course_title`、`serial_number` 之一；`order`：`asc` / `desc`；默认 `issue_date desc`
  - 排序键相同时固定以证书 `id` 升序作为最终 tiebreaker，保证顺序确定、可复现
- 响应：`items`（含 id、学员姓名、课程标题、证书编号、租户本地显示时间、租户本地日历日期、状态）、`page`、`page_size`、`total`
- 只返回 actor 所属租户的数据

### 3.3 批量颁发

`POST /api/certificates/bulk-issue`

- 请求头必须携带 `Idempotency-Key`（缺失返回 400）
- 请求体：`{ "course_id": <id> }`
- 课程必须属于当前 actor 的租户，否则返回 404，不创建任何证书或审计事件
- 资格判定：
  - eligible：该课程 enrollment 为 `completed` 且该学员在该租户该课程下尚无证书
  - `incomplete` 学员 → `skipped`，原因 `incomplete_enrollment`
  - 已有证书的学员 → `skipped`，原因 `already_certified`
  - 单个学员处理失败 → `failed` 并给出原因，不中断其他学员处理
- 返回每个学员的结果：`{ learner_id, learner_name, status: issued|skipped|failed, reason?, certificate_id? }`，以及操作状态与汇总
- 同一租户内同一幂等键、相同请求载荷（相同课程）：
  - 顺序或并发重复请求只对应**一个逻辑操作**
  - 每个 eligible 学员至多一张证书，每次实际颁发恰好一条 `issued` 审计事件
  - 所有调用方收到同一逻辑操作的结果；不产生额外证书或审计事件
- 同一幂等键但课程或请求载荷不同 → 409，不执行第二次操作，不覆盖第一次结果
- 并发控制需保证即使幂等键不同，同一学员同一课程也不会产生重复证书

### 3.4 证书详情

`GET /api/certificates/<id>`

- 展示：证书编号、课程标题、学员姓名、租户本地颁发日期时间（格式 `YYYY-MM-DD HH:MM`）、状态（`active` / `revoked`）
- 跨租户访问返回 404

### 3.5 撤销证书

`POST /api/certificates/<id>/revoke`

- 首次对 `active` 证书撤销：状态变为 `revoked`，并恰好写入一条 `revoked` 审计事件
- 重复请求（包括并发重复请求）：不改变状态、不新增审计事件；幂等返回 200 与当前（已撤销）状态
- 跨租户请求返回 404，不写审计事件
- 并发撤销同一证书时也必须保证只有一条撤销审计

### 3.6 CSV 导出

`GET /api/certificates/export?search=&sort=&order=`

- 保留当前搜索与排序（与列表排序规则完全一致），忽略分页，导出当前租户全部匹配行
- CSV 含表头，列顺序：`learner_name, course_title, serial_number, issue_date`
  - `issue_date` 为租户本地日历日期，格式 `YYYY-MM-DD`
  - 按 RFC 4180 正确转义，UTF-8
- 排序键等值行的相对顺序与列表一致，且重复导出保持相同相对顺序
- 必须支持 10 万行数据下每次导出在 60 秒内完成，且导出进行中证书列表请求能正常成功（不能长时间阻塞）
- 只导出 actor 所属租户的数据

### 3.7 审计规则

- 每次实际颁发写一条 `issued` 事件；每次实际撤销写一条 `revoked` 事件
- 审计事件记录租户、证书、动作、操作 actor、UTC 时间
- skipped、failed、幂等重放、重复撤销均不新增审计事件
- 跨租户请求被拒绝时不产生任何证书或审计事件

## 4. 前端需求

- 单页静态应用（Vue 3 全局构建版本），无构建步骤，由 Flask 静态托管
- **Actor 选择器**：可选择种子管理员（alice / bob），显示当前租户；所有请求携带对应 actor token；切换 actor 后刷新列表等数据
- **证书列表**：按学员姓名或证书编号搜索、分页、排序；显示证书编号、学员、课程、租户本地颁发时间与状态；具备 loading、empty、error 状态
- **批量颁发**：选择当前租户课程并提交；请求进行中禁用提交按钮、禁止重复提交；展示操作状态（进行中/成功/失败）及每个学员的 issued/skipped/failed 结果与原因；完成后刷新数据
- **证书详情**：展示编号、课程、学员、租户本地颁发日期时间、状态；撤销前弹出确认；撤销成功后更新状态；处理 loading/error
- **CSV 导出**：按当前搜索与排序触发下载；显示导出进行中/成功/失败；导出期间列表仍可正常使用
- API 错误（401/404/409/400 等）需在界面上给出明确提示
- 不做登录 UI；界面简洁即可，重点保证流程与状态正确

## 5. Demo 数据与 100,000 行生成

### 5.1 默认 Seed 数据（默认快速启动数据集）

- 租户：`East`（`Australia/Sydney`）、`West`（`Australia/Perth`）
- 管理员：`alice@east.test`（仅绑 East）、`bob@west.test`（仅绑 West），各自拥有独立 token
- 两个租户都包含课程 `Safety 101` 和学员 `Alex Lee`
- 每个租户的 `Safety 101` 包含 completed、incomplete、already certified 三类 enrollment，建议构成：

| 租户 | 学员 | 状态 | 说明 |
|---|---|---|---|
| East | Alex Lee | completed | 无证书，eligible |
| East | Priya Nair | completed | 无证书，eligible |
| East | Omar Haddad | incomplete | 批量颁发时 skipped |
| East | Mei Chen | completed，已有 active 证书 | 已获证，skipped；证书 `issued_at_utc = 2026-01-10T13:30:00Z` |
| West | Alex Lee | completed | 无证书，eligible |
| West | Jordan Kim | completed | 无证书，eligible |
| West | Sam Patel | incomplete | 批量颁发时 skipped |
| West | Noah Williams | completed，已有 active 证书 | 已获证，skipped；证书 `issued_at_utc = 2026-01-10T13:30:00Z` |

- 两个已获证证书使用相同的 UTC 时间 `2026-01-10T13:30:00Z`，用于演示 A5：
  - East 显示 `2026-01-11 00:30`（本地日历日期 `2026-01-11`）
  - West 显示 `2026-01-10 21:30`（本地日历日期 `2026-01-10`）

### 5.2 100,000 行生成脚本/命令

- 独立命令/脚本（后续在文档中给出调用方式），**默认快速启动不会执行**，因此默认 quick-start 数据集仍是 5.1 的 Demo 数据
- 为单个租户（默认 East）生成 100,000 条证书记录，写入应用使用的 SQLite 数据库，能通过列表、搜索、排序和导出正常访问
- 生成数据需包含排序字段等值行：重复的颁发日期、重复的学员姓名、重复的课程标题（证书编号保持唯一）
- 可重复执行：再次运行不产生重复证书（按确定性数据重建或等价处理，最终保持 100,000 行）

## 6. 完成判定标准（Definition of Done）

### 6.1 功能与界面

- 列表、批量颁发、详情与撤销、CSV 导出四个工作流均可用
- 列表 loading/empty/error 状态可见；批量颁发进行中无法重复提交且展示每学员结果；撤销有确认；导出保留当前搜索与排序
- 默认 seed 数据与 100,000 行生成脚本满足第 5 节

### 6.2 验收场景（A1–A7）

| ID | 判定条件 |
|---|---|
| A1 租户隔离 | 用 Bob 的 token：列表/导出仅含 West 数据；访问 East 证书详情、撤销东租户证书返回 404；对 East 课程发起批量颁发被拒绝（404）且不创建任何证书或审计；搜索 `Alex Lee` 只返回 West 的 Alex Lee |
| A2 重试安全 | 用 Alice 相同幂等键对同一课程顺序及并发发起批量颁发：只产生一个逻辑操作；每个 eligible 学员至多一张证书；每次实际颁发恰好一条审计；所有调用方得到同一结果；无额外证书或审计 |
| A3 幂等键误用 | 同一幂等键换不同课程/载荷：返回 409；不执行第二次操作；第一次结果不被覆盖 |
| A4 学员结果 | 对 East `Safety 101` 批量颁发：completed 且无证书的学员 `issued`；incomplete 学员 `skipped` 并带原因；已获证学员 `skipped` 并带原因 |
| A5 DST 与本地日期 | UTC `2026-01-10T13:30:00Z` 的证书：East 显示 `2026-01-11 00:30`，West 显示 `2026-01-10 21:30`；列表按本地日历日期排序、CSV 使用本地日历日期（East `2026-01-11`、West `2026-01-10`） |
| A6 导出增长 | 生成 10 万 East 证书（含排序字段等值行）后应用搜索与排序并连续导出两次：每次导出 ≤60 秒；CSV 恰好包含匹配的 East 行且顺序正确；等值排序键行在两次导出中相对顺序一致；第一次导出进行期间列表请求成功 |
| A7 撤销审计 | Alice 撤销有效证书：状态变为 `revoked` 且恰好一条撤销审计；重复（含并发）请求不产生重复审计 |

## 7. 待确认事项

1. actor 识别使用请求头 `X-Actor-Token`，两个种子管理员的 token 值固定并在后续 README 中说明
2. "已获证"定义：同一租户、同一课程、同一学员只要存在证书（`active` 或 `revoked`）即视为已获证，批量颁发时跳过；不做自动重发
3. 重复/并发撤销已撤销证书返回 200 + 当前 `revoked` 状态，不新增审计
4. 列表/导出支持的排序字段为 `issue_date`、`learner_name`、`course_title`、`serial_number`；并列时固定按证书 `id` 升序；`issue_date` 按租户本地日历日期
5. CSV 列名与格式：`learner_name,course_title,serial_number,issue_date`，日期 `YYYY-MM-DD`；详情/列表显示时间格式 `YYYY-MM-DD HH:MM`
6. 5.1 种子数据的具体学员姓名与预置证书时间戳；100,000 行脚本写入同一个应用 SQLite 数据库，默认启动不运行，可重复执行保持 10 万行
7. 前端 actor 选择器仅列出两个种子管理员（alice / bob），通过切换 token 验证租户隔离，无登录
8. CSV 导出范围：忽略分页，导出当前搜索/排序下全部匹配行

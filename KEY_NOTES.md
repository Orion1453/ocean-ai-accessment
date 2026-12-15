# 关键事项记录

> 本项目实现与调试过程中的关键约定，按顺序追加。

1. **后端调试调用虚拟环境 Python**：在 `back-end` 目录下直接使用 `.\.venv\Scripts\python.exe`（即 `back-end\.venv\Scripts\python.exe`，Python 3.12.8），不要依赖全局 Python。
2. **前端技术选型（最轻量模式）**：Vue 3，不使用 Vite / 构建工具，采用单页静态页面（Vue 3 全局构建版本），由后端静态托管。
3. **后端技术选型**：Flask + SQLite（磁盘文件数据库，不使用内存库）。
4. **Git 阶段提交流程**：远程仓库为 `git@github.com:Orion1453/ocean-ai-accessment.git`（分支 `main`）。**每当一个阶段完成（例如用户确认通过一份文档），就执行一次 commit + push**；面试要求的完整 git 历史需全程保持。
5. **Git 推送环境**：Git 自带的 ssh 在本机沙箱下会报 `couldn't create signal pipe, Win32 error 5`，推送前设置 `$env:GIT_SSH = "C:\Windows\System32\OpenSSH\ssh.exe"` 即可正常使用 Windows OpenSSH。
6. **课程为全局数据**：`courses` 不绑定租户，只保留 `id` 与 `title`（`title` 全局唯一）；所有租户通过 `GET /api/courses` 看到同一份课程目录，而 enrollment、证书、学员、审计和幂等键仍按 `tenant_id` 隔离。
7. **启动与验证命令**：根目录 `.\start.cmd` 单命令启动（首次自动创建 venv 并安装 `back-end/requirements.txt`），`.\verify.cmd` 单命令运行完整验收测试（25 个测试，含 A6 的 10 万行数据集）。`start.cmd` 会透传参数，例如 `.\start.cmd --db back-end\loadtest.db`；等价的后端直接启动命令为 `.\back-end\.venv\Scripts\python.exe back-end\app.py [--db <path>]`。数据库选择优先级：`--db` > `OCEAN_AI_DB_PATH` > 默认 `back-end/app.db`。注意本机 PowerShell 执行策略禁止直接运行 `.ps1`，因此使用 `.cmd` 包装。
8. **测试数据库**：测试在 `back-end/tests/` 下使用唯一的 `.test-*.db` 临时文件并在结束后清理，不触碰默认的 `back-end/app.db`；不要用 `tempfile.TemporaryDirectory` 建目录（当前沙箱下会触发 WinError 5 / `sqlite3.OperationalError: unable to open database file`）。
9. **AI 交互证据**：`ai/sessions/` 保存 DeepSeek Harness 原生会话 JSONL（会话 ID `session-0f1339d4-e265-46e8-bc5c-72fccb214d7b`），`ai/session-index.csv` 为索引，`ai/decision-log.md` 记录接受、纠正和权衡决策，`ai/completeness-declaration.md` 声明工具与证据限制。原生日志为 zstd 压缩，解压仅用于导出，工具文件用后清理且不提交；每次新增 AI 交互后，在最终提交前重新导出会话并更新 `ended_at` 与最终 commit SHA。
10. **Section 6 边界**：`written-answers.md` 必须由候选人本人在不使用 AI 的情况下完成（不代写、不提纲、不翻译、不改写、不校对）。当前不创建该文件，交由候选人自行处理并在提交前确认。
11. **生成 10 万行数据**：根目录单命令 `.\generate-100k.cmd`（默认 `East`、100000 行、独立数据库 `back-end/loadtest.db`，可透传 `--tenant`、`--count`、`--db`），调用 `back-end/generate_100k.py`；默认不再写入 `back-end/app.db`。生成后可用 `.\start.cmd --db back-end\loadtest.db` 访问生成数据。完整操作步骤和 A6 验证方式记录在 README 的 “Generate 100,000 certificates (A6)” 章节；重跑只替换该租户在目标库中的生成数据，保留演示数据。
12. **verify 临时目录故障排查记录**：当系统 `TEMP`/`TMP` 指向不存在或不可写目录时，`LargeDataTests.setUpClass` 会在 `generate_100k.py` 的审计 `INSERT ... SELECT` 处抛 `sqlite3.OperationalError: unable to open database file`（该大语句需要 SQLite 临时存储）。已在 `app.connect_db` 中统一设置 `PRAGMA temp_store = MEMORY`，并在 `LargeDataTests.setUpClass` 失败时关闭服务器、清理 `.test-large-*.db`。已用无效 `TEMP`/`TMP` 复现原错误并确认修复后 `.\verify.cmd` 全部 25 项测试通过，且 `.\generate-100k.cmd` 在相同环境下成功生成 100000 条证书/选课/审计记录。
13. **默认数据库纳入仓库**：`.gitignore` 继续忽略临时/生成数据库，但通过 `!back-end/app.db` 例外保留默认数据库 `back-end/app.db`，以便远端克隆后可直接运行/测试；`back-end/loadtest.db`、`*.db-wal`、`*.db-shm`、`*.db-journal` 仍被忽略。生成脚本默认写入 `back-end/loadtest.db`，不修改 `back-end/app.db`。`back-end/app.db` 已按干净 Demo seed 重建（2 tenants / 2 admins / 2 courses / 10 learners / 10 enrollments / 2 certificates / 2 audit_events，无 `LOAD-E` 生成数据），不要将大生成数据或手工压测数据写回该文件。

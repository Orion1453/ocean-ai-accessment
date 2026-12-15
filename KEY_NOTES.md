# 关键事项记录

> 本项目实现与调试过程中的关键约定，按顺序追加。

1. **后端调试调用虚拟环境 Python**：在 `back-end` 目录下直接使用 `.\.venv\Scripts\python.exe`（即 `back-end\.venv\Scripts\python.exe`，Python 3.12.8），不要依赖全局 Python。
2. **前端技术选型（最轻量模式）**：Vue 3，不使用 Vite / 构建工具，采用单页静态页面（Vue 3 全局构建版本），由后端静态托管。
3. **后端技术选型**：Flask + SQLite（磁盘文件数据库，不使用内存库）。
4. **Git 阶段提交流程**：远程仓库为 `git@github.com:Orion1453/ocean-ai-accessment.git`（分支 `main`）。**每当一个阶段完成（例如用户确认通过一份文档），就执行一次 commit + push**；面试要求的完整 git 历史需全程保持。
5. **Git 推送环境**：Git 自带的 ssh 在本机沙箱下会报 `couldn't create signal pipe, Win32 error 5`，推送前设置 `$env:GIT_SSH = "C:\Windows\System32\OpenSSH\ssh.exe"` 即可正常使用 Windows OpenSSH。
6. **课程为全局数据**：`courses` 不绑定租户，只保留 `id` 与 `title`（`title` 全局唯一）；所有租户通过 `GET /api/courses` 看到同一份课程目录，而 enrollment、证书、学员、审计和幂等键仍按 `tenant_id` 隔离。

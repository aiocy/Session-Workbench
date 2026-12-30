# 会话工作台

Windows 本地工具，支持 Codex 和 Antigravity。解压后双击 **Start.cmd**，浏览器会打开工作台。需要 Python 3.10 或更新版本。读取 Codex 压缩历史时，另外需要 Python 3.14 或 Node.js 22.15 及以上。关闭启动器的窗口即可退出。

- 左栏按来源、标题、会话 ID 或工作区筛选。中栏可搜索当前会话的正文，查看原始事件，以及单独筛选 API 错误、失败工具调用和运行警告。
- 右栏显示 Codex 的逻辑分支与物理文件版本。工具会沿 `history_base` 指定的版本和边界读取 JSONL 或 Zstandard 前缀文件，避免把 Fork 后源会话新增的对话混进分支。如果历史文件已经缺失，界面会标出来。
- Antigravity 优先读取导出日志，并补充数据库中的失败步骤。没有 JSONL 的分支直接从会话数据库读取。未被程序写入任何本地存储的 API 失败无法恢复。
- 「编辑草稿」「从草稿删去」「草稿保留到此」支持逐条修改、删除、恢复和导出。草稿保存在 `%LOCALAPPDATA%\SessionWorkbench\drafts.sqlite`，可以在「显示已删除」里恢复单条。导出保存的是当前筛选下的可见内容，格式是通用 JSONL，供阅读或进一步处理。
- Codex 的原生按钮通过本机 App Server 为当前分页会话按完整轮次执行 Fork 或截断。原生操作由本机 codex.exe 执行，请先结束该会话正在进行的回复。历史版本、旧版非分页会话和草稿中的单条修改不通过这些按钮写入 Codex。
- Antigravity 的原生截断需要先完全退出 Antigravity。工具备份目标会话数据库、共享索引及将被修改的日志，然后截断该会话。备份在 `%LOCALAPPDATA%\SessionWorkbench\backups`。如果要恢复原生截断，请先退出 Antigravity，并只恢复目标会话的数据与索引记录，避免覆盖备份之后其他会话的更新。
- 工具只在 `127.0.0.1` 监听，不上传会话。可用 `CODEX_HOME`、`AGY_HOME` 指定其他本机存储位置，也可以用 `SESSION_WORKBENCH_DATA` 指定草稿及备份目录。

Antigravity 的用户提示词与工具错误分类移植自 [CC Switch 的 Antigravity 解析器](https://github.com/farion1231/cc-switch/blob/72f771a66f8aedafb08afe6332881ed6c99e96f9/src-tauri/src/session_manager/providers/agy.rs)。Codex 适配参考了 [CC Switch 的 Codex 解析器](https://github.com/farion1231/cc-switch/blob/72f771a66f8aedafb08afe6332881ed6c99e96f9/src-tauri/src/session_manager/providers/codex.rs)。随包保留 MIT 许可。

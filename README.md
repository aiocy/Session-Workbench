# Session Workbench

Windows 上的本地会话阅读器，支持 Codex 和 Antigravity。应用使用 **Tauri 2 + WebView2**。会话解析与数据库同步引擎随安装包一起分发，运行时无需单独装 Python、Node.js 或 Rust。

## 下载

稳定版本在 [GitHub Releases](https://github.com/aiocy/Session-Workbench/releases) 发布。桌面版左上方的「检查更新」会对比当前版本与最新 Release，并可在应用内下载新版、查看进度和打开安装包所在文件夹。下载完成后会校验 GitHub 提供的 SHA-256。

打开 [Windows Tauri 构建](https://github.com/aiocy/Session-Workbench/actions/workflows/windows.yml)，选择最近一次成功的运行，下载 **Session-Workbench-Windows-x64**，解压并运行 `*-setup.exe`。安装包包含 WebView2 离线安装支持。

`main` 每次推送会触发 GitHub Actions，Windows x64 runner 先构建会话阅读器，再把 Python 引擎及 Zstandard 解码器打包为 Tauri sidecar，最后产出 NSIS 安装包。也可在 Actions 手动运行。

## 会话与写回

- 列表和阅读器复用 CC Switch 的会话组件，保留对话布局、工具执行折叠、轮次目录和会话内查找。
- 会话使用当前分支自己的显示名；Codex 优先取该会话的手动名称，再读取会话索引的名称和自动标题。
- Antigravity 子代理默认不占用主列表，可从父会话打开，也可勾选显示。没有原标题的主会话优先用本机预览；仅存旧版 `.pb` 的记录会标明。
- 左侧项目树按应用浏览。会话标明「所属项目」「目录匹配」或「项目外」；仅凭 Codex 工作目录匹配到的项目不会当作明确绑定。
- Codex 同时显示逻辑 Fork 和实际历史文件版本，可沿 `history_base` 读取 JSONL 与 Zstandard 压缩基底。缺失的历史文件会标明。
- 阅读页的「报错」合并可读的错误事件、失败的工具结果和诊断日志，支持正文搜索、多选和查看原始事件。本机从未记录的请求失败无法恢复。
- 在目录点「多选轮次」可一次勾选多个轮次。目录和报错页的批量删除作用于工作台，用「已删除」可批量恢复。对原应用的历史变更使用原生截断或文本写回。
- 原生截断按 Antigravity 的回复步骤或 Codex 的完整轮次执行。Codex Fork 和截断由官方 App Server 完成。
- 文本「写回原会话」只在目标应用正常退出后执行。Antigravity 同步步骤数据库、已有 JSONL、日志分块和搜索索引。Codex 为当前分页会话生成新的物理日志版本，切换会话索引，并同步投影中的正文和字节偏移，旧版本继续供既有分支引用。
- 暂不原生移除任意历史中间条目。逐条隐藏和还原作用于工作台，原生删除历史通过截断完成。多媒体、不可唯一定位或仅存在于基底中的消息不会被强制写入。
- 备份和本机标注保存在 `%LOCALAPPDATA%\SessionWorkbench`。写回不回滚项目文件或 Git 提交。

## 上游与许可

- [CC Switch](https://github.com/farion1231/cc-switch/tree/72f771a66f8aedafb08afe6332881ed6c99e96f9)，快照 `72f771a66f8aedafb08afe6332881ed6c99e96f9`。会话列表、阅读器、样式和相关组件来自该项目，Antigravity 解析有移植。上游采用 [MIT 许可](CC-Switch-LICENSE.txt)。
- [Tauri 2](https://v2.tauri.app/) 负责桌面窗口、运行时管理及 Windows 安装包。
- [Codex App Server](https://github.com/openai/codex/tree/main/codex-rs/app-server) 的 JSON-RPC 协议用于原生 `thread/fork` 与 `thread/revert`。接口以本机 `codex app-server generate-json-schema --experimental` 的输出为准。

## 本地协议

Tauri 启动随包引擎，引擎绑定随机端口 `127.0.0.1`，通过标准输出向 Tauri 交付启动地址。网页从地址片段取随机会话令牌，API 调用必须附带 `X-Workbench-Token`。引擎校验本地 Host，请求和会话内容只在本机处理。

| 请求 | 用途 |
| --- | --- |
| `GET /api/catalog` | 会话索引 |
| `GET /api/update` | 对比本机版本与 GitHub 最新 Release |
| `GET /api/reader?key=&version=&offset=` | 分页正文、历史链和物理版本 |
| `GET /api/entry?key=&version=&entry=` | 单条原始记录 |
| `POST /api/action?key=&version=` | 接收 `action`、`target`，正文写回另传 `text` |

Antigravity 适配按本机 `conversation_summaries.db`、`conversations/*.db` 和 `brain/*/.system_generated/logs` 的格式实现。两个应用的磁盘布局可能随版本改变，格式和状态检查失败时会停止写入。

## 开发

Win x64 本地打包需要 Node.js 22、pnpm 10、Python 3.11、Rust stable、MSVC Build Tools 和 Windows SDK。构建命令见 [Windows workflow](.github/workflows/windows.yml)。

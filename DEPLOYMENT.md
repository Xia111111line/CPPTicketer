# CPPticketer 本地部署说明（Windows）

本目录已部署 CPPticketer WebUI。它运行在本机 Python 虚拟环境中，默认只监听 `127.0.0.1`，不会对局域网或公网开放。

## 启动与停止

```powershell
# 启动，默认 http://127.0.0.1:5000
# 启动成功后会自动在默认浏览器打开 WebUI
.\start-cppticketer.cmd

# 只启动服务，不自动打开浏览器
.\start-cppticketer.cmd -NoBrowser

# 使用其他端口
.\start-cppticketer.cmd -Port 8080

# 停止服务（会先停止由 WebUI 管理的抢票进程，并终止服务进程树）
.\stop-cppticketer.cmd

# 前台启动，便于直接观察日志
.\.venv\Scripts\python.exe webui_server.py --host 127.0.0.1 --port 5000
```

`.cmd` 包装器只会在本次子进程中临时使用 `-ExecutionPolicy Bypass`，不会修改系统执行策略。如果 PowerShell 已允许本地脚本，也可以直接运行同名 `.ps1` 文件。

双击 `start-cppticketer.cmd` 时：启动成功后黑窗口会关闭，同时默认浏览器打开 WebUI；如果启动失败，窗口会停住并显示错误，不再“一闪而过”。服务已在运行时再次双击，会直接打开 WebUI，不会重复启动第二个实例。

后台启动后：

- 服务输出：`webui\logs\server.out.log`
- 服务错误：`webui\logs\server.err.log`
- 运行状态：`webui\.cppticketer.state.json`
- 抢票进程日志：`webui\logs\presale_<进程ID>.log` 或 `webui\logs\resale_<进程ID>.log`

## 从零安装

```powershell
python -m venv .venv
# 若本机 pip 不可用，也可以用 `python -m uv pip install --python .venv\Scripts\python.exe -r requirements.txt`
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\start-cppticketer.cmd
```

本机部署实际使用 Python 3.13.7 与 `requirements.txt` 中的固定版本；若另一台机器创建虚拟环境时 `ensurepip` 受临时目录权限影响，可将 `TEMP` 和 `TMP` 指向项目内可写目录后再创建环境。

## 首次使用顺序

1. 打开 `http://127.0.0.1:5000`。
2. 在“环境管理”创建环境（可填写中文显示名称）；环境文件保存设备指纹、Cookie、代理等会话信息。已有环境可用“改名称”设置中文显示名，内部 `environment_*.json` 文件名不变。
3. 为环境登录 ALLCPP 账号（手机号 + 短信验证码）。实名信息与购买人仍应先在官方 App 中配置。
4. 在“票务查询”搜索活动并确认票种 ID、余票、限购与开售时间。
5. 如有在售项目，在“下单测试”用真实配置跑一遍；未真正付款的测试订单是否需要取消，以 ALLCPP 的规则为准。
6. 在“抢票任务”中新建任务并保存为可复用 JSON（可选填写抢票时间），批量导入后统一设置时间并启动；到点后才会进入抢票循环。回流任务按刷新间隔持续监控库存。下单成功后仍需本人打开支付链接或官方 App 完成支付。

## 目录与配置

| 路径 | 作用 |
| --- | --- |
| `webui_server.py`、`webui/` | Flask 服务、接口、后台工作进程与单页前端 |
| `utils/` | ALLCPP 请求封装、签名、查询、下单、支付链接转换、代理池、通知 |
| `tui.py`、`tui_utils/` | 终端界面入口；`main.py` 是上游遗留的 Flet 示例，不是可用入口 |
| `environment_*.json` | 各账号环境（含 Cookie、设备 Header、代理），已被 `.gitignore` 忽略 |
| `config/global_config.json` | 全局代理与云湖通知配置，运行后生成，已被 `.gitignore` 忽略 |
| `envinfo.json` | 随机设备指纹候选项 |
| `webui/logs/` | 服务与抢票进程日志，已被 `.gitignore` 忽略 |

## 本地部署时所做的兼容与保护

- WebUI 默认绑定 `127.0.0.1`；如无特殊需要，不要用 `--host 0.0.0.0` 暴露到局域网。
- 关闭了全局 CORS，页面仅限同源调用本地接口。
- 所有接收环境文件名的 WebUI 接口与工作进程只接受项目根目录内、名为 `environment_<名称>.json` 的文件，阻止目录穿越读写或删除任意文件。
- 修正了 TUI 入口文档（`tui.py`）、`/api/ticket/purchasers` 的错误导入、进程日志接口的日志器缺失，以及环境文件相对路径依赖启动目录的问题。
- 在依赖中补充 `brotli==1.2.1`，用于解码 ALLCPP 返回的 `br` 压缩 JSON 响应。
- 预售配置新增“抢票时间（按本机时间）”；未到时间只等待、不发送下单请求。留空时会用活动 ID 查询票种列表读取开售时间；缺少活动 ID 或读取失败时任务会直接停止，不再立即开抢。代理池会在开抢前约 5 秒才启动，列表里的等待倒计时也会显示最新剩余时间。
- 该服务没有用户认证，且会在磁盘保存账号 Cookie、代理与通知凭据。请仅在可信的本机账户下运行，不要把端口映射到公网。

## 通用代理列表（仅对 CPPticketer 生效）

“进程管理 → 代理配置（全局）”不再内置服务商类型。把代理 URL 或提取 API 链接粘贴到“代理 URL / API 提取链接”输入框，点击“识别并导入”即可：

- **直接代理 URL**：每行一条（也支持逗号/分号分隔），例如 `http://user:pass@1.2.3.4:8080`、`socks5://1.2.3.4:1080`、`socks5h://1.2.3.4:1080`；`host:port`、`host:port:user:pass`、`user:pass@host:port` 等简写也会自动识别并规范化。没有协议时默认按 `http` 处理。
- **代理 API**：粘贴完整提取链接（原有代理商的链接可直接粘贴，保留原链接里的参数）。返回的 JSON/文本会自动识别，支持代理 URL 列表、`data.proxy_list`、`list`、`sever`/`server`、`ip`、`port`、`user`/`username`/`http_user`、`pass`/`password`/`http_pass`、`protocol`/`scheme` 等常见字段。返回内容缺少协议时，可用“API 返回代理协议”指定 `http`/`https`/`socks5`/`socks5h`。
- 导入成功后代理列表会直接显示在“当前代理列表”文本框里，可手工编辑、保存、清空；每行一个代理，保存时会校验。列表为空即直连。
- “测试代理”会逐个测试当前列表（并发）并显示被脱敏的代理地址、延迟和连通性。
- API 返回失败时会报错，不会静默回退到直连；直接导入/保存时如果包含无效行会提示。

全局代理列表适用于：票务搜索、活动票种、购票人查询、登录/短信、下单测试、预售与回流抢票进程。程序不会修改 Windows 系统代理、环境变量或浏览器代理；查询请求与任务 worker 按列表轮换使用出口，遇到 ACL/请求频繁时也会切到列表里的下一个代理。CPPticketer 默认对任务开启“使用全局代理配置”，可在单个任务里关闭。

注意：如果代理节点本身也被 ALLCPP 的站点的风控拦截，仍可能返回 403；此时可以换一个省份/地区、换代理服务商，或等站点解除拦截。

## ALLCPP 客户端指纹兼容

ALLCPP 的 ESA 防护会对“模拟浏览器/App 头但 TLS 指纹不匹配”的 Python 请求返回 `Denied by http_bot_simple`。因此 CPPticketer 的 ALLCPP 会话现已改用 `curl_cffi` 的 Chrome 指纹模式：

- 保留环境文件中的 Cookie、可选的每环境代理和全局代理
- 由 `curl_cffi` 自动生成与 Chrome TLS/HTTP2 指纹一致的传输层请求头，同时补上环境的 App 设备头（`appHeader`、`equipmentType` 等），以兼容登录/发码接口
- 活动搜索、票种、购票人、登录和抢票 Session 都会走这一模式
- 当前 `curl-cffi==0.17.1` 搭配 `certifi==2026.11.20`、`cffi==2.1.1`

该模式下 `exit_ip` 源地址绑定不支持，会被忽略。环境文件中的 App 设备头仍会用于登录/发码，Chrome 的 `Accept`、`Accept-Encoding`、`Connection` 等传输头由 `curl_cffi` 管理。全局代理仍按上一节的规则叠加到这个 Chrome 指纹会话上。

## 账号中心与可复用抢票任务

WebUI 顶部现在有“当前账号”切换栏，切换后票务查询和下单测试会自动带入对应环境；登录或刷新 Cookie 后会重新识别账号状态。环境支持用 `display_name` 字段保存中文显示名称，只影响界面展示，不改变 `environment_*.json` 文件名或任务引用。登录状态以环境中是否保存 `token` Cookie 为主要判断依据，实际可用性仍受登录过期和上游接口影响。

原“抢票模式”栏目已移除，预售/回流的全部参数改为在“抢票任务 → 新建任务”中配置；“进程管理”继续用于查看后台进程和代理/通知设置。

“抢票任务”页面提供以下工作流：

1. **新建任务 → 保存任务 JSON**：按当前账号生成一份可长期复用的 `tasks/<任务ID>.json`。任务 JSON 只保存 `env_file`，不会复制 Cookie、手机号或验证码；关闭浏览器/WebUI 后再次打开仍可继续使用。
2. **上传多个 JSON 或扫描目录导入**：先显示预览（账号登录状态、字段错误、重复项），确认后再导入；同一 `task_id` 或相同行为配置的内容会去重跳过。扫描 `tasks` 目录可重新载入被清理掉面板记录的任务。
3. **统一抢票时间**：勾选多个任务后，在“统一抢票时间”填未来时间并点击“启动所选”，只覆盖本次启动；勾选“同时把统一时间写回所选任务 JSON”才会改写文件。留空则使用每个任务自身保存的时间。
4. **到点调度**：未来任务先排队，预售会在开抢前约 10 秒启动 worker（worker 再等至目标时间，到点前不会下单）；回流任务在计划时间才启动。未到点前日志不会出现下单记录。
5. **停止与清理**：支持停止所选、全部停止；清理已结束只移除 `config/task_board.sqlite3` 中的面板记录，不删除 `tasks/` 下的 JSON 文件。

任务状态、进程 ID、计划时间写入 `config/task_board.sqlite3`（SQLite WAL）。WebUI 重启后，仍在未来的排队任务会恢复；中断/运行中的任务会标记为“已中断”且不会自动重复下单；正常退出会停止由任务面板管理的运行中子进程。修改/删除运行中的任务前需先停止。

任务 JSON 的主要字段：`schema_version`、`task_id`、`name`、`env_file`、`mode`（presale/resale）、`event_id`、`ticket_id`、`ticket_name`、`purchaser_ids`、`count`、`start_time_ms`、`time_offset`、`delay`、`burst_delay`、`refresh_delay`、`order_delay`、`max_order_attempts`、`presale_mode`、`resale_mode`、`aggressive_mode`、`aggressive_delay`、`aggressive_count`、`debug_mode`、`use_global_proxy`。其中 `start_time_ms` 为本地时间对应的毫秒时间戳，可为空；`use_global_proxy=false` 时该任务的 worker 不使用全局代理池。

离线测试：

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

测试只使用临时目录和假进程，不会向真实 ALLCPP 提交订单或发送短信。

## 上游限制

- 抢票进程状态只保存在 WebUI 服务内存里；重启 WebUI 后旧进程不会重新纳入管理，可能仍留在系统中。尽量通过“进程管理”或 `stop-cppticketer.cmd` 停止任务。
- 工作进程按上游设计不是守护进程，直接结束 WebUI 服务时它们可能继续运行；请优先使用 `stop-cppticketer.cmd` 或页面上的停止按钮。
- 登录、开售时间、风控策略、下单签名与支付链接转换都依赖 ALLCPP/支付宝的线上接口，上游接口变化后可能需要更新代码；本部署未使用真实账号完成登录、下单或支付验证。
- 项目仅用于个人研究和简化重复操作；请遵守 ALLCPP 规则与当地法律。

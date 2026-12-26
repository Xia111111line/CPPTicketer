# 开发与发布检查

## 模块边界

| 目录 | 职责 |
| --- | --- |
| `core/` | 订单参数、分单规则和结果类型 |
| `services/` | 提交前校验、确认及防重、查询与隐私视图 |
| `scheduler/` | 任务 JSON 定义与导入校验、目录锁、SQLite 迁移 |
| `infrastructure/` | 配置原子写、日志轮转及增量读取、启动自检 |
| `webui/` | Flask 工厂和接口、调度协调、任务存取、子进程及原生 JS |
| `cli/`、`tui_utils/` | 终端交互，复用订单和 Worker 服务 |
| `utils/` | 平台适配、环境设置和通知 |
| `scripts/`、`legacy/` | 运维命令和旧版入口 |

版本来自 `webui/version.py`。本地静态资源包括 Anime.js 5.1.0 和[随附 MIT 许可](../webui/static/vendor/anime.LICENSE.md)。常规运行无需 Node.js 或外部 CDN。

## 关键约束

- `create_app(data_root=...)` 可指向临时目录。导入模块不会启动调度。服务先绑定端口，再由调度器取得目录锁。测试使用虚构账号和传输层替身，不要指向生产数据目录。
- 首次加载首页取得签名会话，变更请求使用页面中的 CSRF 值。回环来源检查适用于所有请求。健康检查无需会话，停止服务另需启动器密钥。旧的进程直接启动接口返回 410。
- `POST /api/order/test` 在本地校验并签发一次性确认。真实提交要求 `POST /api/order/submit` 携带相同参数、`confirmation_token` 和布尔值 `confirmed=true`。模拟不初始化平台会话。不得使用真实平台测试订单。
- 订单结果为未知时停止。手动提交不自动重试。任务遇明确暂时拒绝时才退避，间隔至少 2 秒，最多共 3 次。分单之间至少等待 1 秒。相同购买人的保护记录跨本机进程共享，不能替代平台的订单核对。
- 数据库用任务状态和版本作条件更新。页面编辑和批量启动分别携带 `expected_revision` 和 `expected_revisions`。读取任务不会启动调度。订阅 `GET /api/task/events` 获取快照，失败时退回低频轮询。
- 进程管理器按结构化消息和实际退出状态判断结果。不要以日志文本推断成功。任务列表以订单为单位，手动订单响应中的票数以张为单位。登录状态、脱敏日志、消息通知均不应包含完整凭据。
- 执行 `--check` 会检查并创建必要目录，但不会启动任务或迁移数据库。正式启动时才可能恢复未来排程。

## 本地质量检查

在独立虚拟环境安装开发依赖，并使用 Node.js 22 或以上版本运行前端测试。

```sh
python -m pip install -r requirements-dev.txt
python -m pip check
python -m ruff check .
python -m mypy
python -m unittest discover -s tests -v
node --test tests/test_webui.js
python stress.py --orders 30 --workers 8 --buyers 3
```

压力脚本只在临时 SQLite 中使用虚构订单。浏览器测试通过本机临时 Flask 服务和 Playwright 运行。先安装浏览器依赖，再执行下列命令。可通过 `CHROME_BIN` 指定已有 Chromium 浏览器，通过 `PYTHON` 指定虚拟环境解释器。

```sh
npm install --no-save --ignore-scripts playwright
npx playwright install chromium
node tests/browser_smoke.cjs
```

## 发布检查

1. 核对 Git 清单包含 `utils/config/__init__.py`、`utils/config/global_config.py` 和本地静态资源。确认未收录私人配置、日志、备份、账号或运行状态。
2. 在干净检出的目录安装依赖，重复上述检查。CI 对 Windows 和 Ubuntu 的 Python 3.11、3.13 运行检查，并在 Ubuntu 的 3.13 任务中运行浏览器测试。
3. 在临时目录验证旧版数据库升级、迁移备份完整性、备份恢复后不自动执行、重复调度与停止失败。使用空数据目录演练 Windows 启动和停止。
4. 修改版本时同步记录兼容性变化及升级注意事项。

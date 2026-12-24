"""
抢票进程管理API
"""
import os
import json
import logging
from flask import Blueprint, jsonify, request
from webui.process_manager import process_manager
from webui.security import existing_env_file_path

process_bp = Blueprint('process', __name__)
logger = logging.getLogger(__name__)


@process_bp.route('/list', methods=['GET'])
def list_processes():
    """获取所有进程列表"""
    try:
        processes = process_manager.get_all_processes()
        return jsonify({
            "success": True,
            "data": [p.to_dict() for p in processes]
        })
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@process_bp.route('/test_notification', methods=['POST'])
def test_notification():
    """测试云湖通知"""
    try:
        data = request.get_json()
        token = data.get('token', '')
        user_id = data.get('user_id', '')

        if not token or not user_id:
            return jsonify({"success": False, "error": "请填写Token和用户ID"}), 400

        # 创建通知器并发送测试消息
        from utils.notification.yhchat import YHChatNotifier
        notifier = YHChatNotifier(token, user_id, 'user')

        success = notifier.send_markdown(
            "🧪 **云湖通知测试**\n\n"
            "这是一条测试消息！\n\n"
            "如果您收到此消息，说明云湖通知配置正确。\n\n"
            "时间：" + __import__('datetime').datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            buttons=[[{
                "text": "查看帮助",
                "actionType": 1,
                "url": "https://www.yhchat.com/document/400-410"
            }]]
        )

        if success:
            return jsonify({"success": True, "message": "测试消息已发送"})
        else:
            return jsonify({"success": False, "error": "发送失败，请检查Token和用户ID"}), 400

    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@process_bp.route('/create', methods=['POST'])
def create_process():
    """创建新进程"""
    try:
        data = request.get_json()
        name = data.get('name', '未命名进程')
        mode = data.get('mode')  # 'presale' 或 'resale'
        config = data.get('config', {})

        if not mode or mode not in ['presale', 'resale']:
            return jsonify({"success": False, "error": "无效的模式"}), 400

        # 验证必要配置
        try:
            existing_env_file_path(config.get('env_file'))
        except ValueError as e:
            return jsonify({"success": False, "error": str(e)}), 400
        except FileNotFoundError:
            return jsonify({"success": False, "error": "环境文件不存在"}), 400

        if not config.get('ticket_id'):
            return jsonify({"success": False, "error": "缺少票种ID"}), 400

        if mode == 'presale' and config.get('manual_start_time_ms') not in (None, ''):
            try:
                start_ms = int(config['manual_start_time_ms'])
                if start_ms <= 0:
                    raise ValueError
                config['manual_start_time_ms'] = start_ms
            except (TypeError, ValueError):
                return jsonify({"success": False, "error": "抢票时间格式不正确"}), 400

        if mode == 'presale' and not config.get('manual_start_time_ms') and not str(config.get('event_id') or '').strip():
            return jsonify({"success": False, "error": "未填写抢票时间时，必须填写活动ID以便读取开售时间"}), 400

        # 创建进程
        process_id = process_manager.create_process(name, mode, config)

        return jsonify({
            "success": True,
            "data": {"process_id": process_id}
        })
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@process_bp.route('/start', methods=['POST'])
def start_process():
    """启动进程"""
    try:
        data = request.get_json()
        process_id = data.get('process_id')

        if not process_id:
            return jsonify({"success": False, "error": "缺少进程ID"}), 400

        success = process_manager.start_process(process_id)

        if success:
            return jsonify({"success": True})
        else:
            return jsonify({"success": False, "error": "启动进程失败"}), 500
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@process_bp.route('/stop', methods=['POST'])
def stop_process():
    """停止进程"""
    try:
        data = request.get_json()
        process_id = data.get('process_id')

        if not process_id:
            return jsonify({"success": False, "error": "缺少进程ID"}), 400

        success = process_manager.stop_process(process_id)

        if success:
            return jsonify({"success": True})
        else:
            return jsonify({"success": False, "error": "停止进程失败"}), 500
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@process_bp.route('/detail', methods=['GET'])
def get_process_detail():
    """获取进程详情"""
    try:
        process_id = request.args.get('process_id')

        if not process_id:
            return jsonify({"success": False, "error": "缺少进程ID"}), 400

        process_info = process_manager.get_process(process_id)

        if not process_info:
            return jsonify({"success": False, "error": "进程不存在"}), 404

        # 读取日志
        webui_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        log_file = os.path.join(webui_dir, "logs", f"{process_info.mode}_{process_id}.log")
        logs = []
        if os.path.exists(log_file):
            try:
                with open(log_file, "r", encoding="utf-8") as f:
                    logs = f.readlines()[-100:]  # 最后100行
            except Exception:
                pass

        return jsonify({
            "success": True,
            "data": {
                "process": process_info.to_dict(),
                "logs": logs
            }
        })
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@process_bp.route('/logs', methods=['GET'])
def get_process_logs():
    """获取进程日志"""
    try:
        process_id = request.args.get('process_id')
        lines = request.args.get('lines', 100, type=int)

        if not process_id:
            return jsonify({"success": False, "error": "缺少进程ID"}), 400

        process_info = process_manager.get_process(process_id)

        if not process_info:
            return jsonify({"success": False, "error": "进程不存在"}), 404

        # 读取日志 - 使用绝对路径
        webui_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        log_file = os.path.join(webui_dir, "logs", f"{process_info.mode}_{process_id}.log")
        logs = []
        if os.path.exists(log_file):
            try:
                with open(log_file, "r", encoding="utf-8") as f:
                    logs = f.readlines()[-lines:]
            except Exception as e:
                logger.error(f"读取日志文件失败: {e}")
        else:
            logger.warning(f"日志文件不存在: {log_file}")

        return jsonify({
            "success": True,
            "data": {"logs": logs}
        })
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@process_bp.route('/cleanup', methods=['POST'])
def cleanup_processes():
    """清理已停止的进程"""
    try:
        process_manager.cleanup_stopped()
        return jsonify({"success": True})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@process_bp.route('/time_offset', methods=['GET'])
def calculate_time_offset():
    """计算时间偏移量"""
    try:
        from utils.time_sync import calculate_time_offset as calc_offset

        offset = calc_offset()

        if offset is None:
            return jsonify({"success": False, "error": "计算时间偏移失败"}), 500

        return jsonify({
            "success": True,
            "data": {
                "offset": offset,
                "offset_ms": offset * 1000
            }
        })
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@process_bp.route('/event_tickets', methods=['GET'])
def get_event_tickets():
    """通过活动ID获取票种列表"""
    try:
        event_id = request.args.get('event_id')
        env_file = request.args.get('env_file')

        if not event_id:
            return jsonify({"success": False, "error": "缺少活动ID"}), 400

        try:
            env_path = existing_env_file_path(env_file)
        except (ValueError, FileNotFoundError) as e:
            return jsonify({"success": False, "error": str(e)}), 400

        with open(env_path, "r", encoding="utf-8") as f:
            env = json.load(f)

        from utils.env2sess import env_to_request_session
        from utils.ticket.check import get_ticket_type_list

        session = env_to_request_session(env)
        ticket_data = get_ticket_type_list(session, event_id, 0.5)

        if not ticket_data:
            return jsonify({"success": False, "error": "获取票种信息失败"}), 500

        # 解析票种列表
        ticket_list = []
        if "result" in ticket_data and ticket_data.get("isSuccess"):
            ticket_list = ticket_data.get("result", {}).get("ticketTypeList", [])
        else:
            ticket_list = ticket_data.get("ticketTypeList", [])

        # 格式化票种信息
        formatted_tickets = []
        for ticket in ticket_list:
            formatted_tickets.append({
                "id": ticket.get("id"),
                "name": ticket.get("ticketName") or ticket.get("name", ""),
                "square": ticket.get("square", ""),
                "price": ticket.get("ticketPrice") or ticket.get("price", 0),
                "remainder": ticket.get("remainderNum", 0),
                "purchase_limit": ticket.get("purchaseNum", 0),
                "is_real_name": ticket.get("realnameAuth") or ticket.get("isRealName", False),
                "sell_start_time": ticket.get("sellStartTime", 0),
                "sell_end_time": ticket.get("sellEndTime", 0),
                "description": ticket.get("ticketDescription", "")
            })

        return jsonify({
            "success": True,
            "data": {
                "tickets": formatted_tickets,
                "count": len(formatted_tickets)
            }
        })
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@process_bp.route('/purchasers', methods=['GET'])
def get_purchasers():
    """获取购买人列表"""
    try:
        env_file = request.args.get('env_file')

        try:
            env_path = existing_env_file_path(env_file)
        except (ValueError, FileNotFoundError) as e:
            return jsonify({"success": False, "error": str(e)}), 400

        with open(env_path, "r", encoding="utf-8") as f:
            env = json.load(f)

        from utils.env2sess import env_to_request_session
        from utils.ticket.check import get_purchaser_list

        session = env_to_request_session(env)
        purchasers = get_purchaser_list(session)

        if purchasers is None:
            return jsonify({"success": False, "error": "获取购买人列表失败，请检查是否已登录"}), 400

        # 格式化购买人信息（与TUI保持一致）
        formatted_purchasers = []
        for p in purchasers:
            formatted_purchasers.append({
                "id": p.get("id"),
                "realname": p.get("realname", ""),
                "idcard": p.get("idcard", ""),
                "mobile": p.get("mobile", ""),
                "isSelf": p.get("isSelf", False)
            })

        return jsonify({
            "success": True,
            "data": {
                "purchasers": formatted_purchasers,
                "count": len(formatted_purchasers)
            }
        })
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@process_bp.route('/global_config', methods=['GET'])
def get_global_config():
    """获取全局配置"""
    try:
        from utils.config import load_global_config
        config = load_global_config()
        return jsonify({"success": True, "data": config})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@process_bp.route('/global_config', methods=['POST'])
def save_global_config():
    """保存全局配置"""
    try:
        data = request.get_json()
        from utils.config import save_global_config as save_config
        success = save_config(data)
        if success:
            return jsonify({"success": True})
        else:
            return jsonify({"success": False, "error": "保存配置失败"}), 500
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@process_bp.route('/proxy_config', methods=['GET'])
def get_proxy_config_api():
    """获取通用代理列表（代理 URL 或 API 导入后的 servers）"""
    try:
        from utils.config import get_proxy_config
        config = get_proxy_config()
        servers = config.get("servers", [])
        return jsonify({
            "success": True,
            "data": {
                "servers": servers,
                "api_url": config.get("api_url", ""),
                "api_protocol": config.get("api_protocol", "auto"),
                "enabled": bool(servers),
            }
        })
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@process_bp.route('/proxy_config', methods=['POST'])
def save_proxy_config_api():
    """保存手工编辑/粘贴后的通用代理 URL 列表"""
    try:
        data = request.get_json(silent=True) or {}
        from utils.config import get_proxy_config, set_proxy_config
        from utils.proxy.generic_proxy import normalize_proxy_servers, normalize_api_protocol
        if "servers_text" in data:
            raw_servers = data.get("servers_text") or ""
        elif "servers" in data:
            raw_servers = data.get("servers") or []
        else:
            raw_servers = get_proxy_config().get("servers", [])
        valid, invalid = normalize_proxy_servers(raw_servers)
        if invalid:
            return jsonify({
                "success": False,
                "error": f"有 {len(invalid)} 条代理地址无法识别，请检查格式",
                "invalid_count": len(invalid),
            }), 400
        if "api_url" in data:
            api_url = str(data.get("api_url") or "").strip()
        else:
            api_url = get_proxy_config().get("api_url", "")
        if api_url:
            from urllib.parse import urlsplit
            parsed = urlsplit(api_url)
            if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
                return jsonify({"success": False, "error": "API 地址必须是 http(s) 链接"}), 400
        protocol = normalize_api_protocol(data.get("api_protocol", get_proxy_config().get("api_protocol", "auto")))
        if not set_proxy_config(servers=valid, api_url=api_url, api_protocol=protocol):
            return jsonify({"success": False, "error": "保存代理配置失败"}), 500
        return jsonify({
            "success": True,
            "data": {"servers": valid, "api_url": api_url, "api_protocol": protocol, "enabled": bool(valid)}
        })
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@process_bp.route('/proxy_import', methods=['POST'])
def import_proxy_config_api():
    """统一识别粘贴内容：直接代理 URL，或提取 API 链接；成功后立即保存"""
    try:
        data = request.get_json(silent=True) or {}
        text = str(data.get("input") or data.get("text") or "").strip()
        if not text:
            return jsonify({"success": False, "error": "请输入代理 URL 或 API 提取链接"}), 400
        from utils.config import set_proxy_config
        from utils.proxy.generic_proxy import ProxyImportError, import_proxy_input, normalize_api_protocol
        protocol = normalize_api_protocol(data.get("api_protocol", "auto"))
        try:
            result = import_proxy_input(text, api_protocol=protocol)
        except ProxyImportError as exc:
            return jsonify({"success": False, "error": str(exc)}), 400
        servers = result["servers"]
        if not servers:
            errors = result.get("errors") or ["未识别到可用代理"]
            return jsonify({"success": False, "error": "；".join(errors), "errors": errors}), 400
        api_url = result.get("api_url", "")
        if not set_proxy_config(servers=servers, api_url=api_url, api_protocol=protocol):
            return jsonify({"success": False, "error": "保存代理配置失败"}), 500
        message = f"已识别并导入 {len(servers)} 个代理"
        errors = result.get("errors", [])
        if errors:
            message += f"（另有 {len(errors)} 条未识别）"
        return jsonify({
            "success": True,
            "data": {
                "servers": servers, "api_url": api_url, "api_protocol": protocol,
                "enabled": True, "direct_count": result.get("direct_count", 0),
                "api_count": result.get("api_count", 0), "errors": errors, "message": message,
            }
        })
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@process_bp.route('/test_proxy', methods=['POST'])
def test_proxy():
    """测试当前全局代理，或 POST servers 传入待测试的代理 URL 列表"""
    try:
        data = request.get_json(silent=True) or {}
        from utils.proxy.generic_proxy import normalize_proxy_servers, test_proxy_servers
        if data.get("servers") is not None:
            raw_servers = data.get("servers") or []
        else:
            from utils.config import get_proxy_config
            raw_servers = get_proxy_config().get("servers", [])
        valid, invalid = normalize_proxy_servers(raw_servers)
        if invalid:
            return jsonify({"success": False, "error": f"有 {len(invalid)} 条代理地址无法识别"}), 400
        if not valid:
            return jsonify({"success": False, "error": "没有可测试的代理"}), 400
        results = test_proxy_servers(valid)
        reachable = sum(1 for item in results if item.get("success"))
        return jsonify({
            "success": True,
            "data": {"total": len(valid), "reachable": reachable, "results": results}
        })
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@process_bp.route('/yhchat_config', methods=['GET'])
def get_yhchat_config_api():
    """获取云湖配置"""
    try:
        from utils.config import get_yhchat_config
        config = get_yhchat_config()
        return jsonify({
            "success": True,
            "data": config
        })
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@process_bp.route('/yhchat_config', methods=['POST'])
def save_yhchat_config_api():
    """保存云湖配置"""
    try:
        data = request.get_json()
        token = data.get('token', '')
        user_id = data.get('user_id', '')
        enabled = data.get('enabled', False)

        from utils.config import set_yhchat_config
        success = set_yhchat_config(token, user_id, enabled)

        if success:
            return jsonify({"success": True})
        else:
            return jsonify({"success": False, "error": "保存配置失败"}), 500
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

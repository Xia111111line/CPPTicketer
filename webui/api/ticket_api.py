"""Ticket and event queries."""
from flask import Blueprint, jsonify, request

from services import queries

ticket_bp = Blueprint("ticket", __name__)

# 城市列表
CITIES = [
    {"code": "", "name": "全部城市"},
    {"code": "110100", "name": "北京"},
    {"code": "310100", "name": "上海"},
    {"code": "440100", "name": "广州"},
    {"code": "440300", "name": "深圳"},
    {"code": "330100", "name": "杭州"},
    {"code": "320100", "name": "南京"},
    {"code": "420100", "name": "武汉"},
    {"code": "510100", "name": "成都"},
    {"code": "500000", "name": "重庆"},
    {"code": "610100", "name": "西安"},
    {"code": "370100", "name": "济南"},
    {"code": "350100", "name": "福州"},
    {"code": "210100", "name": "沈阳"},
    {"code": "220100", "name": "长春"},
    {"code": "230100", "name": "哈尔滨"},
    {"code": "410100", "name": "郑州"},
    {"code": "430100", "name": "长沙"},
    {"code": "340100", "name": "合肥"},
    {"code": "320200", "name": "苏州"},
    {"code": "330200", "name": "宁波"},
    {"code": "350200", "name": "厦门"},
    {"code": "370200", "name": "青岛"},
    {"code": "440600", "name": "佛山"},
    {"code": "441900", "name": "东莞"},
    {"code": "450100", "name": "南宁"},
    {"code": "530100", "name": "昆明"},
    {"code": "520100", "name": "贵阳"},
    {"code": "360100", "name": "南昌"},
    {"code": "130100", "name": "石家庄"},
    {"code": "140100", "name": "太原"},
    {"code": "150100", "name": "呼和浩特"},
    {"code": "620100", "name": "兰州"},
    {"code": "630100", "name": "西宁"},
    {"code": "640100", "name": "银川"},
    {"code": "650100", "name": "乌鲁木齐"},
    {"code": "540100", "name": "拉萨"},
    {"code": "460100", "name": "海口"},
    {"code": "330300", "name": "温州"},
    {"code": "320400", "name": "常州"},
    {"code": "320500", "name": "南通"},
    {"code": "320600", "name": "徐州"},
    {"code": "320700", "name": "连云港"},
    {"code": "320800", "name": "淮安"},
    {"code": "320900", "name": "盐城"},
    {"code": "321000", "name": "扬州"},
    {"code": "321100", "name": "镇江"},
    {"code": "321200", "name": "泰州"},
    {"code": "321300", "name": "宿迁"},
    {"code": "330400", "name": "嘉兴"},
    {"code": "330500", "name": "湖州"},
    {"code": "330600", "name": "绍兴"},
    {"code": "330700", "name": "金华"},
    {"code": "330800", "name": "衢州"},
    {"code": "330900", "name": "舟山"},
    {"code": "331000", "name": "台州"},
    {"code": "331100", "name": "丽水"}
]


@ticket_bp.route('/cities', methods=['GET'])
def get_cities():
    """获取城市列表"""
    return jsonify({
        "success": True,
        "data": CITIES
    })


@ticket_bp.get("/search")
def search_events():
    args = request.args
    try:
        page, size = int(args.get("page", "1")), int(args.get("size", "20"))
    except ValueError as exc:
        raise queries.QueryError(400, "invalid_input", "分页参数必须为整数") from exc
    data = queries.search_events(args.get("env_file"), args.get("keyword", "").strip(),
                                 args.get("city", ""), page, size)
    return jsonify(success=True, data=data)


@ticket_bp.get("/event_detail")
def get_event_detail():
    return jsonify(success=True, data=queries.event_tickets(
        request.args.get("env_file"), request.args.get("event_id")))


@ticket_bp.get("/purchasers")
def get_purchasers():
    return jsonify(success=True, data=queries.purchasers(request.args.get("env_file")))

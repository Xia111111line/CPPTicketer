"""Local Flask application. Importing this module never opens the task database."""
import logging
import os
from pathlib import Path
import secrets
import threading

from flask import Flask, jsonify, render_template, request, send_from_directory, session
from werkzeug.exceptions import HTTPException
from werkzeug.serving import make_server

from services.queries import QueryError
from webui.api.env_api import env_bp
from webui.api.ticket_api import ticket_bp
from webui.api.process_api import process_bp
from webui.api.order_api import order_bp
from webui.api.task_api import task_bp
from webui.process_manager import process_manager, SnipeProcessManager
from webui.security import install_guards, is_local, PROJECT_ROOT
from webui.task_scheduler import TaskScheduler
from webui.task_store import TaskStore
from webui.version import VERSION


def create_app(data_root=None, testing=False):
    root = Path(data_root or PROJECT_ROOT).resolve()
    app = Flask(__name__)
    app.config.update(
        DATA_ROOT=root, TESTING=testing, SESSION_GUARD=not testing,
        SECRET_KEY=secrets.token_hex(32), SESSION_COOKIE_NAME="cpp_local",
        SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Strict",
        MAX_CONTENT_LENGTH=32 * 1024 * 1024,
        INSTANCE_ID=secrets.token_hex(16), SHUTDOWN_KEY=None,
    )
    manager = SnipeProcessManager() if testing or data_root else process_manager
    store = TaskStore(root=root)
    app.extensions.update(task_store=store, task_scheduler=TaskScheduler(store, manager),
                          process_manager=manager)
    install_guards(app)
    for bp, prefix in [(env_bp, "env"), (ticket_bp, "ticket"), (process_bp, "process"),
                       (order_bp, "order"), (task_bp, "task")]:
        app.register_blueprint(bp, url_prefix=f"/api/{prefix}")

    @app.get("/")
    def index():
        token = session.setdefault("csrf", secrets.token_urlsafe(32))
        return render_template("index.html", csrf_token=token, version=VERSION)

    @app.get("/api/status")
    def status():
        return jsonify(status="ok", version=VERSION, service="CPPTicketer",
                       instance_id=app.config["INSTANCE_ID"], pid=os.getpid(),
                       process_count=len(manager.processes))

    @app.post("/api/shutdown")
    def shutdown():
        key = app.config["SHUTDOWN_KEY"]
        provided = request.headers.get("X-Launcher-Key", "")
        if not key or not secrets.compare_digest(key.encode(), provided.encode()):
            return jsonify(success=False, error="仅允许启动器停止此实例", code="forbidden"), 403
        threading.Thread(target=app.extensions["shutdown_server"], daemon=True).start()
        return jsonify(success=True)

    @app.get("/api/static/dingdong.mp3")
    def dingdong():
        return send_from_directory(app.root_path, "dingdong.mp3")

    @app.errorhandler(QueryError)
    def query_error(error):
        return jsonify(success=False, code=error.code, error=str(error)), error.status

    @app.errorhandler(HTTPException)
    def http_error(error):
        return jsonify(success=False, error="请求无效或资源不存在", code=error.name), error.code

    @app.errorhandler(Exception)
    def unexpected(error):
        app.logger.error("Request failed at %s (%s)", request.endpoint, type(error).__name__)
        return jsonify(success=False, error="服务内部错误"), 500

    return app


def run_webui(host="127.0.0.1", port=5000, debug=False):
    if not is_local(host):
        raise ValueError("仅支持本机地址 127.0.0.1、localhost 或 ::1")
    from infrastructure.logs import prune_logs
    # Keep HTTP libraries quiet even in debug mode. Request URLs can include tokens.
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("webui").setLevel(logging.DEBUG if debug else logging.INFO)
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    # Do not persist account identifiers or search terms in access logs.
    logging.getLogger("werkzeug").setLevel(logging.WARNING)
    app = create_app()
    app.config["SHUTDOWN_KEY"] = os.environ.pop("CPP_LAUNCHER_KEY", None)
    if app.config["SHUTDOWN_KEY"]:
        app.config["INSTANCE_ID"] = os.environ.pop("CPP_LAUNCHER_ID", app.config["INSTANCE_ID"])
    scheduler = app.extensions["task_scheduler"]
    with make_server(host, port, app, threaded=True) as server:
        app.extensions["shutdown_server"] = server.shutdown
        scheduler.start()
        try:
            prune_logs()
            server.serve_forever()
        finally:
            scheduler.shutdown()

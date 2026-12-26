"""Loopback-only manual/smoke fixture. No real files, child processes, or provider calls."""
import json
import logging
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from werkzeug.serving import make_server
from webui.app import create_app


def main():
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        for key in ("a", "b"):
            (root / f"environment_{key}.json").write_text(json.dumps({
                "cookie": {"token": "fixture-" + key}, "display_name": "离线账号 " + key.upper(),
            }), encoding="utf-8")
        app = create_app(data_root=root)
        app.config["SHUTDOWN_KEY"] = "fixture"
        for idx in range(3):
            app.extensions["task_store"].create_task({
                "mode": "presale", "event_id": "123", "ticket_id": str(901 + idx), "count": 1,
                "env_file": "environment_a.json", "purchaser_ids": ["1"], "name": f"测试场次 {idx}",
                "ticket_name": "周六普通票",
            })
        with make_server("127.0.0.1", 0, app, threaded=True) as server, \
                patch("socket.socket.connect", side_effect=AssertionError("No outbound sockets")), \
                patch("webui.process_manager.SnipeProcessManager.start_process", return_value=False), \
                patch("services.orders.env_to_request_session", side_effect=AssertionError("offline")):
            app.extensions["shutdown_server"] = server.shutdown
            print(f"http://127.0.0.1:{server.server_port}", flush=True)
            server.serve_forever()


if __name__ == "__main__":
    main()

"""CPPTicketer command-line entry point."""
import argparse
import sys
from pathlib import Path

from webui.version import VERSION


def main():
    parser = argparse.ArgumentParser(description="CPPTicketer 本地票务工作台")
    parser.add_argument("--host", default="127.0.0.1", help="仅限本机回环地址")
    parser.add_argument("--port", type=int, default=5000)
    parser.add_argument("--debug", action="store_true", help="详细日志，不启用重载与交互调试")
    parser.add_argument("--check", action="store_true", help="自检后退出，不启动任务")
    parser.add_argument("--version", action="version", version=VERSION)
    args = parser.parse_args()
    from infrastructure.preflight import check
    try:
        check(Path(__file__).resolve().parent, args.host, args.port)
        if args.check:
            print(f"CPPTicketer {VERSION} 自检通过")
            return
        from webui.app import run_webui
        print(f"CPPTicketer {VERSION} · http://{args.host}:{args.port}", flush=True)
        run_webui(host=args.host, port=args.port, debug=args.debug)
    except KeyboardInterrupt:
        print("服务已停止")
    except (RuntimeError, ValueError, OSError, ImportError) as exc:
        print(f"启动失败：{exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()

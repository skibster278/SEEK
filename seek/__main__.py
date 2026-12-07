"""SEEK command line.

  python -m seek                 start the server and print the UI address
  python -m seek serve --port N  same, on another port (--host 0.0.0.0 to expose; read docs first)
  python -m seek eval [suite]    run an evaluation suite against the active backend
  python -m seek export [file]   export rated task trajectories as JSONL (training data)
  python -m seek doctor          check backends, browser and desktop prerequisites
  python -m seek token           print the access token
"""
from __future__ import annotations

import argparse
import asyncio
import os
import shutil
import sys


def main() -> None:
    ap = argparse.ArgumentParser(prog="seek", description="SEEK — Specialized Enhanced Engineered King")
    sub = ap.add_subparsers(dest="cmd")
    s = sub.add_parser("serve")
    s.add_argument("--host", default=os.environ.get("SEEK_HOST", "127.0.0.1"))
    s.add_argument("--port", type=int, default=int(os.environ.get("SEEK_PORT", 7777)))
    s.add_argument("--backend", help="anthropic | ollama | offline")
    s.add_argument("--open", action="store_true", help="open the UI in your browser")
    e = sub.add_parser("eval")
    e.add_argument("suite", nargs="?", default="core")
    e.add_argument("--backend")
    x = sub.add_parser("export")
    x.add_argument("out", nargs="?", default="seek-trajectories.jsonl")
    x.add_argument("--min-rating", type=int, default=0)
    sub.add_parser("doctor")
    sub.add_parser("token")
    args = ap.parse_args()
    cmd = args.cmd or "serve"

    if cmd == "serve":
        if getattr(args, "backend", None):
            os.environ["SEEK_BACKEND"] = args.backend
        import uvicorn

        from .config import auth_token

        host = getattr(args, "host", "127.0.0.1")
        port = getattr(args, "port", 7777)
        url = f"http://{'localhost' if host in ('127.0.0.1', '0.0.0.0') else host}:{port}/#token={auth_token()}"
        print("\n  ███ SEEK online")
        print(f"  ▸ open: {url}\n")
        if host not in ("127.0.0.1", "localhost"):
            print("  ! Listening beyond localhost. Anyone with the token can operate this machine; "
                  "put SEEK behind TLS (see docs/MACHINES.md).\n")
        if getattr(args, "open", False):
            import webbrowser

            webbrowser.open(url)
        uvicorn.run("seek.server:app", host=host, port=port, log_level="warning")
    elif cmd == "token":
        from .config import auth_token

        print(auth_token())
    elif cmd == "eval":
        from .evals.runner import print_report, run_suite

        res = asyncio.run(run_suite(args.suite, args.backend))
        print_report(res)
        sys.exit(0 if res["passed"] == res["total"] else 1)
    elif cmd == "export":
        from .learning.export import export_jsonl

        data = export_jsonl(args.min_rating)
        with open(args.out, "w") as f:
            f.write(data)
        print(f"Wrote {data.count(chr(10))} trajectories to {args.out}")
    elif cmd == "doctor":
        from .models import describe_backends

        for b in describe_backends():
            print(f"[{'ok' if b['available'] else '--'}] backend {b['name']:9} {b['label']}: {b['status']}")
        try:
            import playwright  # noqa: F401

            print("[ok] playwright installed (browser control). If launching fails: `playwright install chromium`")
        except ImportError:
            print("[--] playwright missing: pip install playwright && playwright install chromium")
        for tool in ("xdotool", "import", "Xvfb"):
            print(f"[{'ok' if shutil.which(tool) else '--'}] {tool} (only needed on machines SEEK controls as desktops)")


if __name__ == "__main__":
    main()

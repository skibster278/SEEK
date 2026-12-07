"""SEEK command line.

  python -m seek                 start the server and print the UI address
  python -m seek serve --port N  same, on another port (--host 0.0.0.0 to expose; read docs first)
  python -m seek eval [suite]    run an evaluation suite against the active backend
  python -m seek export [file]   export rated task trajectories as JSONL (training data)
  python -m seek bootstrap -n N  build N verified reference trajectories with no model (teaches tool habits)
  python -m seek practice        self-practice on auto-graded tasks; verified wins become training data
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
    x.add_argument("--only-source", help="keep trajectories whose backend label contains this text")
    bs = sub.add_parser("bootstrap", help="replay reference solutions through the real agent loop; no model needed")
    bs.add_argument("-n", type=int, default=500)
    bs.add_argument("--families")
    bs.add_argument("--seed", type=int)
    bs.add_argument("--prepare", action="store_true", help="then export + split into training/data/{train,val}.jsonl")
    pr = sub.add_parser("practice", help="generate auto-graded tasks; keep verified successes as training data")
    pr.add_argument("-n", type=int, default=20, help="tasks per round")
    pr.add_argument("--samples", type=int, default=1, help="attempts per task")
    pr.add_argument("--families", help="comma-separated, default all (see seek/learning/practice.py)")
    pr.add_argument("--backend")
    pr.add_argument("--seed", type=int)
    pr.add_argument("--keep-failures", action="store_true", help="keep failed attempts rated 👎 instead of deleting them")
    pr.add_argument("--forever", action="store_true", help="keep practicing in rounds until Ctrl+C")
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

        data = export_jsonl(args.min_rating, args.only_source)
        with open(args.out, "w") as f:
            f.write(data)
        print(f"Wrote {data.count(chr(10))} trajectories to {args.out}")
    elif cmd == "bootstrap":
        from .learning.bootstrap import bootstrap

        res = asyncio.run(bootstrap(args.n, args.families.split(",") if args.families else None, args.seed))
        print(f"\nkept {res['kept']}/{res['requested']} verified trajectories in {res['seconds']}s")
        for fam, st in res["families"].items():
            print(f"  {fam:20} {st['kept']}/{st['attempts']}")
        for line in res["rejected"][:10]:
            print("  REJECTED", line)
        if args.prepare and res["kept"]:
            import subprocess

            from .config import ROOT, DATA_DIR
            from .learning.export import export_jsonl

            out = DATA_DIR / "bootstrap-export.jsonl"
            out.write_text(export_jsonl(1, "Scripted"))
            subprocess.run([sys.executable, str(ROOT / "training" / "prepare_dataset.py"), str(out),
                            "--out", str(ROOT / "training" / "data")], check=True)
            print("\nNext: upload training/data/*.jsonl + training/finetune_free.py to Colab (training/SEEK_finetune.ipynb)")
    elif cmd == "practice":
        from .learning.practice import practice, run_forever

        kw = dict(n=args.n, samples=args.samples, backend_name=args.backend, seed=args.seed,
                  families=args.families.split(",") if args.families else None, keep_failures=args.keep_failures)
        if args.forever:
            run_forever(**kw)
        else:
            res = asyncio.run(practice(**kw))
            print(f"\n{res['passed']}/{res['attempts']} verified successes on {res['backend']}:{res['model']}")
            for fam, st in res["families"].items():
                print(f"  {fam:13} {st}")
            if res["passed"]:
                print("\nNext: python -m seek export data/export.jsonl --min-rating 1  (see docs/TRAINING.md)")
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

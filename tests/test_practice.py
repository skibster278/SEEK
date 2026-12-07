"""Self-practice: generated tasks must be gradeable, and graders must accept right and reject wrong work."""
import random
import re

from seek.config import WORKSPACE_DIR
from seek.evals.runner import _has_number, _py_check
from seek.learning import practice as P

REFERENCE, FIXES = P.REFERENCE, {k: v[0] for k, v in P.BUG_FIX.items()}


def _setup(case):
    for rel, content in case.get("setup_files", {}).items():
        p = WORKSPACE_DIR / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)


def _checks_pass(case, answer=""):
    """A lightweight stand-in for runner.run_case's check loop, for testing generators in
    isolation (no live agent/tools). Only number/contains/py_check are meaningful outside a real
    multi-turn run; tool_output_contains scans the *whole* transcript's tool results, which this
    single-shot helper has none of, so callers filter it out of case["checks"] before calling this
    (the real tool_output_contains behavior is covered by the end-to-end bootstrap tests below)."""
    for chk in case["checks"]:
        typ, val = chk["type"], chk["value"]
        if typ == "number":
            v, tol = val if isinstance(val, list) else [val, 1e-6]
            ok = _has_number(answer, v, tol)
        elif typ == "contains":
            ok = val.lower() in answer.lower()
        elif typ == "py_check":
            ok, _ = _py_check(val)
        else:
            raise AssertionError(f"{typ}: filter this check type out before calling _checks_pass")
        if not ok:
            return False
    return True


def test_number_check_ignores_formatting():
    assert _has_number("The total is **1,234,567.50** dollars.", 1234567.5)
    assert _has_number("Answer: -42", -42)
    assert not _has_number("Answer: 421", 42)


def test_code_tasks_accept_correct_and_reject_wrong_solutions():
    WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)
    for name, _desc, _test in P.SPECS:
        case = P.write_code(random.Random(0), f"t-{name}")
        path = f"practice/t-{name}/{name}.py"
        case["checks"] = [{"type": "py_check", "value": P._import(path) + _test}]
        (WORKSPACE_DIR / path).parent.mkdir(parents=True, exist_ok=True)
        (WORKSPACE_DIR / path).write_text(f"def {name}(*a, **k):\n    return None\n")
        assert not _checks_pass(case), f"{name}: a stub must fail"
        (WORKSPACE_DIR / path).write_text(REFERENCE[name])
        assert _checks_pass(case), f"{name}: the reference solution must pass"


def test_bug_tasks_fail_before_and_pass_after_fix():
    rng = random.Random(1)
    seen = set()
    while len(seen) < len(P.BUGS):
        case = P.fix_bug(rng, f"b{len(seen)}")
        name = next(p.rsplit("/", 1)[-1][:-3] for p in case["setup_files"] if not p.rsplit("/", 1)[-1].startswith("test_"))
        if name in seen:
            continue
        seen.add(name)
        case["checks"] = [c for c in case["checks"] if c["type"] == "py_check"]
        _setup(case)
        assert not _checks_pass(case), f"{name}: the buggy version must fail"
        (WORKSPACE_DIR / f"practice/{case['id']}/{name}.py").write_text(FIXES[name])
        assert _checks_pass(case), f"{name}: the fixed version must pass"


def test_data_tasks_have_consistent_answers():
    rng = random.Random(2)
    for _ in range(30):
        for fam in ("csv_analysis", "log_search"):
            case = P.FAMILIES[fam](rng, "d")
            assert case["setup_files"] and case["checks"]
    # recompute one revenue answer independently from the generated file
    case = next(c for c in (P.csv_analysis(random.Random(s), "r") for s in range(50)) if "total revenue" in c["prompt"])
    region = re.search(r"for the (\w+) region", case["prompt"]).group(1)
    rows = [l.split(",") for l in next(iter(case["setup_files"].values())).splitlines()[1:]]
    total = round(sum(int(u) * float(p) for r, _, u, p in rows if r == region), 2)
    assert _checks_pass(case, f"Revenue for {region}: ${total:,.2f}")


def test_graph_tasks_accept_correct_and_reject_buggy_dijkstra():
    WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)
    for seed in range(20):
        rng = random.Random(seed)
        case = P.graph_shortest_path(rng, f"g{seed}")
        case["checks"] = [c for c in case["checks"] if c["type"] == "py_check"]
        path = f"practice/g{seed}/pathfind.py"
        (WORKSPACE_DIR / path).parent.mkdir(parents=True, exist_ok=True)
        (WORKSPACE_DIR / path).write_text("def shortest_path(*a, **k):\n    return 'wrong'\n")
        assert not _checks_pass(case), "a stub must fail the graph task"
        (WORKSPACE_DIR / path).write_text(P.DIJKSTRA_SRC)
        assert _checks_pass(case), f"seed {seed}: the reference Dijkstra must pass its own generated checks"


def test_graph_demo_scripts_are_syntactically_valid():
    # Regression test: an f-string embedding repr() of a single-quoted node name inside a
    # single-quoted print literal previously produced a quote collision (SyntaxError at runtime).
    for seed in range(40):
        rng = random.Random(seed)
        for buggy in (False, True):
            case = P._graph_task(random.Random(seed * 7 + buggy), f"c{seed}{buggy}", buggy)
            for role, calls in case["demo"]:
                for name, args in calls:
                    if name == "run_python":
                        compile(args["code"], "<demo>", "exec")  # raises SyntaxError if broken


def test_graph_bug_variant_fails_before_and_passes_after_fix():
    rng = random.Random(4)
    for seed in range(15):
        case = P.graph_shortest_path_bug(random.Random(seed), f"gb{seed}")
        case["checks"] = [c for c in case["checks"] if c["type"] == "py_check"]
        _setup(case)
        assert not _checks_pass(case), f"seed {seed}: the buggy Dijkstra must fail its own test"
        path = next(iter(case["setup_files"]))
        (WORKSPACE_DIR / path).write_text(P.DIJKSTRA_SRC)
        assert _checks_pass(case), f"seed {seed}: the fixed Dijkstra must pass"


async def test_brute_force_login_runs_a_real_local_http_attack():
    """The demo starts a real server on 127.0.0.1, sends real HTTP requests to find the
    password, and the server self-terminates shortly after — it never leaves localhost."""
    import subprocess

    from seek.learning.bootstrap import bootstrap

    res = await bootstrap(n=6, families=["brute_force_login"], seed=12, log=lambda *_: None, progress_every=0)
    assert res["families"]["brute_force_login"] == {"attempts": 6, "kept": 6}
    import time

    time.sleep(11)  # past the server's self-destruct watchdog
    out = subprocess.run(["pgrep", "-f", "login_server.py"], capture_output=True, text=True)
    assert out.stdout.strip() == "", f"login_server.py processes still running: {out.stdout}"


async def test_practice_keeps_only_verified_successes():
    from seek.agent.tasks import tasks
    from seek.db import get_db

    res = await P.practice(n=3, samples=2, backend_name="offline", families=["arithmetic"], seed=3, log=lambda *_: None)
    assert res["attempts"] == 6 and res["passed"] == 6
    kept = get_db().query("SELECT * FROM tasks WHERE title LIKE '[practice]%'")
    assert len(kept) >= 6 and all(t["rating"] == 1 for t in kept)
    assert not any(t["title"].startswith("[practice]") for t in tasks.list())  # hidden from the UI list
    from seek.learning.export import export_jsonl
    assert export_jsonl(1).count("\n") >= 6


def test_owner_settings_shape_the_system_prompt():
    from seek.agent.prompts import SYSTEM_PROMPT, build_system_prompt
    from seek.config import settings

    base = build_system_prompt()
    assert base.startswith(SYSTEM_PROMPT) and "The person using SEEK built this SEEK installation" in base
    settings.update({"owner": {"name": "Ada", "instructions": "Call me boss. Always give a cost estimate."}})
    try:
        p = build_system_prompt()
        assert "Ada built this SEEK installation and owns it" in p
        assert p.endswith("# Your owner's standing instructions\nCall me boss. Always give a cost estimate.\n")
        assert build_system_prompt() == p  # byte-stable between turns (prompt caching)
    finally:
        settings.update({"owner": {"name": "", "instructions": ""}})

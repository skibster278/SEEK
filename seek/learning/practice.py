"""SEEK practice: unlimited, automatically graded tasks that turn into free training data.

How self-improvement works here (rejection-sampling fine-tuning, also known as STaR):

1. Generate a fresh task whose correct outcome a program can check (an exact number, a test suite
   that must pass, a file with known contents).
2. Let SEEK attempt it, several times if you like, with whatever backend is active. Use a local
   open-weight model (Ollama) if you intend to train on the results.
3. Grade every attempt with the checks. Passing attempts are kept and rated 👍; failures are
   discarded (or kept and rated 👎 with --keep-failures).
4. `python -m seek export --min-rating 1` then contains only verified-correct trajectories, which
   `training/finetune_free.py` turns into a better model. Serve it, practice again, repeat.

The model can only learn from tasks it sometimes gets right, so the families below range from easy
to hard. Add your own: any function that returns a case dict (see evals/runner.py for check
types) works, and families that mirror your real work teach the most.
"""
from __future__ import annotations

import asyncio
import json
import random
import shutil
import time
import uuid
from collections import Counter, defaultdict
from typing import Callable

from ..agent.tasks import tasks
from ..config import WORKSPACE_DIR
from ..db import get_db
from ..models import get_backend

Case = dict
FAMILIES: dict[str, Callable[[random.Random, str], Case]] = {}


def family(name: str):
    def deco(fn):
        FAMILIES[name] = fn
        return fn
    return deco


# ------------------------------------------------------------------ arithmetic
@family("arithmetic")
def arithmetic(rng: random.Random, cid: str) -> Case:
    a, b, c = rng.randint(100, 99999), rng.randint(11, 9999), rng.randint(2, 999)
    op = rng.choice(["{a} * {b} - {c}", "({a} + {b}) * {c}", "{a} ** 2 % {b} + {c}", "{a} * {c} // {b}"])
    expr = op.format(a=a, b=b, c=c)
    return {"id": cid, "family": "arithmetic", "prompt": f"Calculate {expr}",
            "checks": [{"type": "number", "value": eval(expr)}]}  # noqa: S307 - expr is generated here


# ------------------------------------------------------------------ data analysis
REGIONS = ["North", "South", "East", "West", "Central"]
PRODUCTS = ["alpha", "bravo", "cobalt", "delta", "ember", "flux"]


@family("csv_analysis")
def csv_analysis(rng: random.Random, cid: str) -> Case:
    rows = [(rng.choice(REGIONS), rng.choice(PRODUCTS), rng.randint(1, 60), round(rng.uniform(2, 90), 2))
            for _ in range(rng.randint(30, 80))]
    path = f"practice/{cid}/sales.csv"
    csv = "region,product,units,unit_price\n" + "\n".join(f"{r},{p},{u},{pr}" for r, p, u, pr in rows) + "\n"
    kind = rng.choice(["revenue", "units", "best_product"])
    region = rng.choice(sorted({r[0] for r in rows}))
    if kind == "revenue":
        ans = round(sum(u * pr for r, _, u, pr in rows if r == region), 2)
        q = f"What is the total revenue (units × unit_price) for the {region} region in {path}? Give the number rounded to 2 decimals."
        checks = [{"type": "number", "value": [ans, 0.011]}]
    elif kind == "units":
        prod = rng.choice(PRODUCTS)
        ans = sum(u for _, p, u, _ in rows if p == prod)
        q = f"How many units of product '{prod}' were sold in total across all regions, according to {path}?"
        checks = [{"type": "number", "value": ans}]
    else:
        rev = Counter()
        for r, p, u, pr in rows:
            if r == region:
                rev[p] += u * pr
        (best, _), = rev.most_common(1)
        q = f"Which product generated the most revenue (units × unit_price) in the {region} region, according to {path}? Answer with the product name."
        checks = [{"type": "contains", "value": best}]
    return {"id": cid, "family": "csv_analysis", "requires": "llm", "prompt": q, "setup_files": {path: csv}, "checks": checks}


# ------------------------------------------------------------------ log search
@family("log_search")
def log_search(rng: random.Random, cid: str) -> Case:
    comps = ["disk", "network", "auth", "db", "cache"]
    levels = ["INFO"] * 6 + ["WARN"] * 2 + ["ERROR"] * 2
    lines = []
    for i in range(rng.randint(150, 400)):
        lv, comp = rng.choice(levels), rng.choice(comps)
        lines.append(f"2026-11-{rng.randint(1, 30):02d}T{rng.randint(0, 23):02d}:{rng.randint(0, 59):02d}:00 {lv} [{comp}] event {i} code={rng.randint(100, 599)}")
    lv, comp = rng.choice(["ERROR", "WARN"]), rng.choice(comps)
    ans = sum(1 for l in lines if f" {lv} [{comp}]" in l)
    path = f"practice/{cid}/app.log"
    return {"id": cid, "family": "log_search", "requires": "llm",
            "prompt": f"How many {lv} lines from the [{comp}] component are in {path}? Count exactly.",
            "setup_files": {path: "\n".join(lines) + "\n"}, "checks": [{"type": "number", "value": ans}]}


# ------------------------------------------------------------------ write code that passes tests
SPECS = [
    ("is_prime", "is_prime(n: int) -> bool, True when n is a prime number (False for n < 2)",
     "assert [n for n in range(30) if m.is_prime(n)] == [2,3,5,7,11,13,17,19,23,29]; assert not m.is_prime(7917); assert m.is_prime(7919)"),
    ("to_roman", "to_roman(n: int) -> str converting 1..3999 to Roman numerals",
     "assert m.to_roman(1994) == 'MCMXCIV'; assert m.to_roman(3999) == 'MMMCMXCIX'; assert m.to_roman(4) == 'IV'"),
    ("rle", "rle(s: str) -> str run-length encoding, e.g. 'aaabcc' -> 'a3b1c2' ('' -> '')",
     "assert m.rle('aaabcc') == 'a3b1c2'; assert m.rle('') == ''; assert m.rle('z') == 'z1'"),
    ("merge_intervals", "merge_intervals(xs: list[list[int]]) -> list[list[int]] merging overlapping closed intervals, sorted by start",
     "assert m.merge_intervals([[8,10],[1,3],[2,6],[15,18]]) == [[1,6],[8,10],[15,18]]; assert m.merge_intervals([[1,4],[4,5]]) == [[1,5]]; assert m.merge_intervals([]) == []"),
    ("flatten", "flatten(x) -> list flattening arbitrarily nested lists/tuples into a flat list",
     "assert m.flatten([1,[2,[3,(4,5)]],[]]) == [1,2,3,4,5]; assert m.flatten([]) == []"),
    ("word_freq", "word_freq(text: str, k: int) -> list[tuple[str,int]]: the k most frequent lowercase words (letters only), ties broken alphabetically",
     "assert m.word_freq('b a B c a b', 2) == [('b',3),('a',2)]; assert m.word_freq('x y', 5) == [('x',1),('y',1)]"),
    ("valid_parens", "valid_parens(s: str) -> bool, True when (), [] and {} in s are balanced and properly nested (other chars ignored)",
     "assert m.valid_parens('a(b[c]{d})'); assert not m.valid_parens('(]'); assert not m.valid_parens('(('); assert m.valid_parens('')"),
    ("lcs_len", "lcs_len(a: str, b: str) -> int length of the longest common subsequence",
     "assert m.lcs_len('ABCBDAB','BDCABA') == 4; assert m.lcs_len('','x') == 0"),
]


def _import(path: str) -> str:
    return ("import importlib.util as u; s = u.spec_from_file_location('m', %r); m = u.module_from_spec(s); "
            "s.loader.exec_module(m); " % path)


@family("write_code")
def write_code(rng: random.Random, cid: str) -> Case:
    name, desc, test = rng.choice(SPECS)
    path = f"practice/{cid}/{name}.py"
    return {"id": cid, "family": "write_code", "requires": "llm",
            "prompt": f"Create {path} defining {desc}. Test it yourself before you report back.",
            "cleanup_files": [path], "checks": [{"type": "py_check", "value": _import(path) + test}]}


# ------------------------------------------------------------------ fix a bug
BUGS = [
    ("average", "def average(xs):\n    return sum(xs) / len(xs) - 1\n",
     "assert m.average([2, 4, 6]) == 4; assert m.average([5]) == 5"),
    ("last_n", "def last_n(xs, n):\n    return xs[-n - 1:]\n",
     "assert m.last_n([1, 2, 3, 4], 2) == [3, 4]; assert m.last_n([1], 1) == [1]"),
    ("count_vowels", "def count_vowels(s):\n    return sum(1 for c in s if c in 'aeio')\n",
     "assert m.count_vowels('Education') == 5; assert m.count_vowels('xyz') == 0"),
    ("dedupe", "def dedupe(xs):\n    return list(set(xs))\n",
     "assert m.dedupe([3, 1, 3, 2, 1]) == [3, 1, 2]"),
    ("clamp", "def clamp(x, lo, hi):\n    return max(hi, min(lo, x))\n",
     "assert m.clamp(5, 0, 10) == 5; assert m.clamp(-1, 0, 10) == 0; assert m.clamp(99, 0, 10) == 10"),
]


@family("fix_bug")
def fix_bug(rng: random.Random, cid: str) -> Case:
    name, code, test = rng.choice(BUGS)
    path = f"practice/{cid}/{name}.py"
    test_path = f"practice/{cid}/test_{name}.py"
    test_file = _import(path).replace("; ", "\n") + "\n" + test.replace("; ", "\n") + "\nprint('ok')\n"
    return {"id": cid, "family": "fix_bug", "requires": "llm",
            "prompt": f"{test_path} fails against {path}. Find and fix the bug in {path} (don't edit the test), then confirm the test passes.",
            "setup_files": {path: code, test_path: test_file},
            "checks": [{"type": "py_check", "value": f"import runpy; runpy.run_path({test_path!r})"}]}


# ------------------------------------------------------------------ runner
def generate(n: int, families: list[str] | None = None, seed: int | None = None) -> list[Case]:
    rng = random.Random(seed)
    names = families or list(FAMILIES)
    unknown = set(names) - set(FAMILIES)
    if unknown:
        raise ValueError(f"Unknown practice families: {', '.join(sorted(unknown))}. Known: {', '.join(FAMILIES)}")
    return [FAMILIES[rng.choice(names)](rng, f"{int(time.time())}-{uuid.uuid4().hex[:6]}") for _ in range(n)]


async def practice(n: int = 20, samples: int = 1, backend_name: str | None = None, families: list[str] | None = None,
                   seed: int | None = None, keep_failures: bool = False, log=print) -> dict:
    """Generate n tasks, attempt each `samples` times, keep verified successes as 👍 training data."""
    from ..evals.runner import run_case
    from ..machines.manager import machines

    machines.seed_defaults()
    backend = get_backend(backend_name)
    stats: dict[str, Counter] = defaultdict(Counter)
    for case in generate(n, families, seed):
        fam = case["family"]
        for _ in range(samples):
            res = await run_case({**case, "keep_task": True, "timeout": case.get("timeout", 600)}, backend_name, "[practice]")
            if res.get("skipped"):
                stats[fam]["skipped"] += 1
                break
            stats[fam]["attempts"] += 1
            if res["passed"]:
                stats[fam]["passed"] += 1
                tasks.rate(res["task_id"], 1)
            elif keep_failures:
                tasks.rate(res["task_id"], -1)
            else:
                await tasks.delete(res["task_id"])
            log(f"  {'PASS' if res['passed'] else 'FAIL'} {fam:13} {res['seconds']:>6}s  {case['prompt'][:70]}")
        shutil.rmtree(WORKSPACE_DIR / "practice" / case["id"], ignore_errors=True)
    attempts = sum(s["attempts"] for s in stats.values())
    passed = sum(s["passed"] for s in stats.values())
    summary = {fam: dict(s) for fam, s in stats.items()}
    get_db().execute(
        "INSERT INTO eval_runs(suite, backend, model, score, passed, total, details, created) VALUES (?,?,?,?,?,?,?,?)",
        ("practice", backend.name, backend.model, passed / attempts if attempts else 0.0, passed, attempts,
         json.dumps([{"id": f, **s} for f, s in summary.items()]), time.time()))
    return {"backend": backend.name, "model": backend.model, "attempts": attempts, "passed": passed, "families": summary}


def run_forever(**kw) -> None:
    """Practice in rounds until interrupted (Ctrl+C), printing the pass rate after each round."""
    rnd = 0
    try:
        while True:
            rnd += 1
            res = asyncio.run(practice(**kw))
            rate = f"{res['passed']}/{res['attempts']}" if res["attempts"] else "nothing attempted"
            print(f"round {rnd}: {rate} verified successes kept")
            if not res["attempts"]:
                return
    except KeyboardInterrupt:
        print(f"\nstopped after {rnd} round(s)")

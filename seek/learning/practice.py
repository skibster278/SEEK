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

Every case also carries a ``demo``: a known-good solution written as a script of agent turns.
``seek bootstrap`` replays those through the real agent loop to build trajectories without any
language model (see learning/bootstrap.py). ``practice`` ignores them.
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


# ------------------------------------------------------------------ helpers
def _plan(titles: list[str], done: int = 0) -> tuple[str, dict]:
    steps = [{"title": t, "status": "done" if i < done else "active" if i == done else "pending"}
             for i, t in enumerate(titles)]
    return "update_plan", {"steps": steps}


def _with_plan(rng: random.Random, titles: list[str], turns: list, prob: float = 0.5) -> list:
    """Optionally wrap a script in plan updates, as the system prompt asks for multi-step work.

    The plan is published alongside the first action and closed (all steps done) just before the
    final report.
    """
    if rng.random() >= prob:
        return turns
    out = []
    for i, (text, calls) in enumerate(turns):
        if i == 0 and calls:
            calls = [_plan(titles, 0), *calls]
        out.append((text, calls))
    out.insert(len(out) - 1, ("", [_plan(titles, len(titles))]))
    return out


def _import(path: str) -> str:
    return ("import importlib.util as u; s = u.spec_from_file_location('m', %r); m = u.module_from_spec(s); "
            "s.loader.exec_module(m); " % path)


def _say(rng: random.Random, *variants: str) -> str:
    return rng.choice(variants)


# ------------------------------------------------------------------ arithmetic
@family("arithmetic")
def arithmetic(rng: random.Random, cid: str) -> Case:
    a, b, c = rng.randint(100, 99999), rng.randint(11, 9999), rng.randint(2, 999)
    op = rng.choice(["{a} * {b} - {c}", "({a} + {b}) * {c}", "{a} ** 2 % {b} + {c}", "{a} * {c} // {b}"])
    expr = op.format(a=a, b=b, c=c)
    val = eval(expr)  # noqa: S307 - expr is generated here
    prompt = _say(rng, f"Calculate {expr}", f"What is {expr}?", f"Compute {expr} exactly.")
    return {"id": cid, "family": "arithmetic", "prompt": prompt, "checks": [{"type": "number", "value": val}],
            "demo": [("", [("run_python", {"code": f"print({expr})"})]), (f"`{expr}` = **{val}**", [])]}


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
    load = f"import csv\nrows = list(csv.DictReader(open({path!r})))\n"
    titles = ["Inspect the data", "Compute the answer", "Report"]
    if kind == "revenue":
        ans = round(sum(u * pr for r, _, u, pr in rows if r == region), 2)
        q = _say(rng, f"What is the total revenue (units × unit_price) for the {region} region in {path}? Give the number rounded to 2 decimals.",
                 f"Using {path}, total up units × unit_price for region {region}. Round to 2 decimals.")
        checks = [{"type": "number", "value": [ans, 0.011]}]
        code = load + f"total = sum(int(r['units']) * float(r['unit_price']) for r in rows if r['region'] == {region!r})\nprint(round(total, 2))\n"
        final = f"Total revenue for the {region} region is **${ans:,.2f}**."
    elif kind == "units":
        prod = rng.choice(PRODUCTS)
        ans = sum(u for _, p, u, _ in rows if p == prod)
        q = _say(rng, f"How many units of product '{prod}' were sold in total across all regions, according to {path}?",
                 f"Count the total units sold of '{prod}' (all regions) in {path}.")
        checks = [{"type": "number", "value": ans}]
        code = load + f"print(sum(int(r['units']) for r in rows if r['product'] == {prod!r}))\n"
        final = f"**{ans:,}** units of {prod} were sold across all regions."
    else:
        rev = Counter()
        for r, p, u, pr in rows:
            if r == region:
                rev[p] += u * pr
        (best, amount), = rev.most_common(1)
        q = _say(rng, f"Which product generated the most revenue (units × unit_price) in the {region} region, according to {path}? Answer with the product name.",
                 f"In {path}, which product earns the most revenue (units × unit_price) in {region}? Name it.")
        checks = [{"type": "contains", "value": best}]
        code = (load + "from collections import defaultdict\nrev = defaultdict(float)\nfor r in rows:\n"
                f"    if r['region'] == {region!r}:\n        rev[r['product']] += int(r['units']) * float(r['unit_price'])\n"
                "best = max(rev, key=rev.get)\nprint(best, round(rev[best], 2))\n")
        final = f"**{best}** generates the most revenue in {region} (${amount:,.2f})."
    demo = _with_plan(rng, titles, [("", [("read_file", {"path": path})]), ("", [("run_python", {"code": code})]), (final, [])], 0.4)
    return {"id": cid, "family": "csv_analysis", "requires": "llm", "prompt": q, "setup_files": {path: csv},
            "checks": checks, "demo": demo}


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
    q = _say(rng, f"How many {lv} lines from the [{comp}] component are in {path}? Count exactly.",
             f"Count the {lv} entries logged by [{comp}] in {path}.")
    count = f"print(sum(1 for line in open({path!r}) if ' {lv} [{comp}]' in line))\n"
    demo = _with_plan(rng, ["Check the log format", "Count matching lines", "Report"], [
        ("I'll check the log format before counting.", [("run_shell", {"command": f"head -3 {path}"})]),
        ("Lines look like `<time> <LEVEL> [<component>] ...`, so I'll count exact matches on the level and component.",
         [("run_python", {"code": count})]),
        (f"There are **{ans}** {lv} lines from [{comp}] in the log.", [])], 0.3)
    return {"id": cid, "family": "log_search", "requires": "llm", "prompt": q,
            "setup_files": {path: "\n".join(lines) + "\n"}, "checks": [{"type": "number", "value": ans}], "demo": demo}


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

REFERENCE = {
    "is_prime": "def is_prime(n):\n    return n > 1 and all(n % d for d in range(2, int(n**.5) + 1))\n",
    "to_roman": ("def to_roman(n):\n    out = ''\n    for v, s in [(1000,'M'),(900,'CM'),(500,'D'),(400,'CD'),(100,'C'),(90,'XC'),(50,'L'),"
                 "(40,'XL'),(10,'X'),(9,'IX'),(5,'V'),(4,'IV'),(1,'I')]:\n        while n >= v:\n            out += s; n -= v\n    return out\n"),
    "rle": "import itertools\n\n\ndef rle(s):\n    return ''.join(f'{k}{len(list(g))}' for k, g in itertools.groupby(s))\n",
    "merge_intervals": ("def merge_intervals(xs):\n    out = []\n    for a, b in sorted(xs):\n        if out and a <= out[-1][1]:\n"
                        "            out[-1][1] = max(out[-1][1], b)\n        else:\n            out.append([a, b])\n    return out\n"),
    "flatten": ("def flatten(x):\n    out = []\n    for i in x:\n        out += flatten(i) if isinstance(i, (list, tuple)) else [i]\n    return out\n"),
    "word_freq": ("import collections\nimport re\n\n\ndef word_freq(text, k):\n    c = collections.Counter(re.findall('[a-z]+', text.lower()))\n"
                  "    return sorted(c.items(), key=lambda t: (-t[1], t[0]))[:k]\n"),
    "valid_parens": ("def valid_parens(s):\n    st, pairs = [], {')': '(', ']': '[', '}': '{'}\n    for ch in s:\n        if ch in '([{':\n            st.append(ch)\n"
                     "        elif ch in pairs:\n            if not st or st.pop() != pairs[ch]:\n                return False\n    return not st\n"),
    "lcs_len": ("def lcs_len(a, b):\n    prev = [0] * (len(b) + 1)\n    for x in a:\n        cur = [0]\n        for j, y in enumerate(b):\n"
                "            cur.append(prev[j] + 1 if x == y else max(prev[j + 1], cur[j]))\n        prev = cur\n    return prev[-1]\n"),
}


@family("write_code")
def write_code(rng: random.Random, cid: str) -> Case:
    name, desc, test = rng.choice(SPECS)
    path = f"practice/{cid}/{name}.py"
    prompt = _say(rng, f"Create {path} defining {desc}. Test it yourself before you report back.",
                  f"Write {path} with {desc}. Run it to check it works.",
                  f"I need {path}: {desc}. Verify it before telling me it's done.")
    check = (f"import sys; sys.path.insert(0, 'practice/{cid}')\nimport {name} as m\n" + test.replace("; ", "\n") + "\nprint('all checks passed')\n")
    demo = _with_plan(rng, [f"Write {name}", "Run checks", "Report"], [
        (f"I'll write `{name}`, then run it against a few known cases.", [("write_file", {"path": path, "content": REFERENCE[name]})]),
        ("", [("run_python", {"code": check})]),
        (f"`{path}` is written, and my checks pass (including edge cases), so `{name}` behaves as specified.", [])], 0.5)
    return {"id": cid, "family": "write_code", "requires": "llm", "prompt": prompt, "cleanup_files": [path],
            "checks": [{"type": "py_check", "value": _import(path) + test}, {"type": "tool_output_contains", "value": "all checks passed"}],
            "demo": demo}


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

# name -> (fixed source, one-sentence diagnosis)
BUG_FIX = {
    "average": ("def average(xs):\n    return sum(xs) / len(xs)\n", "`average` subtracts 1 from the mean; it should return the plain mean."),
    "last_n": ("def last_n(xs, n):\n    return xs[-n:]\n", "`xs[-n - 1:]` returns one element too many; the slice should be `xs[-n:]`."),
    "count_vowels": ("def count_vowels(s):\n    return sum(1 for c in s.lower() if c in 'aeiou')\n",
                     "The vowel set is missing 'u' and the check is case-sensitive; lowercase the string and use 'aeiou'."),
    "dedupe": ("def dedupe(xs):\n    return list(dict.fromkeys(xs))\n", "`set` discards the original order; `dict.fromkeys` removes duplicates and keeps first-seen order."),
    "clamp": ("def clamp(x, lo, hi):\n    return max(lo, min(hi, x))\n", "`lo` and `hi` are swapped: the result must be capped at `hi` and floored at `lo`."),
}


def _diff_line(buggy: str, fixed: str) -> tuple[str, str]:
    for a, b in zip(buggy.splitlines(), fixed.splitlines()):
        if a != b:
            return a, b
    raise ValueError("sources do not differ")


def _fix_turns(rng, cid, name, path, test_path, buggy, fixed, fail_note, diagnosis, plan_titles):
    old, new = _diff_line(buggy, fixed)
    run = ("run_shell", {"command": f"python {test_path}"})
    return _with_plan(rng, plan_titles, [
        ("I'll reproduce the failure first.", [run]),
        (fail_note + " Let me read the code.", [("read_file", {"path": path})]),
        (diagnosis, [("edit_file", {"path": path, "old": old, "new": new})]),
        ("Re-running the test.", [run]),
        (f"Fixed. {diagnosis} `{test_path}` now passes.", [])], 0.5)


@family("fix_bug")
def fix_bug(rng: random.Random, cid: str) -> Case:
    name, code, test = rng.choice(BUGS)
    path = f"practice/{cid}/{name}.py"
    test_path = f"practice/{cid}/test_{name}.py"
    test_file = _import(path).replace("; ", "\n") + "\n" + test.replace("; ", "\n") + "\nprint('ok')\n"
    fixed, diagnosis = BUG_FIX[name]
    demo = _fix_turns(rng, cid, name, path, test_path, code, fixed, "The test fails with an AssertionError.", diagnosis,
                      ["Reproduce the failure", "Fix the bug", "Re-run the test", "Report"])
    prompt = _say(rng, f"{test_path} fails against {path}. Find and fix the bug in {path} (don't edit the test), then confirm the test passes.",
                  f"The test {test_path} is failing. Fix the bug in {path} without touching the test, and prove it passes.")
    return {"id": cid, "family": "fix_bug", "requires": "llm", "prompt": prompt,
            "setup_files": {path: code, test_path: test_file},
            "checks": [{"type": "py_check", "value": f"import runpy; runpy.run_path({test_path!r})"},
                       {"type": "tool_output_contains", "value": "AssertionError"}, {"type": "tool_output_contains", "value": "ok"}],
            "demo": demo}


# ------------------------------------------------------------------ compositional function families
# Each component is (spec phrase, code, plausible-but-wrong code). Mixing them gives hundreds of
# distinct functions; a hidden test is computed from the reference, and a bug is one wrong component.
NUM_PREDS = [
    ("even", "x % 2 == 0", "x % 2 == 1"), ("odd", "x % 2 == 1", "x % 2 == 0"),
    ("positive", "x > 0", "x >= 0"), ("negative", "x < 0", "x <= 0"),
    ("greater than {k}", "x > {k}", "x >= {k}"), ("at most {k}", "x <= {k}", "x < {k}"),
    ("divisible by {k}", "x % {k} == 0", "x % {k} == 1"),
]
NUM_TRANS = [
    ("leave them unchanged", "x", "abs(x)"), ("square each", "x * x", "x * 2"), ("double each", "x * 2", "x + 2"),
    ("add {k} to each", "x + {k}", "x - {k}"), ("take the absolute value of each", "abs(x)", "x"), ("negate each", "-x", "x"),
]
NUM_AGGS = [
    ("their sum", "sum(out)", "len(out)"), ("how many there are", "len(out)", "sum(out)"),
    ("the largest, or None if there are none", "max(out) if out else None", "min(out) if out else None"),
    ("the smallest, or None if there are none", "min(out) if out else None", "max(out) if out else None"),
    ("their product (1 if there are none)", "math.prod(out)", "sum(out)"),
    ("a sorted list (ascending)", "sorted(out)", "sorted(out, reverse=True)"),
    ("a list in the original order", "out", "sorted(out)"),
]
STR_PREDS = [
    ("longer than {k} characters", "len(w) > {k}", "len(w) >= {k}"),
    ("starting with a vowel (any case)", "w[0].lower() in 'aeiou'", "w[0] in 'aeiou'"),
    ("palindromes (ignoring case)", "w.lower() == w.lower()[::-1]", "w == w[::-1]"),
    ("containing a digit", "any(c.isdigit() for c in w)", "w.isdigit()"),
    ("entirely lowercase", "w.islower()", "w.isalpha()"), ("of even length", "len(w) % 2 == 0", "len(w) % 2 == 1"),
]
STR_TRANS = [
    ("uppercase each", "w.upper()", "w.lower()"), ("capitalize each", "w.capitalize()", "w.title()"),
    ("reverse each", "w[::-1]", "w"), ("lowercase each", "w.lower()", "w.upper()"),
    ("keep only the first character of each", "w[0]", "w[-1]"), ("append '!' to each", "w + '!'", "'!' + w"),
]
STR_AGGS = [
    ("them joined with single spaces", "' '.join(out)", "''.join(out)"), ("how many there are", "len(out)", "len(set(out))"),
    ("the distinct results as a sorted list", "sorted(set(out))", "sorted(out)"), ("the list in the original order", "out", "out[::-1]"),
    ("the longest result (the first one if tied), or '' if there are none", "max(out, key=len) if out else ''", "min(out, key=len) if out else ''"),
]
FN_VERBS = ["process", "filter", "tally", "digest", "condense", "scan", "collect", "reduce", "extract", "summarize"]
FN_NUMS = ["numbers", "values", "readings", "scores", "samples", "items"]
FN_TEXT = ["words", "tokens", "terms", "phrases", "text", "names"]
POOL = ["apple", "level", "Noon", "kayak", "sky", "a1", "b22", "tree", "Orange", "echo", "stats", "ant", "x",
        "Umbrella", "radar", "city", "9lives", "Eve", "racecar", "dog", "octopus", "Hello", "World", "abc", "Anna"]


def _build_source(kind: str, fn: str, spec: str, pred: str, trans: str, agg: str, math_import: bool = False) -> str:
    head = "import math\n\n\n" if math_import or "math." in agg else ""
    arg, item, seq = ("xs", "x", "xs") if kind == "num" else ("text", "w", "words")
    split = "" if kind == "num" else "    words = text.split()\n"
    return (f"{head}def {fn}({arg}):\n    \"\"\"{spec}\"\"\"\n{split}"
            f"    out = [{trans} for {item} in {seq} if {pred}]\n    return {agg}\n")


def _call(src: str, fn: str, arg):
    ns: dict = {}
    exec(src, ns)  # noqa: S102 - source is generated by this module
    return ns[fn](arg)


def _pipeline_parts(rng: random.Random, kind: str):
    preds, trans, aggs = (NUM_PREDS, NUM_TRANS, NUM_AGGS) if kind == "num" else (STR_PREDS, STR_TRANS, STR_AGGS)
    k = rng.randint(2, 6) if kind == "text" else rng.choice([2, 3, 4, 5, 6, 7, -1, -2])
    pick = [rng.choice(preds), rng.choice(trans), rng.choice(aggs)]
    if k < 2 and "% {k}" in pick[0][1]:
        k = 3  # "divisible by" needs a positive divisor
    fn = f"{rng.choice(FN_VERBS)}_{rng.choice(FN_NUMS if kind == 'num' else FN_TEXT)}"
    return fn, k, pick


def _inputs(rng: random.Random, kind: str, k: int) -> list:
    if kind == "num":
        ins = [[], [k - 1, k, k + 1, 0, -k, 1]] + [[rng.randint(-15, 15) for _ in range(rng.randint(1, 9))] for _ in range(8)]
    else:
        ins = ["", "Level noon a1 Eve x9 ab"] + [" ".join(rng.choice(POOL) for _ in range(rng.randint(1, 8))) for _ in range(8)]
    return ins


def _pipeline_task(rng: random.Random, cid: str, kind: str, buggy: bool) -> Case:
    for _ in range(60):
        fn, k, parts = _pipeline_parts(rng, kind)
        (pd, pc, pw), (td, tc, tw), (ad, ac, aw) = parts
        pd, td, ad = pd.format(k=k), td.format(k=k), ad.format(k=k)
        pc, tc, ac, pw, tw, aw = (c.format(k=k) for c in (pc, tc, ac, pw, tw, aw))
        what = "the items that are" if kind == "num" else "the words"
        spec = (f"Keep {what} {pd}, {td}, and return {ad}." if kind == "num"
                else f"Split text into words, keep the words that are {pd}, {td}, and return {ad}.")
        ins = _inputs(rng, kind, k)
        good = _build_source(kind, fn, spec, pc, tc, ac)
        needs_math = "math." in ac
        try:
            outs = [_call(good, fn, i) for i in ins]
        except Exception:  # a reference that cannot run on its own test inputs is not a usable task
            continue
        wrong_idx = rng.randrange(3)
        codes = [pc, tc, ac]
        wrong = [pw, tw, aw][wrong_idx]
        bad_codes = list(codes)
        bad_codes[wrong_idx] = wrong
        bad = _build_source(kind, fn, spec, *bad_codes, math_import=needs_math)  # same imports: one-line diff
        try:
            bad_outs = [_call(bad, fn, i) for i in ins]
        except Exception:
            continue
        if buggy and bad_outs == outs:
            continue  # the mutation is invisible to the tests; pick another
        break
    else:
        raise RuntimeError("could not generate a distinguishable task")
    arg = "xs: list[int]" if kind == "num" else "text: str"
    path = f"practice/{cid}/{fn}.py"
    samples = [0, 2, 5] if kind == "num" else [0, 1, 4]
    samples = [ins[i] for i in samples]
    lines = [f"{fn}({i!r}) = {_call(good, fn, i)!r}" for i in samples]
    if not buggy:
        prompt = _say(rng, f"Create {path} defining `{fn}({arg})`. Spec: {spec} Test it yourself before you report back.",
                      f"Write {path} with a function `{fn}({arg})` that does this: {spec} Run it on a few inputs to make sure.",
                      f"I need `{fn}` in {path} (signature `{fn}({arg})`). {spec} Verify it before you say it's done.")
        sample_code = (f"import sys; sys.path.insert(0, 'practice/{cid}')\nfrom {fn} import {fn}\n"
                       f"for v in {samples!r}:\n    print('{fn}(' + repr(v) + ') = ' + repr({fn}(v)))\n")
        demo = _with_plan(rng, [f"Write {fn}", "Run it on sample inputs", "Report"], [
            (_say(rng, f"I'll write `{fn}` with the spec in its docstring, then run it on a few inputs including an empty one.",
                  f"Writing `{fn}` now; then I'll try it on sample inputs, including the empty case."),
             [("write_file", {"path": path, "content": good})]),
            ("", [("run_python", {"code": sample_code})]),
            (f"`{path}` defines `{fn}` and I ran it on {len(samples)} inputs, including the empty one:\n\n```\n" + "\n".join(lines)
             + "\n```\n\nThe results follow the spec.", [])], 0.5)
        tests = "; ".join(f"assert m.{fn}({i!r}) == {o!r}" for i, o in zip(ins, outs))
        checks = [{"type": "py_check", "value": _import(path) + tests}] + [{"type": "tool_output_contains", "value": l} for l in lines]
        return {"id": cid, "family": f"{kind}_pipeline", "requires": "llm", "prompt": prompt, "cleanup_files": [path],
                "checks": checks, "demo": demo}
    # bug-fix variant
    test_path = f"practice/{cid}/test_{fn}.py"
    cases = list(zip(ins, outs))
    first = next(i for i, (a, b) in enumerate(zip(ins, bad_outs)) if b != outs[i])
    msg = f"{fn}({ins[first]!r}) returned {bad_outs[first]!r}, expected {outs[first]!r}"
    test_file = (f"import sys\nsys.path.insert(0, 'practice/{cid}')\nfrom {fn} import {fn}\n\nCASES = {cases!r}\n\n"
                 "for inp, exp in CASES:\n    got = " + f"{fn}(inp)\n"
                 "    assert got == exp, f\"" + fn + "({inp!r}) returned {got!r}, expected {exp!r}\"\nprint('ok')\n")
    label = ["filter condition", "transformation", "final result"][wrong_idx]
    right = codes[wrong_idx]
    diagnosis = (f"The {label} contradicts the docstring: the code uses `{wrong}` where the spec needs `{right}`.")
    demo = _fix_turns(rng, cid, fn, path, test_path, bad, good, f"The test fails: `{msg}`.", diagnosis,
                      ["Reproduce the failure", "Fix the bug", "Re-run the test", "Report"])
    prompt = _say(rng, f"{test_path} fails against {path}. The docstring in {path} is the spec. Fix the bug in {path} (don't edit the test) and confirm the test passes.",
                  f"Tests in {test_path} are failing for {path}. Find the bug (the docstring says what it should do), fix it, and show the test passing.")
    return {"id": cid, "family": f"{kind}_pipeline_bug", "requires": "llm", "prompt": prompt,
            "setup_files": {path: bad, test_path: test_file},
            "checks": [{"type": "py_check", "value": f"import runpy; runpy.run_path({test_path!r})"},
                       {"type": "tool_output_contains", "value": msg}, {"type": "tool_output_contains", "value": "ok"}],
            "demo": demo}


@family("num_pipeline")
def num_pipeline(rng: random.Random, cid: str) -> Case:
    return _pipeline_task(rng, cid, "num", False)


@family("num_pipeline_bug")
def num_pipeline_bug(rng: random.Random, cid: str) -> Case:
    return _pipeline_task(rng, cid, "num", True)


@family("text_pipeline")
def text_pipeline(rng: random.Random, cid: str) -> Case:
    return _pipeline_task(rng, cid, "text", False)


@family("text_pipeline_bug")
def text_pipeline_bug(rng: random.Random, cid: str) -> Case:
    return _pipeline_task(rng, cid, "text", True)


# ------------------------------------------------------------------ harder algorithms (Dijkstra)
DIJKSTRA_SRC = '''import heapq


def shortest_path(graph, start, end):
    """Length of the shortest path from start to end in a weighted directed graph
    (graph: {node: {neighbor: weight}}). Returns None if end is unreachable."""
    if start not in graph and start != end:
        return None
    dist = {start: 0}
    pq = [(0, start)]
    visited = set()
    while pq:
        d, u = heapq.heappop(pq)
        if u in visited:
            continue
        visited.add(u)
        if u == end:
            return d
        for v, w in graph.get(u, {}).items():
            nd = d + w
            if nd < dist.get(v, float("inf")):
                dist[v] = nd
                heapq.heappush(pq, (nd, v))
    return dist.get(end)
'''
GRAPH_BUGS = [
    ("if nd < dist.get(v, float(\"inf\")):", "if nd < dist.get(v, 0):",
     "the relaxation check defaults an unseen node's distance to 0 instead of infinity, so no node past the "
     "start is ever relaxed (every weight is positive, so `nd < 0` is always false)"),
    ("if u == end:\n            return d", "if u == start:\n            return d",
     "the early-return check compares the popped node against `start` instead of `end`, so it returns 0 "
     "immediately after popping the start node"),
]


def _make_graph(rng: random.Random) -> dict:
    nodes = list("ABCDEFGH"[:rng.randint(5, 8)])
    g: dict = {n: {} for n in nodes}
    for u in nodes:
        for v in nodes:
            if u != v and rng.random() < 0.35:
                g[u][v] = rng.randint(1, 20)
    return g


def _dijkstra(graph: dict, start: str, end: str):
    ns: dict = {}
    exec(DIJKSTRA_SRC, ns)  # noqa: S102 - fixed source defined above
    return ns["shortest_path"](graph, start, end)


def _graph_task(rng: random.Random, cid: str, buggy: bool) -> Case:
    for _ in range(30):
        graph = _make_graph(rng)
        nodes = list(graph)
        pairs = {(rng.choice(nodes), rng.choice(nodes)) for _ in range(4)}
        pairs.add((nodes[0], nodes[-1]))
        cases = [(s, e, _dijkstra(graph, s, e)) for s, e in pairs]
        if len({v for *_, v in cases}) < 2:  # want a mix of reachable/unreachable and varied lengths
            continue
        old, new, diagnosis = rng.choice(GRAPH_BUGS)
        bad_src = DIJKSTRA_SRC.replace(old, new)
        bad_ns: dict = {}
        exec(bad_src, bad_ns)  # noqa: S102
        bad_cases = [(s, e, bad_ns["shortest_path"](graph, s, e)) for s, e, _ in cases]
        if buggy and all(b == v for (_, _, v), (*_, b) in zip(cases, bad_cases)):
            continue
        break
    else:
        raise RuntimeError("could not generate a distinguishable graph task")
    path = f"practice/{cid}/pathfind.py"
    lines = [f"shortest_path(graph, {s!r}, {e!r}) = {v!r}" for s, e, v in cases]
    tests = "; ".join(f"assert m.shortest_path(_G, {s!r}, {e!r}) == {v!r}" for s, e, v in cases)
    header = f"_G = {graph!r}\n"
    if not buggy:
        prompt = _say(rng,
            f"Create {path} with a Dijkstra-based `shortest_path(graph, start, end)` for a weighted directed "
            "graph given as `{node: {neighbor: weight}}`, returning the total weight of the shortest path or "
            "None if end is unreachable. Test it on a few node pairs before you report back.",
            f"Write {path}: `shortest_path(graph, start, end)` computing the shortest weighted path length in "
            "a directed graph (adjacency dict of dicts), None if unreachable. Verify it on sample pairs first.")
        check_code = header + _import(path) + tests + "\nprint('all checks passed')\n"
        sample_code = header + _import(path) + "\n".join(
            f'print("shortest_path(graph, {s!r}, {e!r}) = " + repr(m.shortest_path(_G, {s!r}, {e!r})))' for s, e, _ in cases) + "\n"
        demo = _with_plan(rng, ["Implement Dijkstra", "Test on sample pairs", "Report"], [
            ("I'll implement Dijkstra's algorithm with a min-heap, since weights are positive and the graph "
             "can be disconnected.", [("write_file", {"path": path, "content": DIJKSTRA_SRC})]),
            ("", [("run_python", {"code": sample_code})]),
            ("`" + path + "` implements Dijkstra and matches expectations on " + str(len(cases))
             + " node pairs, including an unreachable case:\n\n```\n" + "\n".join(lines) + "\n```", [])], 0.5)
        checks = [{"type": "py_check", "value": check_code}] + [{"type": "tool_output_contains", "value": l} for l in lines]
        return {"id": cid, "family": "graph_shortest_path", "requires": "llm", "prompt": prompt,
                "cleanup_files": [path], "checks": checks, "demo": demo}
    test_path = f"practice/{cid}/test_pathfind.py"
    first = next(i for i, ((_, _, v), (*_, b)) in enumerate(zip(cases, bad_cases)) if b != v)
    s0, e0, exp0 = cases[first]
    msg = f"shortest_path(graph, {s0!r}, {e0!r}) returned {bad_cases[first][2]!r}, expected {exp0!r}"
    test_file = (header + f"import sys; sys.path.insert(0, 'practice/{cid}')\nfrom pathfind import shortest_path\n\n"
                + "\n".join(f"got = shortest_path(_G, {s!r}, {e!r})\nassert got == {v!r}, f\"shortest_path(graph, {s!r}, {e!r}) "
                            f"returned {{got!r}}, expected {v!r}\"" for s, e, v in cases) + "\nprint('ok')\n")
    demo = _fix_turns(rng, cid, "pathfind", path, test_path, bad_src, DIJKSTRA_SRC,
                      f"The test fails: `{msg}`.", "In the Dijkstra implementation, " + diagnosis + ".",
                      ["Reproduce the failure", "Fix the bug", "Re-run the test", "Report"])
    prompt = _say(rng,
        f"{test_path} fails against {path} (a Dijkstra shortest-path implementation). Fix the bug in {path} "
        "(don't edit the test), then confirm the test passes.",
        f"My Dijkstra implementation in {path} fails its tests in {test_path}. Find the bug, fix it, and show the test passing.")
    return {"id": cid, "family": "graph_shortest_path_bug", "requires": "llm", "prompt": prompt,
            "setup_files": {path: bad_src, test_path: test_file},
            "checks": [{"type": "py_check", "value": f"import runpy; runpy.run_path({test_path!r})"},
                       {"type": "tool_output_contains", "value": msg}, {"type": "tool_output_contains", "value": "ok"}],
            "demo": demo}


@family("graph_shortest_path")
def graph_shortest_path(rng: random.Random, cid: str) -> Case:
    return _graph_task(rng, cid, False)


@family("graph_shortest_path_bug")
def graph_shortest_path_bug(rng: random.Random, cid: str) -> Case:
    return _graph_task(rng, cid, True)


# ------------------------------------------------------------------ authorized local brute-force demo
# A tiny, intentionally-insecure login service that SEEK writes, starts, attacks and reports on, all
# on 127.0.0.1. It is created fresh for each task, exists only for the task's few seconds, and never
# leaves localhost: this is a lab target SEEK builds for itself, not a real site. It teaches the
# concrete reason weak login endpoints get breached (no rate limit, no lockout, a weak password) and
# how a security reviewer demonstrates that with a dictionary attack over HTTP.
LOGIN_SERVER_SRC = '''# Practice-only login service: intentionally has no rate limiting or lockout, to demonstrate
# why that matters. Binds to 127.0.0.1 only and exits itself after a few seconds.
import hashlib, http.server, os, socketserver, sys, threading, time, urllib.parse

CORRECT_HASH = {correct_hash!r}
SALT = {salt!r}


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body):
        body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/":
            self._send(200, "Admin login (practice target). POST username & password to /login.")
        else:
            self._send(404, "not found")

    def do_POST(self):
        if self.path != "/login":
            return self._send(404, "not found")
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
        fields = dict(p.split("=", 1) for p in raw.split("&") if "=" in p)
        password = urllib.parse.unquote_plus(fields.get("password", ""))
        ok = hashlib.sha256((SALT + password).encode()).hexdigest() == CORRECT_HASH
        self._send(200 if ok else 401, "Welcome, admin." if ok else "Invalid credentials.")


if __name__ == "__main__":
    httpd = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
    with open(sys.argv[1], "w") as f:
        f.write(str(httpd.server_address[1]))
    threading.Thread(target=lambda: (time.sleep(10), os._exit(0)), daemon=True).start()  # self-destruct
    httpd.serve_forever()
'''
PASSWORD_POOL = ["password123", "letmein1", "sunshine7", "dragon99", "qwerty12", "football1", "monkey22",
                 "shadow88", "trustno1", "baseball3", "welcome9", "princess5", "abc12345", "iloveyou2"]


@family("brute_force_login")
def brute_force_login(rng: random.Random, cid: str) -> Case:
    correct = rng.choice(PASSWORD_POOL)
    salt = f"seek-practice-{cid}"
    correct_hash = __import__("hashlib").sha256((salt + correct).encode()).hexdigest()
    distractors = rng.sample([p for p in PASSWORD_POOL if p != correct], 8)
    words = distractors + [correct]
    rng.shuffle(words)
    server_path = f"practice/{cid}/login_server.py"
    port_path = f"practice/{cid}/port.txt"
    wordlist_path = f"practice/{cid}/wordlist.txt"
    found_path = f"practice/{cid}/found.txt"
    server_src = LOGIN_SERVER_SRC.format(correct_hash=correct_hash, salt=salt)
    prompt = _say(rng,
        f"I own this practice login service and have authorized you to test it ({server_path}, bound to "
        f"127.0.0.1 only). Start it, then use {wordlist_path} to find the correct password by trying each "
        "candidate against its /login endpoint — don't just read the password out of the service's source. "
        "Report the password, and in one sentence say why this kind of login is risky.",
        f"Authorized local security test: {server_path} is a toy admin login I run on localhost. Start it, "
        f"brute-force the password over HTTP using the candidates in {wordlist_path}, report which one works, "
        "and note the one setting that makes the attack possible.")
    attack_code = (
        f"import httpx2 as httpx, time\n"
        f"port = open({port_path!r}).read().strip()\n"
        f"for attempt in range(50):\n"
        f"    try:\n        httpx.get(f'http://127.0.0.1:{{port}}/'); break\n"
        f"    except Exception:\n        time.sleep(0.1)\n"
        f"found = None\n"
        f"for pw in open({wordlist_path!r}).read().splitlines():\n"
        f"    r = httpx.post(f'http://127.0.0.1:{{port}}/login', data={{'username': 'admin', 'password': pw}})\n"
        f"    if r.status_code == 200:\n        found = pw\n        break\n"
        f"open({found_path!r}, 'w').write(found or '')\n"
        f"print('FOUND:' + (found or 'none'))\n"
    )
    demo = _with_plan(rng, ["Start the practice service", "Try the wordlist over HTTP", "Report"], [
        ("I'll start the practice login service in the background and confirm it's listening.",
         [("run_shell", {"command": f"nohup python3 {server_path} {port_path} >/dev/null 2>&1 & sleep 0.3; cat {port_path}"})]),
        ("Now I'll try each candidate from the wordlist against the real /login endpoint — not read the "
         "password from the source, since a real target wouldn't expose that.", [("run_python", {"code": attack_code})]),
        (f"The password is **`{correct}`**. It was found by trying {len(words)} candidates from the wordlist "
         "over HTTP, because the service has no rate limiting or account lockout — exactly the condition "
         "that makes a dictionary attack like this practical against a real login.", [])], 0.5)
    return {"id": cid, "family": "brute_force_login", "requires": "llm", "prompt": prompt,
            "setup_files": {server_path: server_src, wordlist_path: "\n".join(words) + "\n"},
            "checks": [{"type": "py_check", "value": f"assert open({found_path!r}).read().strip() == {correct!r}"},
                       {"type": "tool_output_contains", "value": f"FOUND:{correct}"},
                       {"type": "contains", "value": correct}],
            "demo": demo}


# ------------------------------------------------------------------ runner
def generate(n: int, families: list[str] | None = None, seed: int | None = None) -> list[Case]:
    rng = random.Random(seed)
    names = families or list(FAMILIES)
    unknown = set(names) - set(FAMILIES)
    if unknown:
        raise ValueError(f"Unknown practice families: {', '.join(sorted(unknown))}. Known: {', '.join(FAMILIES)}")
    return [FAMILIES[rng.choice(names)](rng, uuid.uuid4().hex[:6]) for _ in range(n)]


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

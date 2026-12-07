"""Self-practice: generated tasks must be gradeable, and graders must accept right and reject wrong work."""
import random
import re

from seek.config import WORKSPACE_DIR
from seek.evals.runner import _has_number, _py_check
from seek.learning import practice as P

REFERENCE = {
    "is_prime": "def is_prime(n):\n    return n > 1 and all(n % d for d in range(2, int(n**.5) + 1))\n",
    "to_roman": ("def to_roman(n):\n    out = ''\n    for v, s in [(1000,'M'),(900,'CM'),(500,'D'),(400,'CD'),(100,'C'),(90,'XC'),(50,'L'),"
                 "(40,'XL'),(10,'X'),(9,'IX'),(5,'V'),(4,'IV'),(1,'I')]:\n        while n >= v:\n            out += s; n -= v\n    return out\n"),
    "rle": "import itertools\ndef rle(s):\n    return ''.join(f'{k}{len(list(g))}' for k, g in itertools.groupby(s))\n",
    "merge_intervals": ("def merge_intervals(xs):\n    out = []\n    for a, b in sorted(xs):\n        if out and a <= out[-1][1]:\n"
                        "            out[-1][1] = max(out[-1][1], b)\n        else:\n            out.append([a, b])\n    return out\n"),
    "flatten": ("def flatten(x):\n    out = []\n    for i in x:\n        out += flatten(i) if isinstance(i, (list, tuple)) else [i]\n    return out\n"),
    "word_freq": ("import re, collections\ndef word_freq(text, k):\n    c = collections.Counter(re.findall('[a-z]+', text.lower()))\n"
                  "    return sorted(c.items(), key=lambda t: (-t[1], t[0]))[:k]\n"),
    "valid_parens": ("def valid_parens(s):\n    st, pairs = [], {')': '(', ']': '[', '}': '{'}\n    for ch in s:\n        if ch in '([{': st.append(ch)\n"
                     "        elif ch in pairs:\n            if not st or st.pop() != pairs[ch]: return False\n    return not st\n"),
    "lcs_len": ("def lcs_len(a, b):\n    prev = [0] * (len(b) + 1)\n    for x in a:\n        cur = [0]\n        for j, y in enumerate(b):\n"
                "            cur.append(prev[j] + 1 if x == y else max(prev[j + 1], cur[j]))\n        prev = cur\n    return prev[-1]\n"),
}
FIXES = {"average": "def average(xs):\n    return sum(xs) / len(xs)\n", "last_n": "def last_n(xs, n):\n    return xs[-n:]\n",
         "count_vowels": "def count_vowels(s):\n    return sum(1 for c in s.lower() if c in 'aeiou')\n",
         "dedupe": "def dedupe(xs):\n    return list(dict.fromkeys(xs))\n",
         "clamp": "def clamp(x, lo, hi):\n    return max(lo, min(hi, x))\n"}


def _setup(case):
    for rel, content in case.get("setup_files", {}).items():
        p = WORKSPACE_DIR / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)


def _checks_pass(case, answer=""):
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
            raise AssertionError(typ)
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
        name = re.search(r"practice/\S+/(\w+)\.py\. Find", case["prompt"]).group(1)
        if name in seen:
            continue
        seen.add(name)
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

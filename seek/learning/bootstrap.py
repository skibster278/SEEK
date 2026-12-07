"""Bootstrap trajectories: reference solutions replayed through SEEK's real agent loop.

No language model is involved. Each practice task carries a known-good solution (a script of
agent turns); the scripted backend plays it back while the real loop executes the real tools, so
every tool result in the transcript is genuine. A trajectory is kept only if the task's own checks
pass, then it is rated 👍 and becomes training data like any other.

What this is good for: teaching a small open model SEEK's tool-call format and working habits
(plan, write, run, read the failure, make a minimal fix, re-run, report only what was verified).
What it is not: reasoning. The solutions are templated, so the model learns the habits, not how to
solve problems it has never seen. Real problem solving comes from `seek practice` with a real model.
The data is labelled "Scripted reference solutions", so it is never confused with model output.
"""
from __future__ import annotations

import shutil
import time
from collections import Counter

from ..agent.tasks import tasks
from ..config import WORKSPACE_DIR
from ..models.scripted_backend import ScriptedBackend
from .practice import generate


async def bootstrap(n: int = 500, families: list[str] | None = None, seed: int | None = None, log=print,
                    progress_every: int = 100) -> dict:
    from ..evals.runner import run_case
    from ..machines.manager import machines

    machines.seed_defaults()
    stats: Counter = Counter()
    bad: list[str] = []
    t0 = time.time()
    for i, case in enumerate(generate(n, families, seed), 1):
        fam = case["family"]
        res = await run_case({**case, "keep_task": True, "timeout": 120}, ScriptedBackend(case["demo"]), "[practice]")
        stats[fam + ":attempts"] += 1
        if res["passed"]:
            stats[fam + ":kept"] += 1
            tasks.rate(res["task_id"], 1)
        else:  # a failing reference solution is a bug in the generator, never training data
            bad.append(f"{fam}: {case['prompt'][:80]} -> {[c['check'] for c in res['checks'] if not c['ok']] or res.get('error')}")
            await tasks.delete(res["task_id"])
        shutil.rmtree(WORKSPACE_DIR / "practice" / case["id"], ignore_errors=True)
        if progress_every and i % progress_every == 0:
            log(f"  {i}/{n}  kept {sum(v for k, v in stats.items() if k.endswith(':kept'))}  ({time.time() - t0:.0f}s)")
    fams = sorted({k.split(":")[0] for k in stats})
    return {"requested": n, "kept": sum(stats[f + ":kept"] for f in fams), "rejected": bad, "seconds": round(time.time() - t0, 1),
            "families": {f: {"attempts": stats[f + ":attempts"], "kept": stats[f + ":kept"]} for f in fams}}

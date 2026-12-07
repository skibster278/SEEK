"""Turn `python -m seek export` output into train/validation files for supervised fine-tuning.

    python -m seek export data/export.jsonl --min-rating 1
    python training/prepare_dataset.py data/export.jsonl --out training/data --exclude-source Claude

Output rows use the common chat-with-tools format accepted by Hugging Face chat templates and
TRL's SFTTrainer: {"messages": [...], "tools": [...]}. Assistant tool calls are
{"type": "function", "function": {"name", "arguments"}}; tool results use role "tool".

--exclude-source drops trajectories whose assistant turns came from a backend whose terms you
can't train on (substring match on the recorded backend label). See docs/TRAINING.md.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path


def convert(rec: dict) -> dict:
    msgs = []
    for m in rec["chat"]:
        out = {"role": m["role"], "content": m.get("content", "")}
        if m.get("tool_calls"):
            out["tool_calls"] = [{"type": "function", "function": {"name": c["function"]["name"],
                                                                   "arguments": c["function"].get("arguments", {})}}
                                 for c in m["tool_calls"]]
        if m["role"] == "tool" and m.get("tool_name"):
            out["name"] = m["tool_name"]
        msgs.append(out)
    tools = [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                               "parameters": t["input_schema"]}} for t in rec["tools"]]
    return {"messages": msgs, "tools": tools}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("export")
    ap.add_argument("--out", default="training/data")
    ap.add_argument("--min-rating", type=int, default=1)
    ap.add_argument("--exclude-source", action="append", default=[])
    ap.add_argument("--val-fraction", type=float, default=0.1)
    a = ap.parse_args()
    seen, train, val, skipped = set(), [], [], 0
    for line in Path(a.export).read_text().splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        if rec.get("rating", 0) < a.min_rating or any(s.lower() in (rec.get("source") or "").lower() for s in a.exclude_source):
            skipped += 1
            continue
        row = convert(rec)
        if not any(m["role"] == "assistant" for m in row["messages"]):
            skipped += 1
            continue
        first_user = next((m["content"] for m in row["messages"] if m["role"] == "user"), "")
        key = hashlib.sha256(first_user.split("</context>")[-1].strip().lower().encode()).hexdigest()
        if key in seen:  # de-duplicate repeated prompts
            skipped += 1
            continue
        seen.add(key)
        (val if int(key[:8], 16) / 0xFFFFFFFF < a.val_fraction else train).append(row)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    for name, rows in (("train", train), ("val", val)):
        (out / f"{name}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    print(f"train {len(train)} · val {len(val)} · skipped {skipped} → {out}/")


if __name__ == "__main__":
    main()

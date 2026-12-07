"""Workspace file tools. Paths are confined to SEEK's workspace directory."""
from __future__ import annotations

import base64
import csv
import io
import json
from pathlib import Path

from ..config import WORKSPACE_DIR
from .base import ToolContext, ToolResult, tool

IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp"}


def resolve(path: str) -> Path:
    p = (WORKSPACE_DIR / path.lstrip("/")).resolve() if not Path(path).is_absolute() else Path(path).resolve()
    if not p.is_relative_to(WORKSPACE_DIR.resolve()):
        raise ValueError(f"'{path}' is outside the workspace ({WORKSPACE_DIR}). Use run_shell for other locations.")
    return p


@tool(
    "list_files",
    "List files in the workspace (or a sub-directory of it). User uploads land in uploads/.",
    {"properties": {"path": {"type": "string"}}},
    category="files",
)
async def list_files(ctx: ToolContext, path: str = ".") -> ToolResult:
    try:
        root = resolve(path)
    except ValueError as e:
        return ToolResult(str(e), is_error=True)
    if not root.exists():
        return ToolResult(f"{path} does not exist.", is_error=True)
    lines = []
    for p in sorted(root.rglob("*")):
        if ".seek_exec" in p.parts or p.is_dir():
            continue
        lines.append(f"{p.relative_to(WORKSPACE_DIR)}  ({p.stat().st_size:,} bytes)")
        if len(lines) >= 300:
            lines.append("... (truncated)")
            break
    return ToolResult("\n".join(lines) or "(empty)")


def _describe_table(rows: list[list[str]]) -> str:
    if not rows:
        return "(empty table)"
    header, body = rows[0], rows[1:]
    out = [f"{len(body)} rows x {len(header)} columns"]
    for i, col in enumerate(header):
        vals = [r[i] for r in body if i < len(r) and r[i] != ""]
        nums = []
        for v in vals:
            try:
                nums.append(float(v.replace(",", "")))
            except ValueError:
                pass
        if vals and len(nums) >= 0.9 * len(vals):
            out.append(f"- {col}: numeric, min {min(nums):g}, max {max(nums):g}, mean {sum(nums)/len(nums):.4g}, missing {len(body)-len(vals)}")
        else:
            uniq = len(set(vals))
            out.append(f"- {col}: text, {uniq} unique, e.g. {', '.join(list(dict.fromkeys(vals))[:3])}")
    return "\n".join(out)


@tool(
    "read_file",
    """Read a workspace file. Text files return their contents (use offset/limit in lines for
large files); CSV/TSV files also get a column profile; images are returned so you can see them.""",
    {
        "properties": {"path": {"type": "string"}, "offset": {"type": "integer"}, "limit": {"type": "integer"}},
        "required": ["path"],
    },
    category="files",
    summarize=lambda a: f"read: {a.get('path')}",
)
async def read_file(ctx: ToolContext, path: str, offset: int = 0, limit: int = 400) -> ToolResult:
    try:
        p = resolve(path)
    except ValueError as e:
        return ToolResult(str(e), is_error=True)
    if not p.is_file():
        return ToolResult(f"{path} not found.", is_error=True)
    ext = p.suffix.lower()
    if ext in IMAGE_TYPES:
        data = base64.standard_b64encode(p.read_bytes()).decode()
        return ToolResult([
            {"type": "image", "source": {"type": "base64", "media_type": IMAGE_TYPES[ext], "data": data}},
            {"type": "text", "text": f"{path} ({p.stat().st_size:,} bytes)"},
        ])
    raw = p.read_bytes()
    if b"\x00" in raw[:4096]:
        return ToolResult(f"{path} is binary ({len(raw):,} bytes). Use run_python to inspect it.")
    text = raw.decode(errors="replace")
    prefix = ""
    if ext in (".csv", ".tsv"):
        rows = list(csv.reader(io.StringIO(text), delimiter="\t" if ext == ".tsv" else ","))
        prefix = "PROFILE\n" + _describe_table(rows) + "\n\nCONTENT\n"
    elif ext == ".json":
        try:
            obj = json.loads(text)
            prefix = f"JSON top-level type: {type(obj).__name__}" + (f", {len(obj)} items" if hasattr(obj, '__len__') else "") + "\n\n"
        except Exception:
            pass
    lines = text.splitlines()
    chunk = lines[offset: offset + limit]
    more = len(lines) - offset - len(chunk)
    body = "\n".join(f"{i + offset + 1:>5}  {l}" for i, l in enumerate(chunk))
    return ToolResult(prefix + body + (f"\n[... {more} more lines; offset={offset + len(chunk)}]" if more > 0 else ""))


@tool(
    "write_file",
    "Create or overwrite a workspace file with the given text (reports, code, data, documents).",
    {"properties": {"path": {"type": "string"}, "content": {"type": "string"}}, "required": ["path", "content"]},
    category="files",
    summarize=lambda a: f"write: {a.get('path')} ({len(a.get('content', ''))} chars)",
)
async def write_file(ctx: ToolContext, path: str, content: str) -> ToolResult:
    try:
        p = resolve(path)
    except ValueError as e:
        return ToolResult(str(e), is_error=True)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content)
    ctx.emit("files", paths=[str(p.relative_to(WORKSPACE_DIR))])
    return ToolResult(f"Wrote {len(content):,} chars to {p.relative_to(WORKSPACE_DIR)}.")


@tool(
    "edit_file",
    "Replace an exact, unique snippet in a workspace file with new text.",
    {
        "properties": {"path": {"type": "string"}, "old": {"type": "string"}, "new": {"type": "string"}},
        "required": ["path", "old", "new"],
    },
    category="files",
    summarize=lambda a: f"edit: {a.get('path')}",
)
async def edit_file(ctx: ToolContext, path: str, old: str, new: str) -> ToolResult:
    try:
        p = resolve(path)
    except ValueError as e:
        return ToolResult(str(e), is_error=True)
    if not p.is_file():
        return ToolResult(f"{path} not found.", is_error=True)
    text = p.read_text()
    n = text.count(old)
    if n != 1:
        return ToolResult(f"'old' must occur exactly once; found {n} occurrences.", is_error=True)
    p.write_text(text.replace(old, new))
    return ToolResult(f"Edited {path}.")

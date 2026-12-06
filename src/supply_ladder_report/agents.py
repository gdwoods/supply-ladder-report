"""The two model passes, run as plain Anthropic API tool-use loops (no Claude Code needed).

extract: Haiku reads passages.md and the filing texts and writes ledger.json (instructions: prompts/LEDGER.md).
verify:  Sonnet resolves the checklist in verify.md and fixes ledger.json in place (prompts/VERIFY.md).

Both agents are sandboxed to one ticker's ladder folder. They can read and search files, validate the ledger, and
write only ledger.json.
"""

from __future__ import annotations

import json
import re
from importlib import resources
from pathlib import Path

from . import config
from .ledger import check_file

MAX_TURNS = 120
OUT_CAP = 30_000          # characters returned to the model per tool call
READ_LINES = 400

TOOLS = [
    {"name": "list_dir", "description": "List files in a folder (relative to the ticker's ladder folder, '.' for the root) with sizes.",
     "input_schema": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}},
    {"name": "read_file", "description": f"Read a text file, {READ_LINES} lines at a time. Pass offset (1-based line) to continue.",
     "input_schema": {"type": "object", "properties": {"path": {"type": "string"}, "offset": {"type": "integer"}, "limit": {"type": "integer"}},
                      "required": ["path"]}},
    {"name": "grep", "description": "Case-insensitive regex search. path may be a file or a folder (searched recursively). Returns file:line: text with context lines.",
     "input_schema": {"type": "object", "properties": {"pattern": {"type": "string"}, "path": {"type": "string"}, "context": {"type": "integer"}},
                      "required": ["pattern", "path"]}},
    {"name": "write_ledger", "description": "Replace ledger.json with this complete JSON text. It must parse; the result includes validator findings.",
     "input_schema": {"type": "object", "properties": {"content": {"type": "string"}}, "required": ["content"]}},
    {"name": "edit_ledger", "description": "In ledger.json, replace old_string (must occur exactly once) with new_string. Use for small fixes.",
     "input_schema": {"type": "object", "properties": {"old_string": {"type": "string"}, "new_string": {"type": "string"}}, "required": ["old_string", "new_string"]}},
    {"name": "validate_ledger", "description": "Run the schema validator on ledger.json and return its errors and warnings.",
     "input_schema": {"type": "object", "properties": {}}},
]


class Sandbox:
    def __init__(self, base: Path):
        self.base = base.resolve()

    def path(self, rel: str) -> Path:
        p = (self.base / (rel or ".")).resolve()
        if p != self.base and self.base not in p.parents:
            raise ValueError(f"{rel!r} is outside the ticker folder")
        return p

    def run(self, name: str, a: dict) -> str:
        try:
            return getattr(self, "t_" + name)(**a)[:OUT_CAP]
        except Exception as e:          # returned to the model so it can correct itself
            return f"ERROR: {type(e).__name__}: {e}"

    def t_list_dir(self, path):
        p = self.path(path)
        return "\n".join(f"{x.name}{'/' if x.is_dir() else ''}  {x.stat().st_size if x.is_file() else ''}" for x in sorted(p.iterdir()))

    def t_read_file(self, path, offset=1, limit=READ_LINES):
        lines = self.path(path).read_text(errors="replace").splitlines()
        offset, limit = max(1, offset), min(limit, READ_LINES)
        chunk = lines[offset - 1: offset - 1 + limit]
        more = f"\n[... {len(lines) - offset - len(chunk) + 1} more lines; offset={offset + len(chunk)}]" if offset - 1 + limit < len(lines) else ""
        return "\n".join(f"{offset + i}: {t}" for i, t in enumerate(chunk)) + more

    def t_grep(self, pattern, path, context=0):
        rx, root = re.compile(pattern, re.I), self.path(path)
        files = [root] if root.is_file() else sorted(f for f in root.rglob("*") if f.is_file())
        out = []
        for f in files:
            lines = f.read_text(errors="replace").splitlines()
            for i, t in enumerate(lines):
                if rx.search(t):
                    lo, hi = max(0, i - context), min(len(lines), i + context + 1)
                    out.append(f"{f.relative_to(self.base)}:{i + 1}: " + " / ".join(x.strip() for x in lines[lo:hi]))
                if len(out) >= 80:
                    return "\n".join(out) + "\n[... 80 hits shown; narrow the pattern or path]"
        return "\n".join(out) or "no matches"

    def _check(self) -> str:
        _, issues = check_file(self.base / "ledger.json")
        n_err = sum(i.level == "error" for i in issues)
        return f"{n_err} errors, {len(issues) - n_err} warnings\n" + "\n".join(str(i) for i in issues)

    def t_write_ledger(self, content):
        json.loads(content)
        (self.base / "ledger.json").write_text(content)
        return "written. " + self._check()

    def t_edit_ledger(self, old_string, new_string):
        p = self.base / "ledger.json"
        s = p.read_text()
        if s.count(old_string) != 1:
            return f"ERROR: old_string occurs {s.count(old_string)} times; it must occur exactly once"
        new = s.replace(old_string, new_string)
        json.loads(new)
        p.write_text(new)
        return "edited. " + self._check()

    def t_validate_ledger(self):
        return self._check()


def _prompt(name: str) -> str:
    return resources.files("supply_ladder_report").joinpath("prompts", name).read_text()


def run_agent(model: str, system: str, task: str, box: Sandbox, label: str, verbose: bool = True) -> str:
    import anthropic
    client = anthropic.Anthropic(api_key=config.get("anthropic_api_key", required=True), max_retries=6)
    messages = [{"role": "user", "content": task}]
    used = {"in": 0, "out": 0, "cache_read": 0}
    for turn in range(MAX_TURNS):
        for m in messages:                                    # rolling cache breakpoint on the newest message only
            if isinstance(m["content"], list):
                for b in m["content"]:
                    b.pop("cache_control", None)
        last = messages[-1]
        if isinstance(last["content"], str):
            last["content"] = [{"type": "text", "text": last["content"]}]
        last["content"][-1]["cache_control"] = {"type": "ephemeral"}
        resp = client.messages.create(model=model, max_tokens=16000, tools=TOOLS, messages=messages,
                                      system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}])
        used["in"] += resp.usage.input_tokens + (resp.usage.cache_creation_input_tokens or 0)
        used["out"] += resp.usage.output_tokens
        used["cache_read"] += resp.usage.cache_read_input_tokens or 0
        messages.append({"role": "assistant", "content": [b.model_dump(exclude_none=True) for b in resp.content]})
        calls = [b for b in resp.content if b.type == "tool_use"]
        if not calls:
            if resp.stop_reason == "max_tokens":
                messages.append({"role": "user", "content": "Continue."})
                continue
            text = "".join(b.text for b in resp.content if b.type == "text")
            if verbose:
                print(f"  [{label}] done in {turn + 1} turns; tokens in={used['in']:,} cached={used['cache_read']:,} out={used['out']:,}")
            return text
        results = []
        for c in calls:
            if verbose:
                print(f"  [{label}] {c.name} {json.dumps(c.input)[:90]}")
            results.append({"type": "tool_result", "tool_use_id": c.id, "content": box.run(c.name, c.input)})
        messages.append({"role": "user", "content": results})
    raise SystemExit(f"[{label}] stopped after {MAX_TURNS} turns without finishing; re-run to continue from the ledger on disk")


RULES = ("\nYou work only inside one ticker's ladder folder. Paths are relative to it: `passages.md`, `ledger.json`, `verify.md`, "
         "`filings/`. You can read and search files, call `validate_ledger`, and change only `ledger.json` (`write_ledger`, `edit_ledger`). "
         "Never guess a number; cite an accession and a short quote for every count and price.")


def extract(ticker: str, as_of: str, base: Path, verbose: bool = True) -> str:
    box = Sandbox(base)
    exists = (base / "ledger.json").exists()
    task = (f"Ticker {ticker}, as_of {as_of}. " + ("A ledger.json already exists: update it with only the new filings in passages.md and append their accessions to accessions_seen."
            if exists else "Build ledger.json from scratch.") + " Start by reading passages.md. Finish with a one-paragraph summary and any open items.")
    return run_agent(config.get("extract_model"), _prompt("LEDGER.md") + RULES, task, box, "extract", verbose)


def verify(ticker: str, as_of: str, base: Path, verbose: bool = True) -> str:
    box = Sandbox(base)
    task = (f"Ticker {ticker}, as_of {as_of}. Resolve every item in verify.md against the filings, fix ledger.json in place, "
            f"log each item in `verification`, and reply with the summary described in your instructions.")
    system = _prompt("VERIFY.md") + "\n\n---\nLedger schema (LEDGER.md) for reference:\n\n" + _prompt("LEDGER.md") + RULES
    return run_agent(config.get("verify_model"), system, task, box, "verify", verbose)

"""`ladder` command line: init, run (the whole pipeline), and each step on its own."""

from __future__ import annotations

import argparse
import datetime as dt
import sys
from types import SimpleNamespace

from . import config


def _init(args) -> None:
    cfg = config.load()
    print("Supply Ladder Report setup. Press Enter to keep a current value.\n")
    def ask(key, prompt, secret=False):
        cur = config.get(key) if key != "anthropic_api_key" else cfg.get(key)
        shown = ("set" if cur else "none") if secret else (cur or "none")
        v = input(f"{prompt} [{shown}]: ").strip()
        if v:
            cfg[key] = v
    ask("anthropic_api_key", "Anthropic API key (console.anthropic.com)", secret=True)
    ask("sec_user_agent", "SEC contact string, e.g. 'Jane Doe jane@example.com' (the SEC requires one)")
    ask("home", "Folder for reports")
    config.save(cfg)
    print(f"\nSaved to {config.CONFIG_PATH}. Try: ladder run TICKER")


def _step(cmd: str, t: str, **kw) -> None:
    from .commands import run
    ns = dict(cmd=cmd, as_of=None, months=18, full=False, today=None, no_render=False, price=None, volume=None,
              skip_validate=False, themes="light", reference=None)
    ns.update({k: v for k, v in kw.items() if v is not None})
    run(SimpleNamespace(**ns), t)


def main() -> None:
    ap = argparse.ArgumentParser(prog="ladder", description="Build a supply-ladder report (who can sell, and where) for a microcap from SEC filings.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init", help="store your Anthropic key, SEC contact string and report folder")
    for name, h in (("run", "the whole pipeline: fetch, extract, check, verify, render"),
                    ("fetch", "download supply filings, XBRL and price bars; write passages.md"),
                    ("extract", "model pass 1: write ledger.json from the filings (Anthropic API)"),
                    ("check", "write verify.md, the checklist for the verification pass"),
                    ("verify", "model pass 2: resolve the checklist and fix ledger.json (Anthropic API)"),
                    ("validate", "check ledger.json against the schema"),
                    ("render", "emit config.json and draw both PNGs from ledger.json"),
                    ("diff", "compare config.json with a reference config")):
        p = sub.add_parser(name, help=h)
        p.add_argument("ticker")
        if name in ("run", "fetch", "extract", "verify", "render"):
            p.add_argument("--as-of", dest="as_of", default=None, help="report date YYYY-MM-DD (default: today)")
        if name in ("run", "fetch"):
            p.add_argument("--months", type=int, default=18)
            p.add_argument("--full", action="store_true", help="re-list every filing, not just ones missing from the ledger")
        if name in ("run", "render"):
            p.add_argument("--today", default=None, help="render date; live price = that day's bar")
            p.add_argument("--price", type=float, default=None, help="live price override")
            p.add_argument("--volume", type=float, default=None)
            p.add_argument("--themes", default="light", help="light, dark, or light,dark")
            p.add_argument("--skip-validate", dest="skip_validate", action="store_true")
        if name == "run":
            p.add_argument("--skip-verify", action="store_true", help="skip the second model pass (cheaper, less reliable)")
        if name == "diff":
            p.add_argument("reference")
    a = ap.parse_args()
    if a.cmd == "init":
        return _init(a)
    t = a.ticker.upper()
    common = dict(as_of=getattr(a, "as_of", None), months=getattr(a, "months", None), full=getattr(a, "full", None),
                  today=getattr(a, "today", None), price=getattr(a, "price", None), volume=getattr(a, "volume", None),
                  themes=getattr(a, "themes", None), skip_validate=getattr(a, "skip_validate", None))
    if a.cmd in ("run", "fetch") and not common["as_of"]:
        common["as_of"] = dt.date.today().isoformat()
    from .fetch import ladder_dir
    base = ladder_dir(t)["base"]

    def do_fetch():  _step("ladder-fetch", t, **common)
    def do_extract():
        from .agents import extract
        extract(t, common["as_of"] or dt.date.today().isoformat(), base)
    def do_check():  _step("ladder-check", t)
    def do_verify():
        from .agents import verify
        verify(t, common["as_of"] or _ledger_as_of(base), base)
    def do_render(): _step("ladder", t, **common)

    steps = {"fetch": [do_fetch], "extract": [do_extract], "check": [do_check], "verify": [do_verify], "render": [do_render],
             "validate": [lambda: _step("ladder-validate", t)], "diff": [lambda: _step("ladder-diff", t, reference=a.reference)],
             "run": [do_fetch, do_extract, do_check] + ([] if getattr(a, "skip_verify", False) else [do_verify]) + [do_render]}[a.cmd]
    for s in steps:
        s()


def _ledger_as_of(base) -> str:
    import json
    return json.loads((base / "ledger.json").read_text())["as_of"]


if __name__ == "__main__":
    sys.exit(main())

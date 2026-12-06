"""Deterministic checklist of high-risk ledger facts for the Sonnet verification pass.

Haiku's misses in the Nov 2026 acceptance run clustered in a few places: warrant repricing and blended strikes,
pre-funded warrant cost basis, shelf status (expiry, I.B.6 applicability), sellability, convert-reset principal,
and missing dated catalysts. This module turns a ledger into a numbered list of exactly those checks, so the
verifier reads a few targeted passages instead of re-reading everything. Writes TICKER/ladder/verify.md.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .emit import val


def _is_inference(x) -> bool:
    return isinstance(x, dict) and x.get("fi") == "inference"


def _filings(ldir: Path) -> list[str]:
    return sorted(p.name for p in (ldir / "filings").glob("*.txt"))


def build_checks(ledger: dict, ldir: Path) -> list[dict]:
    C: list[dict] = []

    def add(area, item, ask):
        C.append({"n": len(C) + 1, "area": area, "item": item, "ask": ask})

    files = _filings(ldir)
    sh = ledger.get("shares", {})

    # shares and float
    add("shares", "os", "Confirm the latest share count on or before as_of (proxy record date, 424B 'outstanding after', "
        "10-Q/20-F cover), then add issuances after it. Class A only if the ladder trades Class A; note other classes.")
    gated_issued = [l.get("id") for l in ledger.get("lots", []) if l.get("sellable_now") is False
                    and l.get("kind") in ("pipe", "offering", "reg_s", "conversion")]
    if gated_issued:
        add("shares", "float_hi", f"Gated lots {', '.join(gated_issued)}: are any of their shares already ISSUED (in os)? "
            "If so, subtract them from float_hi (free float = os - affiliates - issued-but-restricted).")
    if not val(sh.get("float_lo")) and any("13G" in f or "13D" in f for f in files):
        add("shares", "float_lo", "13G/13D filings exist: compute float_lo = float_hi minus holders > 5% (latest "
            "amendment per holder, current split basis). Cite each holder.")
    if _is_inference(sh.get("non_affiliate")) or not val(sh.get("non_affiliate")):
        add("shares", "non_affiliate", "Find the stated non-affiliate share count used for I.B.6/I.B.5 (S-3/F-3 cover "
            "or 424B5 'aggregate market value ... held by non-affiliates ... based on N shares'). If only stale, "
            "say so and derive from os minus affiliates.")

    # share count vs trading: if recent sessions trade many times the share count, exercises/conversions are
    # issuing shares the ledger hasn't counted (typical with zero-price / alternate-cashless warrants)
    bars_p = ldir / "bars.csv"
    os_v = val(sh.get("os")) or 0
    if bars_p.exists() and os_v:
        from .emit import load_bars
        recent = [b for b in load_bars(bars_p) if b["date"] < str(ledger.get("as_of", "9999"))][-5:]
        mx = max((b["vol"] for b in recent), default=0)
        if mx > 5 * os_v:
            add("shares", "os vs volume", f"A recent session traded {mx:,.0f} shares, {mx/os_v:.0f}x the ledger os "
                f"of {os_v:,.0f}. Find warrant/pre-funded exercises, conversions and share issuances after the os "
                f"date (6-Ks, 424B prospectus supplements, 13G share counts and denominators). Re-derive os and "
                f"reduce exercised warrant lots, and check the split basis of every count.")

    add("splits", "-", "List EVERY reverse split effected in the last 2 years with ratio and effective date (the "
        "market effective date from the company release or 6-K, not only the charter date). Nasdaq cure-period "
        "overlays depend on the 1-year lookback and the 2-year cumulative ratio (>= 250:1).")

    if any(s.get("status") != "effected" for s in ledger.get("splits", [])):
        add("splits", "pending", "Pending/approved split: does it fire automatically on a price trigger (e.g. any close "
            "below $1.00)? If so set trigger_price and trigger_closes, and the window end as a catalyst.")

    # lots
    for lot in ledger.get("lots", []):
        k, lid = lot.get("kind"), lot.get("id")
        if k in ("warrant", "conversion", "convertible", "preferred"):
            add("lot", lid, f"Current exercise/conversion price at as_of. Check for amendments, repricing, resets and "
                f"inducements after issuance. If a proxy or 10-Q table shows one price for a class issued at "
                f"different prices, it may be a weighted average: split the lot by actual strike "
                f"(e.g. amended vs unamended) and check that the weighted average reproduces the table.")
        if k == "prefunded_warrant" and (val(lot.get("price")) or 0) <= 0.02:
            add("lot", lid, "Pre-funded warrant priced at its exercise price. The cost basis is the purchase price "
                "(unit/offering price minus exercise price). Set price to that basis and keep any_price=true only if "
                "registered and exercisable now.")
        if lot.get("sellable_now") is False and not (lot.get("gate") or {}).get("condition"):
            add("lot", lid, "Gated with no stated gate. Find the registration (resale S-1/F-1/S-3 EFFECT), lock-up "
                "or Rule 144 date that frees it; set gate.until and gate.condition.")
        if lot.get("sellable_now") and k in ("pipe", "reg_s", "conversion"):
            add("lot", lid, "Marked sellable now: confirm the resale registration is EFFECTIVE (accession) or the "
                "Rule 144 / Reg S distribution-compliance period has passed.")
        if lot.get("sellable_now") is False and k in ("conversion", "reg_s"):
            add("lot", lid, "Marked gated: conversion shares of registered/144-tacked notes and Reg S shares after the "
                "40-day/6-month period are often sellable. Confirm with the registration or note terms.")
        if _is_inference(lot.get("shares")) or _is_inference(lot.get("price")):
            add("lot", lid, "Inferred value: confirm from a filing or keep with a one-line derivation in note.")

    # capacity
    caps = ledger.get("capacity", [])
    if not caps:
        add("capacity", "-", "No capacity rows: check for an effective S-3/F-3, an ATM sales agreement, an equity line "
            "and convert resets.")
    for c in caps:
        k, name = c.get("kind"), c.get("name", "?")
        if k in ("baby_shelf", "atm"):
            add("capacity", name, "I.B.6 applicability: public float at shelf filing and at the latest annual report. "
                "If >= $75M at the later date, it is NOT baby-shelf limited until the next 10-K/20-F: kind=atm with "
                "remaining dollars, plus a retest catalyst.")
            if not c.get("expires"):
                add("capacity", name, "Shelf expiry missing: EFFECT date + 3 years. Match each EFFECT notice to its "
                    "file number (333-xxxxxx). Keep only PRIMARY shelves here; a resale (selling-shareholder) "
                    "registration makes holders' lots sellable instead. Add a catalyst for the lapse if within 12 months.")
            add("capacity", name, "live: is the shelf effective and not blocked by a standstill or a missing "
                "prospectus supplement? used_12m: dollars sold under it in the trailing 12 months (424B5 / ATM reports).")
        if k == "convert_reset":
            add("capacity", name, "Principal that re-prices at the reset (by series, net of conversions), the reset "
                "date and formula, any floor. Cite the note terms.")
        if k == "equity_line":
            add("capacity", name, "Is the equity line usable now (resale registration effective, exchange cap, "
                "variable-rate covenant)? If blocked, live=false and name the block.")

    zero = [l for l in ledger.get("lots", []) if l.get("kind") == "warrant" and l.get("any_price")]
    if zero:
        add("lot", zero[0].get("id"), "Zero-price / alternate-cashless warrants: (a) add a `tests` row for each "
            "documented price threshold (floor, reset trigger, where the share multiple maxes out); (b) add a lot "
            "for the unit buyers' ALL-IN basis = unit price / (shares + pre-funded + max warrant shares per unit), "
            "fi=inference, with the arithmetic in note.")
    if not any(c.get("rule") == "public_float_value" for c in ledger.get("compliance", [])):
        add("compliance", "public_float_value", "Nasdaq market value of publicly held shares (Capital Market "
            "$1M, 5550(a)(5)) and publicly held shares >= 500,000: add compliance rows (line_dollars for the value "
            "rule); also note the $5M MVLS rule if the filings or Nasdaq letters mention it.")

    if not (ledger.get("annual_report") or {}).get("fye"):
        add("dates", "annual_report", "Set annual_report = {form: 10-K|20-F, fye: YYYY-MM-DD of the last fiscal year end} "
            "from the latest annual report; Python computes the next due date.")
    add("cash", "raises", "List every raise AFTER the last balance-sheet date in `raises` (date, net or gross, accession, "
        "quote): closing 8-K/6-K or 424B net proceeds. Exclude ATM program sizes. Note any subscription money already "
        "inside reported cash. Python's pro forma cash bridge depends on this list.")
    if not (ledger.get("shares", {}).get("authorized")):
        add("shares", "authorized", "Authorized shares from the latest charter amendment or 10-Q/20-F cover, on the "
            "current split basis. Python computes the headroom after warrants and converts.")
    add("cash", "burn_qtr", "Use ALL-IN quarterly burn: operating cash outflow plus investing outflows the company "
        "funds to stay in business (capitalized development, committed payments). State which in the note.")

    # compliance and dates
    add("compliance", "bid_price", "Latest Nasdaq/NYSE letter or 8-K 3.01 / 6-K: status, lane (compliance period or "
        "Panel Monitor), and whether a new sub-$1 run would get a cure period.")
    add("catalysts", "-", "Dated consequences missing from catalysts: resale-registration filing/EFFECT deadlines "
        "(registration rights agreement), lock-up and Rule 144 dates, warrant exercisability, convert reset dates, "
        "shelf lapse, meeting dates, next 10-Q/20-F due date if an equity or float test depends on it.")
    for i, o in enumerate(ledger.get("open_items", []), 1):
        add("open_item", str(i), (o.get("todo") if isinstance(o, dict) else str(o)) or json.dumps(o))
    return C


def write_checks(ledger_path: Path) -> Path:
    ledger = json.loads(ledger_path.read_text())
    ldir = ledger_path.parent
    C = build_checks(ledger, ldir)
    from .ledger import check_file
    for i in check_file(ledger_path)[1]:       # schema and unit findings go to the verifier first
        C.insert(0, {"n": 0, "area": "schema", "item": i.path, "ask": f"{i.level}: {i.msg}"})
    for n, c in enumerate(C, 1):
        c["n"] = n
    lines = [f"# Verification checklist: {ledger['ticker']} ledger as of {ledger.get('as_of')}",
             f"{len(C)} checks. Resolve each: confirm, fix (with accession + quote), or leave open with a reason.", ""]
    for c in C:
        lines.append(f"{c['n']}. [{c['area']}] {c['item']}: " + " ".join(str(c['ask']).split()))
    p = ldir / "verify.md"
    p.write_text("\n".join(lines) + "\n")
    return p

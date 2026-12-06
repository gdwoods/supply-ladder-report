"""Ledger hygiene: deterministic basis conversion (`normalize`) and schema validation (`validate`).

Why this exists. Three blind runs (RETO, SXTP, AIXI) failed the same ways: a model converted a share count or a
price across a reverse split or an ADS ratio by hand and got it wrong; a convertible with a variable conversion price
was left out of `capacity`; and an agent wrote a field the emitter could not read (a standstill with no `text`, a
top-level `shelf` block). Arithmetic and schema checks are Python's job, not the model's.

Basis convention (additive; ledgers that already state everything on the current basis need no change):
  - A model may write a figure AS FILED and tag where it came from:
        "basis_date": "2026-09-10"   the date whose split basis the figure is stated in (filing or measurement date)
        "unit": "ordinary"           the figure counts ordinary shares of an ADS issuer (default: the traded unit)
    on a fact object, or on its parent (a lot, a capacity row, a test, or the `shares` block) to cover its fields.
  - `normalize` converts each tagged figure to the as_of basis: shares / R, prices x R, where R is the product of the
    ratios of every `effected` split dated after basis_date and on or before as_of; then shares / ads_ratio and
    prices x ads_ratio for `unit: "ordinary"`. The tags are removed and the conversion is logged in `rebase_log`.
  - A `splits` row with `"kind": "ads_ratio"` is an ADS-ratio change: it rebases ADS-denominated figures but leaves
    ordinary-share figures alone (the ordinary count did not change).
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import re
from dataclasses import dataclass
from pathlib import Path

from .emit import split_ratio, val

# ------------------------------------------------------------------ vocabulary (keep in sync with LEDGER.md)
LOT_KINDS = {"offering", "pipe", "reg_s", "atm_sales", "conversion", "warrant", "prefunded_warrant", "convertible",
             "preferred"}
CAP_KINDS = {"baby_shelf", "atm", "equity_line", "convert_reset", "other"}
SPLIT_STATUS = {"effected", "approved", "pending"}
COMPLIANCE_RULES = {"bid_price", "market_value", "public_float_value", "equity", "public_shares"}
COMPLIANCE_STATUS = {"active", "stayed", "cured"}
TOP_KEYS = {"ticker", "name", "as_of", "exchange", "accessions_seen", "shares", "cash", "burn_qtr", "burn_note", "raises",
            "debt_notes", "strip_notes", "splits", "compliance", "lots", "capacity", "standstills", "catalysts",
            "annual_report", "tests", "level_overrides", "table_prices", "live_note", "open_items", "verification",
            "ads_ratio", "rebase_log", "no_variable_paper"}
SHARE_KEYS = ("os", "float_hi", "float_lo", "non_affiliate", "authorized", "headroom")
ACCESSION_RE = re.compile(r"^\d{10}-\d{2}-\d{6}$")


@dataclass
class Issue:
    level: str          # "error" (emit would crash or misrender) | "warn"
    path: str
    msg: str

    def __str__(self) -> str:
        return f"{self.level.upper():5} {self.path}: {self.msg}"


# ------------------------------------------------------------------ normalize (rebase)
def _splits_after(ledger: dict, basis: dt.date, as_of: dt.date, ads_unit: bool) -> tuple[float, list[str]]:
    """Product of effected split ratios dated in (basis, as_of]. ads_unit=True: figure counts ordinary shares, so
    ADS-ratio changes do not apply to it."""
    r, used = 1.0, []
    for s in ledger.get("splits", []):
        if s.get("status") != "effected" or not s.get("date"):
            continue
        if ads_unit and s.get("kind") == "ads_ratio":
            continue
        d = dt.date.fromisoformat(s["date"])
        if basis < d <= as_of:
            k = split_ratio(s.get("ratio"))
            if k is None:
                raise ValueError(f"splits row dated {s['date']} has an unreadable ratio {s.get('ratio')!r}; cannot rebase")
            r *= k
            used.append(f"{s['date']} {s.get('ratio')}")
    return r, used


def normalize(ledger: dict) -> dict:
    """Deep copy of `ledger` with every figure tagged `basis_date` / `unit` converted to the as_of basis. Pure; the
    on-disk ledger keeps the as-filed figures so the audit trail survives."""
    L = copy.deepcopy(ledger)
    as_of = dt.date.fromisoformat(L["as_of"])
    ads = L.get("ads_ratio")
    ads = float(val(ads)) if ads else None
    log: list[dict] = []

    def tag(x, parent, name):
        d = x if isinstance(x, dict) else {}
        return (d.get("basis_date") or parent.get("basis_date"), d.get("unit") or parent.get("unit"))

    def convert(container: dict, key: str, kind: str, parent: dict, path: str):
        x = container.get(key)
        if x is None:
            return
        basis, unit = tag(x, parent, key)
        if not basis and not unit:
            return
        v = val(x)
        if not isinstance(v, (int, float)):
            return
        factor = 1.0                                 # multiplier on SHARES; prices use the inverse
        why = []
        if basis:
            r, used = _splits_after(L, dt.date.fromisoformat(basis), as_of, ads_unit=(unit == "ordinary"))
            if r != 1.0:
                factor /= r
                why.append(f"basis {basis}: {' x '.join(used)} = {r:g}:1")
        if unit == "ordinary":
            if not ads:
                raise ValueError(f"{path}: unit 'ordinary' needs a top-level ads_ratio (ordinary shares per ADS)")
            factor /= ads
            why.append(f"{ads:g} ordinary per ADS")
        mult = factor if kind == "shares" else 1.0 / factor
        new = round(v * mult) if kind == "shares" else round(v * mult, 6)
        if isinstance(x, dict):
            x["rebased_from"] = v
            x["value"] = new
            x.pop("basis_date", None)
            x.pop("unit", None)
        else:
            container[key] = new
        log.append({"path": path, "from": v, "to": new, "kind": kind, "why": "; ".join(why) or "none"})

    def clear(parent):
        parent.pop("basis_date", None)
        parent.pop("unit", None)

    sh = L.get("shares", {})
    for k in SHARE_KEYS:
        convert(sh, k, "shares", sh, f"shares.{k}")
    clear(sh)
    for lot in L.get("lots", []):
        convert(lot, "shares", "shares", lot, f"lots[{lot.get('id')}].shares")
        convert(lot, "price", "price", lot, f"lots[{lot.get('id')}].price")
        clear(lot)
    for i, c in enumerate(L.get("capacity", [])):
        convert(c, "valid_below", "price", c, f"capacity[{i}].valid_below")
        clear(c)
    for t in L.get("tests", []):
        convert(t, "price", "price", t, f"tests[{t.get('id')}].price")
        clear(t)
    if log:
        L["rebase_log"] = L.get("rebase_log", []) + log
    return L


def rebase_report(ledger: dict) -> str:
    rows = ledger.get("rebase_log", [])
    if not rows:
        return "No figures were rebased.\n"
    out = [f"# Basis conversions applied ({len(rows)})", "", "| figure | as filed | on as_of basis | why |", "|---|---|---|---|"]
    out += [f"| {r['path']} | {r['from']:,} | {r['to']:,} | {r['why']} |" for r in rows]
    return "\n".join(out) + "\n"


# ------------------------------------------------------------------ validate
def validate(ledger: dict, ldir: Path | None = None) -> list[Issue]:
    """Structure checks on a ledger (raw or normalized). Errors are things the emitter would crash on or misdraw;
    warnings are likely misses. Every message names the field and the entry."""
    out: list[Issue] = []

    def err(p, m):
        out.append(Issue("error", p, m))

    def warn(p, m):
        out.append(Issue("warn", p, m))

    def num(x):
        v = val(x)
        return isinstance(v, (int, float)) and not isinstance(v, bool)

    def fact(x, p, quote=True):
        if isinstance(x, dict):
            if "value" not in x:
                err(p, "fact object has no 'value'")
                return
            a = x.get("accession")
            if a is not None and re.match(r"^\d", str(a)) and not ACCESSION_RE.match(str(a)):
                warn(p, f"accession {a!r} is not NNNNNNNNNN-YY-NNNNNN")      # prose sources ("company release ...") pass
            if quote and not x.get("quote") and x.get("fi") != "inference":
                warn(p, "fact has no verbatim quote (or mark fi: 'inference' with a note)")
            if x.get("fi") not in (None, "fact", "inference"):
                err(p, f"fi must be 'fact' or 'inference', not {x.get('fi')!r}")

    def date(x, p, required=True):
        try:
            dt.date.fromisoformat(str(x))
        except ValueError:
            (err if required else warn)(p, f"not an ISO date: {x!r}")

    for k in ledger:
        if k not in TOP_KEYS:
            if k == "shelf":
                err(k, "nonstandard top-level block; put the shelf in `capacity` (kind baby_shelf, atm or other)")
            elif "." in k:
                err(k, f"dotted key; nest it ({k.split('.')[0]}: {{{k.split('.', 1)[1]}: ...}})")
            else:
                warn(k, "unknown top-level field; the emitter ignores it")
    if not ledger.get("ticker"):
        err("ticker", "missing")
    date(ledger.get("as_of"), "as_of")

    sh = ledger.get("shares") or {}
    if not num(sh.get("os")) or val(sh["os"]) <= 0:
        err("shares.os", "missing or not a positive number")
    if not num(sh.get("float_hi")):
        warn("shares.float_hi", "missing; the emitter falls back to os")
    for k in SHARE_KEYS:
        if k in sh:
            fact(sh[k], f"shares.{k}", quote=False)
    if num(sh.get("float_hi")) and num(sh.get("os")) and val(sh["float_hi"]) > val(sh["os"]):
        err("shares.float_hi", f"{val(sh['float_hi']):,} exceeds os {val(sh['os']):,}")
    if num(sh.get("float_lo")) and num(sh.get("float_hi")) and val(sh["float_lo"]) > val(sh["float_hi"]):
        err("shares.float_lo", "exceeds float_hi")

    ids = set()
    for i, lot in enumerate(ledger.get("lots", [])):
        lid = lot.get("id")
        p = f"lots[{lid or i}]"
        if not lid:
            err(f"lots[{i}]", "no id")
        elif lid in ids:
            err(p, "duplicate id")
        ids.add(lid)
        if lot.get("kind") not in LOT_KINDS:
            err(f"{p}.kind", f"{lot.get('kind')!r} is not one of {sorted(LOT_KINDS)}")
        if not num(lot.get("shares")) or val(lot["shares"]) <= 0:
            err(f"{p}.shares", "missing or not a positive number")
        else:
            fact(lot["shares"], f"{p}.shares")
        if not num(lot.get("price")):
            warn(f"{p}.price", "no price: the lot drops to the strip text with 'no basis' (say why in desc)")
        else:
            fact(lot["price"], f"{p}.price")
        if "sellable_now" not in lot:
            warn(f"{p}.sellable_now", "missing; the emitter treats it as not sellable")
        elif lot["sellable_now"] is False and not lot.get("gate") and not lot.get("reference_only"):
            warn(f"{p}.gate", "not sellable now but no gate saying why")
        if lot.get("gate") and not isinstance(lot["gate"], dict):
            err(f"{p}.gate", f"must be an object with 'type' (and 'until' if dated), not {type(lot['gate']).__name__}")
        if lot.get("any_price") and not lot.get("any_price_text"):
            warn(f"{p}.any_price_text", "any_price lot needs one sentence with the count")
        if lot.get("basis_date"):
            date(lot["basis_date"], f"{p}.basis_date")

    caps = ledger.get("capacity", [])
    for i, c in enumerate(caps):
        p = f"capacity[{c.get('name') or i}]"
        k = c.get("kind")
        if k not in CAP_KINDS:
            err(f"{p}.kind", f"{k!r} is not one of {sorted(CAP_KINDS)}")
        if not c.get("name"):
            err(f"{p}.name", "missing")
        if "live" not in c:
            warn(f"{p}.live", "missing; the emitter treats it as not live")
        if not (c.get("accession") or c.get("source")):
            warn(f"{p}.accession", "no accession or source")
        if k == "baby_shelf":
            for f in ("expires", "used_12m"):
                if f not in c:
                    warn(f"{p}.{f}", "baby_shelf needs it (the dollars decay depends on it)")
        if k == "convert_reset":
            if not num(c.get("dollars")):
                warn(f"{p}.dollars", "convert_reset needs the principal that re-prices")
            if not num(c.get("valid_below")) and not c.get("any_price"):
                warn(f"{p}.valid_below", "convert_reset needs the current conversion price (or any_price: true if "
                     "the price floats with no floor)")
            if not c.get("assumption"):
                err(f"{p}.assumption", "convert_reset needs a one-line assumption (emit reads it)")
        if k in ("atm", "equity_line") and "dollars" not in c and "dollars_schedule" not in c:
            warn(f"{p}.dollars", f"{k} needs remaining dollars")
        if c.get("any_price") and not c.get("any_price_text"):
            warn(f"{p}.any_price_text", "any_price row needs one sentence")

    for i, s in enumerate(ledger.get("standstills", [])):
        p = f"standstills[{i}]"
        if not s.get("text"):
            err(f"{p}.text", "missing (the emitter prints it)" + (f"; has desc: {s['desc']!r}" if s.get("desc") else ""))
        if not s.get("accession"):
            warn(f"{p}.accession", "missing")
        if not s.get("quote"):
            warn(f"{p}.quote", "missing (a standstill needs the covenant words)")

    for i, s in enumerate(ledger.get("splits", [])):
        p = f"splits[{i}]"
        r = split_ratio(s.get("ratio"))
        if r is None or r <= 1:
            (err if s.get("status") == "effected" else warn)(
                f"{p}.ratio", f"{s.get('ratio')!r} is not a reverse-split ratio like '1:7'")
        if s.get("status") not in SPLIT_STATUS:
            err(f"{p}.status", f"{s.get('status')!r} is not one of {sorted(SPLIT_STATUS)}")
        if s.get("status") == "effected":
            date(s.get("date"), f"{p}.date")
        elif s.get("date"):
            date(s["date"], f"{p}.date", required=False)
        if s.get("trigger_price") is not None and not s.get("trigger_closes"):
            warn(f"{p}.trigger_closes", "trigger_price without trigger_closes")

    for i, c in enumerate(ledger.get("compliance", [])):
        p = f"compliance[{c.get('rule') or i}]"
        if c.get("rule") not in COMPLIANCE_RULES:
            warn(f"{p}.rule", f"{c.get('rule')!r} is not one of {sorted(COMPLIANCE_RULES)}; the emitter only draws those")
        if c.get("status") not in COMPLIANCE_STATUS:
            warn(f"{p}.status", f"{c.get('status')!r} is not one of {sorted(COMPLIANCE_STATUS)}")
        if c.get("rule") in ("market_value", "public_float_value") and not num(c.get("line_dollars")):
            err(f"{p}.line_dollars", f"{c.get('rule')} row needs line_dollars")

    for i, k in enumerate(ledger.get("catalysts", [])):
        p = f"catalysts[{i}]"
        if not k.get("text"):
            err(f"{p}.text", "missing")
        if k.get("date"):
            date(k["date"], f"{p}.date", required=False)
        elif not k.get("when"):
            warn(p, "no date and no 'when'")
    for i, t in enumerate(ledger.get("tests", [])):
        p = f"tests[{t.get('id') or i}]"
        if not num(t.get("price")):
            err(f"{p}.price", "missing or not a number")
        if not t.get("label"):
            warn(f"{p}.label", "missing")
    ar = ledger.get("annual_report")
    if ar and ar.get("fye"):
        date(ar["fye"], "annual_report.fye")

    # a convertible or preferred lot with no convert_reset row: the SXTP/Knight miss
    has_reset = any(c.get("kind") == "convert_reset" for c in caps)
    if not has_reset:
        for lot in ledger.get("lots", []):
            if lot.get("kind") in ("convertible", "preferred") and not lot.get("fixed_conversion"):
                warn(f"lots[{lot.get('id')}]", f"{lot['kind']} lot with no `convert_reset` capacity row. If the "
                     "conversion price is variable (discount to market, reset), add one; if fixed, set "
                     "fixed_conversion: true on the lot")
    if ldir is not None:
        out += _scan_variable_conversion(ledger, ldir)
    return out


# ------------------------------------------------------------------ sanity on the normalized ledger
def sanity(ledger: dict) -> list[Issue]:
    """Unit checks that need converted figures: a lot far larger than the share count usually means ordinary shares
    next to ADS (or pre/post-split) figures."""
    out = []
    os_v = val((ledger.get("shares") or {}).get("os"))
    if not os_v:
        return out
    for lot in ledger.get("lots", []):
        n = val(lot.get("shares"))
        if isinstance(n, (int, float)) and n > 8 * os_v and lot.get("kind") not in ("warrant", "prefunded_warrant"):
            out.append(Issue("warn", f"lots[{lot.get('id')}].shares", f"{n:,.0f} is {n / os_v:.0f}x os {os_v:,.0f}: "
                             "possible split-basis or ADS-vs-ordinary mismatch (use basis_date / unit)"))
    sh = ledger.get("shares", {})
    for k in ("float_hi", "non_affiliate"):
        v = val(sh.get(k))
        if isinstance(v, (int, float)) and v > os_v:
            out.append(Issue("error", f"shares.{k}", f"{v:,.0f} exceeds os {os_v:,.0f}: mixed units or bases"))
    return out


# ------------------------------------------------------------------ text scan: variable-price paper the ledger lacks
_PAPER = re.compile(r"convertible (?:promissory )?note|convertible preferred|series [a-z]+ (?:convertible )?preferred|"
                    r"pre-?paid (?:advance|purchase)|securities purchase agreement", re.I)
_VARIABLE = re.compile(r"(?:\d{1,2}(?:\.\d+)?\s?%|ninety[- ]percent|\d{1,2}\s?percent) (?:of|to|discount)[^.]{0,80}"
                       r"(?:vwap|lowest|closing|trading price|market price)|"
                       r"lower of[^.]{0,120}(?:vwap|closing|market)|discount to[^.]{0,60}(?:vwap|market|closing)", re.I)


def _scan_variable_conversion(ledger: dict, ldir: Path) -> list[Issue]:
    """Warn when filings contain convertible/prepaid paper with a market-linked conversion or purchase price but the
    ledger has no convert_reset row, convertible/preferred lot, or atm/equity_line row to hold it."""
    fdir = ldir / "filings"
    if not fdir.exists():
        return []
    if ledger.get("no_variable_paper") or \
            any(c.get("kind") in ("convert_reset", "equity_line") or
                re.search(r"prepaid|pre-paid|convert|variable|equity line", str(c.get("name")), re.I)
                for c in ledger.get("capacity", [])) or \
            any(l.get("kind") in ("convertible", "preferred", "conversion") for l in ledger.get("lots", [])):
        return []
    hits = []
    for f in sorted(fdir.glob("*.txt")):
        t = f.read_text(errors="ignore")
        for m in _VARIABLE.finditer(t):
            if _PAPER.search(t[max(0, m.start() - 600): m.end() + 600]):
                hits.append(f.name)
                break
    if not hits:
        return []
    return [Issue("warn", "capacity", f"{len(hits)} filing(s) describe convertible/prepaid paper with a market-linked "
                  f"price ({', '.join(hits[:3])}{'...' if len(hits) > 3 else ''}) but the ledger has no convert_reset, "
                  "equity_line, convertible or preferred entry. Add one, or set no_variable_paper: '<why>' at the top level.")]


# ------------------------------------------------------------------ entry points
def check_file(path: Path) -> tuple[dict, list[Issue]]:
    """Load, validate the raw structure, normalize, then sanity-check the converted figures."""
    raw = json.loads(path.read_text())
    issues = validate(raw, path.parent)
    if any(i.level == "error" for i in issues):
        return raw, issues
    try:
        norm = normalize(raw)
    except ValueError as e:
        return raw, issues + [Issue("error", "ads_ratio", str(e))]
    return norm, issues + sanity(norm)

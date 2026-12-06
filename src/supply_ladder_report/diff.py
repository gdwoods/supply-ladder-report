"""Compare an emitted ladder config with another config (a colleague's report, an earlier run).

Neither side is ground truth. The output is a list of differences to check against the filings; record the
verdict for each in ladder/reconcile_<source>.md (report / ledger / both partly / unresolved / outside filings).
In tests, the hand-built fixtures make the comparison a regression check of the emitter.

Tier 1 (strict, fails the test): share counts, bid line, ADV20, levels keyed by (type, price) with shares and
sellable_now, curves (dollars, live, valid_below, schedule evaluated at the reference's dates), any_price and
frozen counts, dated catalysts.
Tier 2 (reported, never fails): display and judgment fields (labels, desc, strip text, fixed_supply, table_prices,
report_checks, axis/style, undated catalysts).
"""

from __future__ import annotations

import datetime as dt

PRICE_TOL = 0.01
SHARE_TOL = 0.01
DOLLAR_TOL = 0.02
ADV_TOL = 0.02


def _close(a, b, tol):
    if a is None or b is None:
        return a == b
    if b == 0:
        return abs(a) < 1e-9
    return abs(a - b) / abs(b) <= tol


def _dollars_on(c, day: str):
    d = c["dollars"]
    for when, v in c.get("dollars_schedule", []):
        if when <= day:
            d = v
    return d


def _kind(c) -> str:
    if c.get("kind"):
        return c["kind"]
    n = c["name"].lower()
    return ("convert_reset" if "reset" in n or "note" in n else "atm" if "atm" in n
            else "equity_line" if "equity line" in n or "eloc" in n else "baby_shelf" if "shelf" in n else "other")


def diff(got: dict, ref: dict) -> dict:
    t1, t2 = [], []
    for k, tol in (("float_sh", SHARE_TOL), ("os_sh", SHARE_TOL), ("adv20_report", ADV_TOL)):
        if not _close(got.get(k), ref.get(k), tol):
            t1.append(f"{k}: got {got.get(k)} vs ref {ref.get(k)}")
    if ("float_lo" in got or "float_lo" in ref) and not _close(got.get("float_lo"), ref.get("float_lo"), SHARE_TOL):
        t1.append(f"float_lo: got {got.get('float_lo')} vs ref {ref.get('float_lo')}")
    if got.get("bid_line") != ref.get("bid_line"):
        t1.append(f"bid_line: got {got.get('bid_line')} vs ref {ref.get('bid_line')}")

    # levels
    pool = [L for L in got["levels"] if L.get("source") != "daily bars"]   # tape lines: from bars, never in a filings report
    for R in ref["levels"]:
        m = next((G for G in pool if G["type"] == R["type"] and _close(G["price"], R["price"], PRICE_TOL)), None)
        if not m:
            t1.append(f"level missing: {R['type']} @ {R['price']} ({R.get('label')})")
            continue
        pool.remove(m)
        if R.get("shares") is not None and not _close(m.get("shares"), R["shares"], SHARE_TOL):
            t1.append(f"level {R['price']} shares: got {m.get('shares')} vs ref {R['shares']}")
        if bool(m.get("sellable_now")) != bool(R.get("sellable_now")):
            t1.append(f"level {R['price']} sellable_now: got {m.get('sellable_now')} vs ref {R.get('sellable_now')}")
        for f in ("label", "desc", "short", "style", "axis", "source"):
            if m.get(f) != R.get(f):
                t2.append(f"level {R['price']} {f}: got {m.get(f)!r} vs ref {R.get(f)!r}")
    for G in pool:
        t1.append(f"extra level: {G['type']} @ {G['price']} ({G.get('label')})")

    # curves: match greedily on live flag then closest dollars
    pool = list(got["curves"])
    for R in ref["curves"]:
        cands = sorted(pool, key=lambda G: (_kind(G) != _kind(R), G["live"] != R["live"],
                                            abs(G["dollars"] - R["dollars"]) / max(R["dollars"], 1)))
        if not cands:
            t1.append(f"curve missing: {R['name']}")
            continue
        G = cands[0]
        pool.remove(G)
        if not _close(G["dollars"], R["dollars"], DOLLAR_TOL):
            t1.append(f"curve {R['name']} dollars: got {G['dollars']:,.0f} vs ref {R['dollars']:,.0f}")
        if G["live"] != R["live"]:
            t1.append(f"curve {R['name']} live: got {G['live']} vs ref {R['live']}")
        if ("valid_below" in G or "valid_below" in R) and not _close(G.get("valid_below"), R.get("valid_below"), PRICE_TOL):
            t1.append(f"curve {R['name']} valid_below: got {G.get('valid_below')} vs ref {R.get('valid_below')}")
        for day, v in R.get("dollars_schedule", []):
            g = _dollars_on(G, day)
            if not _close(g, v, DOLLAR_TOL):
                t1.append(f"curve {R['name']} on {day}: got {g:,.0f} vs ref {v:,.0f}")
        for f in ("name", "assumption", "report_checks"):
            if G.get(f) != R.get(f):
                t2.append(f"curve {R['name']} {f}: got {G.get(f)!r} vs ref {R.get(f)!r}")
    for G in pool:
        t1.append(f"extra curve: {G['name']} ${G['dollars']:,.0f}")

    for k in ("any_price", "frozen"):
        if len(got.get(k) or []) != len(ref.get(k) or []):
            t1.append(f"{k}: got {len(got.get(k) or [])} entries vs ref {len(ref.get(k) or [])}")

    gd = {d["date"] for d in got["dates"] if d.get("date")}
    rd = {d["date"] for d in ref["dates"] if d.get("date")}
    for d in sorted(rd - gd):
        t1.append(f"date missing: {d}")
    computed = {d["date"] for d in got["dates"] if d.get("computed")}
    for d in sorted(gd - rd):
        (t2 if d in computed else t1).append(f"extra date: {d}" + (" (computed rule date)" if d in computed else ""))
    gn = sorted(d.get("sort_date") or "" for d in got["dates"] if not d.get("date"))
    rn = sorted(d.get("sort_date") or "" for d in ref["dates"] if not d.get("date"))
    if gn != rn:
        t2.append(f"undated catalysts: got {gn} vs ref {rn}")

    for k in ("strip_extra", "price_basis_note", "report_streak", "live_note", "fixed_supply", "table_prices"):
        if got.get(k) != ref.get(k):
            t2.append(f"{k} differs")
    return {"tier1": t1, "tier2": t2}


def print_diff(name: str, d: dict) -> None:
    print(f"== {name}: {len(d['tier1'])} substantive differences to check against the filings, "
          f"{len(d['tier2'])} display/judgment")
    for x in d["tier1"]:
        print("  CHECK", x)
    for x in d["tier2"]:
        print("  T2", x)

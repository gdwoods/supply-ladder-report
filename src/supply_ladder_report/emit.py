"""Ledger -> supply-ladder config JSON (the contract read by render.py).

The ledger (TICKER/ladder/ledger.json) holds cited facts pulled from SEC filings: share counts, lots
(holders with a cost basis or trigger price), dollar capacity (shelf, ATM, convert resets), compliance lanes,
standstills and catalysts. Everything here is deterministic: the emitter applies the supply-ladder SKILL.md rules
and computes every market-derived number (prev close, ADV20, sub-$1 streak, 60-day-high close, baby-shelf cap and
its decay) from daily bars. No number in the config is typed by a model.

Ledger values may be plain numbers or fact objects {"value", "accession", "quote", "fi"}.
"""

from __future__ import annotations

import csv
import datetime as dt
import re
from pathlib import Path

SELLER_MIN_FLOAT = 0.05      # SKILL.md: seller_basis only for groups >= ~5% of float
ANY_PRICE_MAX = 0.02         # $0.01 pre-funded warrants and similar sell at any price
BABY_SHELF_CAP = 75e6        # Form S-3/F-3 I.B.1 public-float threshold
BS_EXIT_MAX_MULT = 20.0      # only draw the baby-shelf exit price when within 20x prev close
BID_30TH_MAX_SESSIONS = 20   # only list the projected 30th sub-$1 close when it is this close
ON_AXIS_HINT = 6.0           # skip a public-float line far below the price (renderer's on-axis factor)
BID_NEAR = 2.0               # draw the $1 bid line whenever prev close is under 2x the line
MAX_DATES = 12
SCHEDULE_DAYS = 30           # dollars_schedule horizon for the 60-day-high roll-off

# NYSE/Nasdaq full-day closures (enough for the 30th-close projection; extend yearly)
HOLIDAYS = {
    "2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25", "2026-06-19", "2026-07-03",
    "2026-09-07", "2026-11-26", "2026-12-25",
    "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31", "2027-06-18", "2027-07-05",
    "2027-09-06", "2027-11-25", "2027-12-24",
}


# ---------------------------------------------------------------- helpers
def val(x):
    """Plain value from a number or a fact object."""
    if isinstance(x, dict):
        return x.get("value")
    return x


def acc(x) -> str | None:
    return x.get("accession") if isinstance(x, dict) else None


def load_bars(path: Path) -> list[dict]:
    with open(path) as f:
        return [dict(date=r["date"], vol=float(r["volume"]), high=float(r["high"]), low=float(r["low"]),
                     close=float(r["close"]), **({"vwap": float(r["vwap"])} if r.get("vwap") else {}))
                for r in csv.DictReader(f)]


def bar_price(b: dict) -> float:
    """The session's average trade price: vendor VWAP when the bars carry it, else (high + low + close) / 3."""
    return b.get("vwap") or (b["high"] + b["low"] + b["close"]) / 3


TAPE_SESSIONS = 20


def tape(bars: list[dict], as_of: dt.date, float_sh: float) -> dict | None:
    """Where market buyers paid, from daily bars (filings never show open-market cost).

    recent: the latest sessions whose volume adds up to one free float, i.e. roughly what today's holders paid.
    profile: [price, volume] per session over the 20 sessions before as_of, so a renderer can count how many
    float-turns traded below a live price."""
    prior = [b for b in bars if b["date"] < as_of.isoformat()][-TAPE_SESSIONS:]
    if not prior or not float_sh:
        return None
    acc_v = acc_pv = 0.0
    used = []
    for b in reversed(prior):
        take = min(b["vol"], float_sh - acc_v)
        acc_v += take
        acc_pv += take * bar_price(b)
        used.append(b)
        if acc_v >= float_sh:
            break
    vol = sum(b["vol"] for b in prior)
    return {"sessions": len(prior), "from": prior[0]["date"], "to": prior[-1]["date"],
            "turnover_x": round(vol / float_sh, 1),
            "vwap": round(sum(b["vol"] * bar_price(b) for b in prior) / vol, 4) if vol else None,
            "lo_close": min(b["close"] for b in prior), "hi_close": max(b["close"] for b in prior),
            "recent": {"vwap": round(acc_pv / acc_v, 4) if acc_v else None, "from": used[-1]["date"],
                       "to": used[0]["date"], "complete": acc_v >= float_sh},
            "profile": [[round(bar_price(b), 4), int(b["vol"])] for b in prior],
            "price_source": "vendor VWAP" if all(b.get("vwap") for b in prior) else "(high + low + close) / 3"}


def px(p: float) -> str:
    """$0.66 / $0.738 / $1.35 / $15: up to 3 decimals, at least 2 under $10."""
    s = f"{p:.3f}".rstrip("0")
    if s.endswith("."):
        s += "00"
    elif len(s.split(".")[1]) == 1:
        s += "0"
    return s if p < 10 else f"{p:,.2f}".rstrip("0").rstrip(".")


def msh(n: float) -> str:
    if n >= 1e6:
        return f"{n/1e6:.2f}M".replace(".00M", "M") if n < 1e7 else f"{n/1e6:.1f}M"
    if n >= 1e3:
        return f"{n/1e3:.0f}K"
    return f"{n:.0f}"


def md(d: str) -> str:
    x = dt.date.fromisoformat(d)
    return f"{x.month}/{x.day}"


def is_session(d: dt.date) -> bool:
    return d.weekday() < 5 and d.isoformat() not in HOLIDAYS


def nth_session(start: dt.date, n: int) -> dt.date:
    """The n-th trading session on or after start (n >= 1)."""
    d = start
    while True:
        if is_session(d):
            n -= 1
            if n == 0:
                return d
        d += dt.timedelta(days=1)


def hi60(bars: list[dict], on: dt.date) -> float | None:
    """Highest close in the 60 calendar days before `on` (I.B.6 public-float reference)."""
    lo, hi = (on - dt.timedelta(days=60)).isoformat(), on.isoformat()
    cs = [b["close"] for b in bars if lo <= b["date"] < hi]
    return max(cs) if cs else None


def round_to(x: float, step: float) -> float:
    return round(x / step) * step


def clip(t, n: int):
    """Display text from a model-written ledger, trimmed to fit the PNG (never applied to numbers)."""
    if not t:
        return t
    t = re.sub(r"\s+", " ", str(t)).strip()
    return t if len(t) <= n else t[: n - 1].rsplit(" ", 1)[0].rstrip(",;:(") + "…"


def split_factor_text(ratio) -> str:
    if isinstance(ratio, (int, float)):
        return f"x{ratio:g}"
    ratio = str(ratio)
    nums = re.findall(r"1\s*(?::|-|-for-|for)\s*(\d+)", ratio, re.I)
    if not nums:
        nums = re.findall(r"(\d+)\s*-?\s*for\s*-?\s*1\b", ratio, re.I)   # "8-for-1" consolidation
    if len(nums) >= 2:
        return f"x{nums[0]} to x{nums[-1]}"
    return f"x{nums[0]}" if nums else ratio


def quarterly_due(fye: dt.date, as_of: dt.date) -> tuple[str, str] | None:
    """Next 10-Q deadline (quarter end + 45 days, next session if a weekend/holiday) for a 10-K filer."""
    for k in range(0, 8):
        m = fye.month + 3 * k
        y, mm = fye.year + (m - 1) // 12, (m - 1) % 12 + 1
        if mm == fye.month:
            continue                      # fiscal Q4 is the 10-K, not a 10-Q
        nxt = dt.date(y + (mm // 12), mm % 12 + 1, 1)
        qend = nxt - dt.timedelta(days=1)
        due = qend + dt.timedelta(days=45)
        while not is_session(due):
            due += dt.timedelta(days=1)
        if due >= as_of and qend < as_of:
            return due.isoformat(), qend.isoformat()
    return None


def annual_report_due(form: str, fye: dt.date, as_of: dt.date) -> str | None:
    """Next annual-report deadline after as_of: 20-F = 4 months after FYE; 10-K = 90 days (non-accelerated filer)."""
    for y in range(as_of.year - 1, as_of.year + 2):
        try:
            end = fye.replace(year=y)
        except ValueError:
            end = fye.replace(year=y, day=28)
        if form.upper().startswith("20-F"):
            m = end.month + 4
            yy, mm = end.year + (m - 1) // 12, (m - 1) % 12 + 1
            nxt = dt.date(yy, mm % 12 + 1, 1) if mm < 12 else dt.date(yy + 1, 1, 1)
            due = min(dt.date(yy, mm, end.day) if end.day <= 28 else nxt - dt.timedelta(days=1), nxt - dt.timedelta(days=1))
        else:
            due = end + dt.timedelta(days=90)
        if due > as_of:
            return due.isoformat()
    return None


def split_ratio(r) -> float | None:
    if isinstance(r, (int, float)):
        return float(r)
    nums = [int(n) for n in re.findall(r"\d+", str(r))]
    nums = [n for n in nums if n != 1] or nums
    return float(max(nums)) if nums else None


def split_overlay_dates(splits: list[dict], as_of: dt.date) -> list[tuple[str, str]]:
    """Nasdaq bid-price cure-period overlays from effected reverse splits."""
    done = sorted((s for s in splits if s.get("status") == "effected" and s.get("date")), key=lambda s: s["date"])
    recent = [s for s in done if dt.date.fromisoformat(s["date"]) > as_of - dt.timedelta(days=730)]
    out = []
    if recent:
        last = dt.date.fromisoformat(recent[-1]["date"])
        end1 = last.replace(year=last.year + 1)
        if end1 > as_of:
            out.append((end1.isoformat(), "One-year reverse-split lookback ends (no bid-price cure period before this)"))
        cum = 1.0
        for s in recent:
            cum *= split_ratio(s.get("ratio")) or 1.0
        if cum >= 250:
            first = dt.date.fromisoformat(recent[0]["date"])
            end2 = first.replace(year=first.year + 2)
            if end2 > as_of:
                out.append((end2.isoformat(), f"Earliest split ages out of the 2-year window (cumulative {cum:,.0f}:1 "
                                               f">= 250:1 bars cure periods until then)"))
    return out


# ---------------------------------------------------------------- market
def market(bars: list[dict], as_of: dt.date) -> dict:
    prior = [b for b in bars if b["date"] < as_of.isoformat()]
    if len(prior) < 20:
        raise ValueError(f"need >= 20 sessions before {as_of}, have {len(prior)}")
    prev = prior[-1]
    streak = 0
    for b in reversed(prior):
        if b["close"] < 1.0:
            streak += 1
        else:
            break
    return dict(prev_close=prev["close"], prev_date=prev["date"],
                adv20=sum(b["vol"] for b in prior[-20:]) / 20, streak=streak)


# ---------------------------------------------------------------- emitter
def emit(ledger: dict, bars: list[dict], as_of: dt.date | None = None, extras: dict | None = None) -> dict:
    """extras (all optional, from ladder/): xbrl, filing_list, raise_candidates, insiders, foreign."""
    as_of = as_of or dt.date.fromisoformat(ledger["as_of"])
    bars = [b for b in bars if b["date"] < as_of.isoformat()]   # no look-ahead: the report is written before as_of trades
    m = market(bars, as_of)
    last = m["prev_close"]
    sh = ledger["shares"]
    os_sh = val(sh["os"])
    float_hi = val(sh.get("float_hi")) or os_sh
    float_lo = val(sh.get("float_lo"))
    non_aff = val(sh.get("non_affiliate")) or float_hi
    ov = ledger.get("level_overrides", {})
    rank = {"active": 0, "stayed": 1}
    comp = {}
    for c in sorted(ledger.get("compliance", []), key=lambda c: rank.get(c.get("status", "active"), 2), reverse=True):
        comp[c["rule"]] = c          # several rows per rule: the active one wins, then stayed, then cured
    bid = comp.get("bid_price")
    m0 = market(bars, as_of)
    # A cured or stayed notice doesn't stop a new sub-$1 run: draw the bid line whenever the prev close is under it.
    bid_active = (bool(bid) and bid.get("status", "active") == "active") or m0["prev_close"] < BID_NEAR * 1.0
    bid = bid or {}
    capacity = ledger.get("capacity", [])

    def level(lid: str, **kw) -> dict:
        L = {k: v for k, v in kw.items() if v is not None}
        L.update(ov.get(lid, {}))
        L["id"] = lid
        return L

    levels: list[dict] = []
    any_price: list[str] = []
    notes_small: list[str] = []

    # --- lots -> seller_basis / gated_basis / any_price
    # A pre-funded warrant bought at a unit price has a real basis (the unit price) AND sells at any price:
    # it counts toward its basis level and is also listed in any_price.
    groups: dict[float, list[dict]] = {}
    refs: list[dict] = []
    for lot in ledger.get("lots", []):
        p, n = val(lot.get("price")), val(lot.get("shares")) or 0
        priced = p is not None and p > ANY_PRICE_MAX
        if lot.get("any_price") or (not priced and lot.get("sellable_now")):
            any_price.append(lot.get("any_price_text") or
                             f"{lot.get('label', lot['id'])}, {msh(n)} sh: sell at ANY price"
                             f"{', now' if lot.get('sellable_now') else ''}.")
        if lot.get("any_price") and lot.get("kind") != "prefunded_warrant":
            continue   # e.g. zero-price / alternate-cashless warrants: the strike is nobody's cost basis
        if not priced:
            if not lot.get("any_price") and not lot.get("sellable_now"):
                notes_small.append(f"{lot.get('short') or lot.get('label', lot['id'])} {msh(n)} sh, no basis, gated")
            continue
        if lot.get("reference_only"):
            refs.append(level(lot["id"], price=p, type="test", axis="main", label=clip(lot.get("label") or lot["id"], 60),
                              desc=clip(lot.get("desc") or lot.get("note"), 150), source=lot.get("source") or lot.get("accession"),
                              fi=lot.get("fi", "inference"), sellable_now=False))
            continue
        key = next((k for k in groups if abs(k - p) / k < 0.01), p)
        groups.setdefault(key, []).append(lot)
    for p, lots in groups.items():
        lots.sort(key=lambda x: (not x.get("sellable_now"), -(val(x.get("shares")) or 0)))
        head = lots[0]
        same = [x for x in lots if bool(x.get("sellable_now")) == bool(head.get("sellable_now"))]
        rest = [x for x in lots if x not in same]
        n = sum(val(x["shares"]) or 0 for x in same)
        if n < SELLER_MIN_FLOAT * float_hi:
            for x in lots:
                notes_small.append(f"{x.get('short') or x.get('label', x['id'])} {msh(val(x['shares']) or 0)} sh @ ${px(p)}")
            continue
        desc = head.get("desc")
        if not desc:
            gate = (head.get("gate") or {}).get("condition")
            desc = f"{msh(n)} sh, " + ("sellable now" if head.get("sellable_now") else f"gated: {gate or 'not yet sellable'}")
            for r in rest:
                g = (r.get("gate") or {}).get("condition") or ("sellable" if r.get("sellable_now") else "gated")
                desc += f"; {msh(val(r['shares']))} more ({r.get('short') or r['id']}, {g})"
        levels.append(level(
            head["id"], price=val(head["price"]),
            type="seller_basis" if head.get("sellable_now") else "gated_basis",
            label=clip(head.get("label") or head["id"], 60), desc=clip(desc, 150), shares=int(n),
            short=head.get("short"), source=head.get("source") or acc(head.get("price")) or head.get("accession"),
            fi=head.get("fi", "fact"), sellable_now=bool(head.get("sellable_now"))))

    levels += refs

    # --- tape: the average cost of the latest float's worth of market buying (reference line, not a filing)
    tp = tape(bars, as_of, float_hi)
    if tp and tp["recent"]["vwap"] and tp["recent"]["complete"]:
        r = tp["recent"]
        span = md(r["to"]) if r["from"] == r["to"] else f"{md(r['from'])}-{md(r['to'])}"
        levels.append(level("tape_recent", price=round(r["vwap"], 3), type="test", axis="main",
                            label="Recent market buyers' avg cost (tape)",
                            desc=f"Latest {msh(float_hi)} sh traded ({span}), avg ${px(r['vwap'])}; float turned "
                                 f"{tp['turnover_x']:g}x in {tp['sessions']} sessions. Daily bars, not filings.",
                            source="daily bars", fi="inference", sellable_now=False))

    # --- rule lines
    if bid_active:
        levels.append(level("bid", price=1.0, type="rule", style="red_dashed", label="Nasdaq $1.00 bid line",
                            desc=clip(bid.get("desc") if bid.get("status", "active") == "active" else None, 140)
                            or "30 closes below = delisting determination"
                            + (f" (prior notice {bid['status']}: {clip(bid['lane'], 60)})" if bid.get("lane") else ""),
                            source=bid.get("source") or bid.get("accession"), fi="fact", sellable_now=False))
    mv = comp.get("market_value")
    if mv and val(mv.get("line_dollars")) and mv.get("status", "active") != "cured":
        stayed = mv.get("status") == "stayed"
        levels.append(level("mv_rule", price=round(val(mv["line_dollars"]) / os_sh, 3), type="rule",
                            style="grey" if stayed else "red_dashed",
                            label=f"${val(mv['line_dollars'])/1e6:.0f}M market-cap rule line",
                            desc=mv.get("desc") or ("On hold (stayed), not active" if stayed else "Active"),
                            source=mv.get("source") or mv.get("accession"), fi="fact", sellable_now=False))

    pf = comp.get("public_float_value")      # Nasdaq 5550(a)(5)/5450(b): market value of publicly held shares
    if pf and val(pf.get("line_dollars")) and pf.get("status", "active") != "cured":
        pfp = round(val(pf["line_dollars"]) / float_hi, 2)
        if pfp >= last / ON_AXIS_HINT:
            levels.append(level("pf_rule", price=pfp, type="rule", style="red_dashed",
                                label=f"Public-float value = ${val(pf['line_dollars'])/1e6:.0f}M",
                                desc=clip(pf.get("desc"), 140) or "30 business days below starts a notice",
                                source=pf.get("source") or pf.get("accession"), fi="fact", sellable_now=False))
    for i, tl in enumerate(ledger.get("tests", [])):   # documented thresholds: warrant floors, reset triggers
        if val(tl.get("price")) and not any(L["type"] == "rule" and abs(L["price"] - val(tl["price"])) / L["price"] < 0.01
                                             for L in levels):
            levels.append(level(tl.get("id") or f"test{i}", price=val(tl["price"]), type="test",
                                label=clip(tl.get("label") or "Threshold", 60), desc=clip(tl.get("desc"), 140),
                                source=tl.get("source") or tl.get("accession") or acc(tl.get("price")),
                                fi=tl.get("fi", "fact"), sellable_now=False))

    # --- test lines: 60-day-high close (when a baby-shelf cap is in play) and the baby-shelf exit price
    bs = [c for c in capacity if c.get("kind") == "baby_shelf"]
    h = hi60(bars, as_of)
    if bs and h:
        nxt = hi60(bars, as_of + dt.timedelta(days=1))
        levels.append(level("hi60", price=round(h, 3), type="test", label="60-day-high close (shelf cap reference)",
                            desc=f"Sets the I.B.6 cap (1/3 of non-affiliate float value)"
                                 + (f"; rolls to ${px(nxt)} on {md((as_of + dt.timedelta(days=1)).isoformat())}"
                                    if nxt and abs(nxt - h) > 1e-9 else ""),
                            source=bs[0].get("source"), fi="fact", sellable_now=False))
    if non_aff and any(c.get("kind") in ("baby_shelf", "atm") for c in capacity):
        exit_p = round(BABY_SHELF_CAP / non_aff, 2)
        if exit_p <= BS_EXIT_MAX_MULT * last:
            levels.append(level("bs_exit", price=exit_p, type="test", label="Price to exceed baby shelf (I.B.6)",
                                desc=f"$75M / {msh(non_aff)} non-affiliate sh: {exit_p/last:.0f}x prev close",
                                source=acc(sh.get("non_affiliate")), fi="fact", sellable_now=False))

    # --- curves
    curves = []
    for c in capacity:
        kind = c.get("kind")
        cv: dict = {"name": clip(c["name"], 40), "kind": kind, "live": bool(c.get("live")), "source": c.get("source") or c.get("accession")}
        if kind == "baby_shelf":
            used = val(c.get("used_12m")) or 0

            def cap(on: dt.date, c=c, used=used):
                exp = c.get("expires")
                if exp and on > dt.date.fromisoformat(exp):
                    return 0.0
                hh = hi60(bars, on)
                return max(0.0, round_to(non_aff * hh / 3 - used, 10_000)) if hh else 0.0
            cv["dollars"] = cap(as_of)
            sched, prev = [], cv["dollars"]
            for i in range(1, SCHEDULE_DAYS + 1):
                d = as_of + dt.timedelta(days=i)
                v = cap(d)
                if v != prev:
                    sched.append([d.isoformat(), v])
                    prev = v
            exp = c.get("expires")
            if exp:
                d0 = (dt.date.fromisoformat(exp) + dt.timedelta(days=1)).isoformat()
                if prev != 0 and d0 not in [s[0] for s in sched]:
                    sched.append([d0, 0.0])
            if sched:
                cv["dollars_schedule"] = sched
        else:
            cv["dollars"] = float(val(c.get("dollars")) or 0)
            if c.get("dollars_schedule"):
                cv["dollars_schedule"] = c["dollars_schedule"]
        if val(c.get("valid_below")):
            cv["valid_below"] = val(c["valid_below"])
        if c.get("assumption"):
            cv["assumption"] = clip(c["assumption"], 140)
        checks = [p for p in (last, *(c.get("check_prices") or [])) if p]
        if cv["dollars"]:
            cv["report_checks"] = [[round(p, 3), round(cv["dollars"] / round(p, 3))] for p in dict.fromkeys(checks)]
        curves.append(cv)
        if c.get("any_price") and c.get("live"):
            any_price.append(c.get("any_price_text") or
                             f"Issuer via {c['name']}: ${cv['dollars']/1e6:.1f}M, market sales at ANY price.")

    trig = [s for s in ledger.get("splits", []) if s.get("status") != "effected" and s.get("trigger_closes")
            and abs((val(s.get("trigger_price")) or 1.0) - 1.0) < 1e-9]
    streak_target = min(int(s["trigger_closes"]) for s in trig) if trig else 30
    # --- dates
    dates = []
    for k in ledger.get("catalysts", []):
        sd = k.get("date") or k.get("sort_date")
        if sd and sd < as_of.isoformat():
            continue
        dates.append({x: k[x] for x in ("date", "when", "text", "sort_date") if x in k and k[x] is not None}
                     | {"date": k.get("date"), "text": clip(k.get("text", ""), 110)}
                     | ({"when": clip(k["when"], 14)} if k.get("when") else {}))
    # 30th consecutive sub-$1 close already printed: the exchange notice and its 4-business-day filing are next
    if bid_active and streak_target == 30 and m["streak"] >= 30:
        d_last = dt.date.fromisoformat(m["prev_date"])
        due = nth_session(d_last + dt.timedelta(days=1), 4).isoformat()
        dates.append({"date": due, "computed": True,
                      "plain": "Nasdaq delisting notice expected (30 closes under $1 done); company must disclose it",
                      "text": f"30th consecutive sub-$1 close printed {md(m['prev_date'])}: expect the Nasdaq notice "
                              f"(delist determination if no cure period); 8-K 3.01 / 6-K due by {md(due)}"})
    ar = ledger.get("annual_report") or {}
    if ar.get("fye") and not str(ar.get("form", "10-K")).upper().startswith("20-F"):
        q = quarterly_due(dt.date.fromisoformat(ar["fye"]), as_of)
        if q and not any(x.get("date") == q[0] for x in dates):
            dates.append({"date": q[0], "computed": True, "plain": "Quarterly report due: new share count and cash",
                          "text": f"10-Q for the quarter ended {md(q[1])} due (non-accelerated: 45 days): equity, cash, share count"})
    if ar.get("fye"):
        due = annual_report_due(ar.get("form", "10-K"), dt.date.fromisoformat(ar["fye"]), as_of)
        if due and not any(x.get("date") == due for x in dates):
            dates.append({"date": due, "computed": True, "plain": "Annual report due: audited share count and cash",
                          "text": f"{ar.get('form', '10-K')} due (FYE {md(ar['fye'])}): first audited share count, cash, going concern"})
    for d0, txt in split_overlay_dates(ledger.get("splits", []), as_of):
        if not any(x.get("date") == d0 for x in dates):
            dates.append({"date": d0, "text": txt, "computed": True})
    need = 30 - m["streak"]
    if bid_active and 0 < m["streak"] < 30 and need <= BID_30TH_MAX_SESSIONS:
        d30 = nth_session(as_of, need).isoformat()
        if not any(x.get("date") == d30 and "30th" in x.get("text", "") for x in dates):
            dates.append({"date": d30, "computed": True, "plain": "If every close until then is under $1, Nasdaq delisting starts",
                          "text": "30th sub-$1 close if every session stays < $1"
                                               + (f" ({bid['lane']})" if bid.get("lane") else "")})
    dates.sort(key=lambda x: x.get("date") or x.get("sort_date") or "9999")
    dates = dates[:MAX_DATES]   # the clock panel fits about a dozen rows

    # --- text fields
    streak_txt = f"{m['streak']} of 30 sub-$1 closes at prev close"
    if streak_target < 30:
        t0 = min(trig, key=lambda s: int(s["trigger_closes"]))
        streak_txt = (f"{m['streak']} closes < $1.00 at prev close; "
                      f"{'FIRST close' if streak_target == 1 else f'{streak_target} closes'} below fires the "
                      f"{t0.get('ratio')}:1 split" if isinstance(t0.get('ratio'), (int, float)) else
                      f"{m['streak']} closes < $1.00 at prev close; {streak_target} close(s) below fire the pending split")
    if bid_active and 0 < m["streak"] < 30 and streak_target == 30:
        streak_txt += f"; 30th = {md(nth_session(as_of, need).isoformat())} if run continues"
    if bid and bid.get("lane"):
        streak_txt += f"; {clip(bid['lane'], 60)}"

    splits = ledger.get("splits", [])
    done = [s for s in splits if s.get("status") == "effected"]
    pend = [s for s in splits if s.get("status") != "effected"]
    last_split = max(done, key=lambda s: s.get("date") or "") if done else None
    pbn = "Prices on current basis" + (
        f" (after the {md(last_split['date'])}/{last_split['date'][2:4]} "
        f"{'1-for-' + str(last_split['ratio']) if isinstance(last_split.get('ratio'), (int, float)) else last_split.get('ratio')} split)"
        if last_split else "") + "."
    for s in pend:
        pbn += (f" Pending {s.get('ratio')}" + (f" ({clip(s['note'], 45)})" if s.get("note") else "")
                + f": every price level {split_factor_text(s.get('ratio', '?'))}; dollar-capped layers unchanged.")

    from .company import authorized_headroom, cash_bridge, insider_summary, raise_cadence, raise_events
    ex = extras or {}
    cadence = raise_cadence(raise_events(ex.get("filing_list", []), ledger, as_of, ex.get("raise_candidates")), as_of)
    bridge = cash_bridge(ledger, ex.get("xbrl", {}), ex.get("raise_candidates", []), as_of)
    headroom = authorized_headroom(ledger, ex.get("xbrl", {}), os_sh)
    deal_prices = [val(l.get("price")) for l in ledger.get("lots", []) if l.get("kind") in ("pipe", "offering", "reg_s")]
    insiders = insider_summary([t for t in ex.get("insiders", []) if not t.get("error")], ledger.get("splits", []),
                               as_of, bool(ex.get("foreign")), deal_prices)
    company = {"cadence": cadence, "cash": bridge, "headroom": headroom, "insiders": insiders}

    strip = []
    cash, burn = ledger.get("cash"), val(ledger.get("burn_qtr"))
    if bridge:
        rm = bridge.get("runway_months")
        ctxt = (f"Cash ~${bridge['estimate']/1e6:.1f}M est. (reported ${bridge['reported']/1e6:.1f}M "
                f"{md(bridge['reported_date'])}, {bridge['age_days']}d old"
                + (f"; +${bridge['raised']/1e6:.1f}M raised" if bridge["raised"] else "")
                + (f"; -${bridge['burn']/1e6:.1f}M burn" if bridge.get("burn") else "") + ")"
                + (f" = ~{rm:.0f} months" if rm is not None else ""))
        if cadence["raises_12m"]:
            ctxt += f" | {cadence['raises_12m']} raises in 12 mo, last {cadence['days_since_last']}d ago"
        strip.append(ctxt)
        cash = None                       # the bridge replaces the ledger's hand-set range
    if cash:
        lo, hi = val(cash.get("lo")), val(cash.get("hi"))
        v = val(cash.get("value"))
        ctxt = f"Cash est. ${lo/1e6:.1f}-{hi/1e6:.1f}M" if lo is not None and hi is not None else (
            f"Cash ~${v/1e6:.1f}M" if v is not None else "")
        if ctxt and burn:
            ctxt += f" vs ~${burn/1e6:.2g}M/qtr burn"
            if lo is not None and hi is not None:
                ctxt += f" = {3*lo/burn:.1f}-{3*hi/burn:.1f} months"
            elif v is not None:
                ctxt += f" = {3*v/burn:.0f} months"
        if cash.get("note"):
            ctxt += f" ({clip(cash['note'], 40)})"
        if ctxt:
            strip.append(ctxt)
    # priority: cash, float, small lots, then debt and extra notes (the strip shows at most 4 items)
    if float_lo and float_lo != float_hi:
        strip.append(f"Free float {msh(float_lo)}-{msh(float_hi)} of {msh(os_sh)} O/S")
    else:
        strip.append(f"Float {msh(float_hi)} of {msh(os_sh)} O/S")
    if notes_small:
        strip.append(clip("Under 5% of float (not drawn): " + "; ".join(notes_small), 90))
    strip += [clip(x, 60) for x in ledger.get("debt_notes", [])[:1]]
    strip += [clip(x, 70) for x in ledger.get("strip_notes", [])[:1]]
    if headroom and headroom["tight"]:
        strip.insert(1, f"Authorized shares nearly used: {msh(max(headroom['headroom'], 0))} left after "
                        f"{msh(headroom['reserved'])} reserved for warrants/converts (more needs a vote)")

    fixed = [{"name": lot.get("table_name") or lot.get("label") or lot["id"], "shares": int(val(lot["shares"])),
              "note": clip(lot.get("table_note") or (lot.get("gate") or {}).get("condition") or "", 80)}
             for lot in ledger.get("lots", []) if lot.get("in_table")]

    priced_in_profit = [L for L in levels if L["type"] == "seller_basis" and L["price"] <= last]
    live_summary = ledger.get("live_summary")
    if not live_summary and any_price and not priced_in_profit:
        under = sorted((L for L in levels if L["type"] == "seller_basis"), key=lambda L: L["price"])
        live_summary = ("Any-price sellers (warrant or issuer supply at a $0 marginal basis) are in profit at any price. "
                        "No priced basis is in profit" + (f"; the lowest, ${px(under[0]['price'])} "
                        f"({under[0].get('short') or under[0]['label']}), is underwater." if under else "."))

    table = ledger.get("table_prices")
    if not table:
        below = sorted(L["price"] for L in levels if L["type"] in ("seller_basis", "gated_basis") and L["price"] < last)
        table = ["live"] + ([1.0] if bid_active else []) + (below[-1:] if below else [])

    live_note = ledger.get("live_note")
    if bid_active and streak_target == 30 and m["streak"] >= 30:   # the run already completed
        for L in levels:
            if L.get("id") == "bid":
                L["desc"] = (f"30th consecutive sub-$1 close printed {md(m['prev_date'])}: Nasdaq notice expected"
                             + (f" ({clip(bid['lane'], 60)})" if bid.get("lane") else ""))
        live_note = live_note or (f"The 30-close sub-$1 run completed {md(m['prev_date'])}; the live streak counter "
                                  f"restarts only if today closes >= $1.")
    if streak_target < 30:   # one-close trigger: the bid line's meaning changes
        for L in levels:
            if L.get("id") == "bid":
                L["label"] = "Nasdaq $1.00 bid line / split trigger"
                L["desc"] = (f"{'First close' if streak_target == 1 else f'{streak_target} closes'} below fires the "
                             f"pending split (every price x{split_ratio(trig[0].get('ratio')) or '?':g})")

    cfg = {
        "ticker": ledger["ticker"], "name": ledger.get("name", ledger["ticker"]),
        "report_date": as_of.isoformat(),
        "report_basis": f"prev close ${px(last)} ({dt.date.fromisoformat(m['prev_date']).strftime('%b %-d')})",
        "price_basis_note": ledger.get("price_basis_note") or pbn,
        "float_sh": int(float_hi),
        **({"float_lo": int(float_lo)} if float_lo and float_lo != float_hi else {}),
        "os_sh": int(os_sh),
        "adv20_report": round(m["adv20"]),
        "bid_line": 1.0,
        "report_streak": streak_txt,
        **({"streak_target": streak_target} if streak_target != 30 else {}),
        **({"live_summary": clip(live_summary, 220)} if live_summary else {}),
        "strip_extra": ledger.get("strip_override") or strip[:4],
        "levels": sorted(levels, key=lambda L: L["price"]),
        "any_price": [clip(x, 160) for x in any_price],
        **({"frozen": [clip(s["text"], 160) for s in ledger["standstills"]]} if ledger.get("standstills") else {}),
        **({"live_note": clip(live_note, 160)} if live_note else {}),
        "curves": curves,
        "fixed_supply": fixed,
        "table_prices": table,
        "dates": dates,
        # additive fields (schema: add, never rename)
        "source_note": f"{ledger['ticker']} SEC filings, ledger as of {as_of.isoformat()}",
        "sources": sorted({a for a in _accessions(ledger) if a}),
    }
    cfg["company"] = company
    if tp:
        cfg["tape"] = tp
    cfg["plain"] = plain_view(ledger, cfg, m, as_of, streak_target)
    return cfg


# ---------------------------------------------------------------- plain-English trader view
KIND_WORDS = {"warrant": "warrant holders", "prefunded_warrant": "pre-funded warrant holders",
              "pipe": "private-placement buyers", "offering": "offering buyers", "reg_s": "offshore (Reg S) buyers",
              "atm_sales": "ATM buyers", "conversion": "note-conversion holders", "convertible": "convertible holders",
              "preferred": "preferred holders"}


def _who(lot) -> str:
    if lot.get("holder"):                      # a named holder (e.g. an insider subscription) beats the generic label
        return clip(str(lot["holder"]), 40)
    short = lot.get("short") or ""
    words = KIND_WORDS.get(lot.get("kind"), "holders")
    m = re.search(r"((Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]* 20\d\d)", f"{short} {lot.get('label', '')}")
    if m:
        return f"{m.group(1)} {words}"
    return words if not short or re.match(r"^[\d.,]+\s*[kKmM]?\b", short) else short


def _short_text(t: str, n: int) -> str:
    t = re.sub(r"\s+", " ", str(t or "")).strip()
    t = re.split(r"(?<=[.;])\s", t)[0].rstrip(".;")
    return clip(t, n)


def _until(lot) -> str:
    g = lot.get("gate") or {}
    d = (md(g["until"]) + "/" + g["until"][2:4]) if g.get("until") else None
    if lot.get("kind") == "warrant" and d:
        return d + " (when they become exercisable)"
    gtype = str(g.get("type") or "").lower()
    if gtype == "offering":                    # pending primary deal: nothing exists to resell until it closes
        return d or "the offering is effective and closes"
    if gtype == "conversion":                  # instrument outstanding, conversion itself not yet permitted
        return d or "conversion is allowed"
    cond = f"{g.get('condition', '')} {gtype}".lower()
    if "registration" in cond or "resale" in cond or "effect" in cond:
        return "a resale registration is effective" + (f" (latest {d})" if d else "")
    return d or "a date not yet set"


SUPPLY_WORDS = re.compile(r"split|consolidat|registration|resale|lock|unlock|expire|exercis|10-Q|10-K|20-F|vote|"
                          r"meeting|Nasdaq|delist|warrant|shelf|standstill|ATM|offering|conver|reset|144", re.I)


JARGON = [(r"\bPFWs?\b", "pre-funded warrants"), (r"\bsub-\$1\b", "under-$1"), (r"\bSPA\b", "deal agreement"),
          (r"\bPIPE\b", "private placement"), (r"\bEFFECT\b", "effective"), (r"\bI\.B\.6\b", "shelf-size rule"),
          (r"\bRule 144\b", "6-month holding rule"), (r"\bVWAP\b", "average price")]


def _plainify(t: str) -> str:
    for a, b in JARGON:
        t = re.sub(a, b, t)
    return t


def plain_view(ledger: dict, cfg: dict, m: dict, as_of: dt.date, streak_target: int) -> dict:
    """Short, jargon-free facts for the trader view. Everything is derived from the ledger and computed numbers."""
    last, flt = m["prev_close"], cfg["float_sh"]
    sell_now, locked, any_n, small_locked = [], [], 0, 0
    for lot in ledger.get("lots", []):
        n = val(lot.get("shares")) or 0
        p = val(lot.get("price"))
        if lot.get("reference_only"):
            continue
        if n < SELLER_MIN_FLOAT * flt / 2:
            small_locked += 0 if lot.get("sellable_now") else n
            continue
        if lot.get("sellable_now"):
            zero = p is None or p <= ANY_PRICE_MAX or (lot.get("any_price") and lot.get("kind") != "prefunded_warrant")
            if zero:
                any_n += n
            sell_now.append({"who": _who(lot), "shares": n, "price": None if zero else p,
                             "in_profit": True if zero else p <= last,
                             "any_price": bool(lot.get("any_price")) and not zero, "kind": lot.get("kind")})
        else:
            locked.append({"who": _who(lot), "shares": n, "price": p, "until": _until(lot)})
    sell_now.sort(key=lambda x: (not x["in_profit"], -x["shares"]))
    locked.sort(key=lambda x: -x["shares"])
    profit_n = sum(x["shares"] for x in sell_now if x["in_profit"])

    # issuer
    frozen = cfg.get("frozen") or []
    route = {"baby_shelf": "its shelf", "atm": "its at-the-market program", "equity_line": "its equity line"}
    issuing = [c for c in cfg["curves"] if c.get("kind") in route and c["dollars"]]
    issuing.sort(key=lambda c: (c.get("kind") == "equity_line", not c.get("live")))
    live_caps = [c for c in issuing if c.get("live")]
    if live_caps:
        c = live_caps[0]
        issuer = f"Yes: up to about ${c['dollars']/1e6:.1f}M of new shares now through {route[c['kind']]}"
        if len(live_caps) > 1:
            issuer = "Yes: " + " and ".join(f"{route[x['kind']]} (about ${x['dollars']/1e6:.1f}M)"
                                             for x in sorted(live_caps, key=lambda x: -x["dollars"])[:2])
        if frozen:
            issuer += "; some other routes are blocked by its deal terms"
    elif frozen:
        issuer = "Not for now: its own deal terms block new share sales (see dates)"
        if issuing:
            c = issuing[0]
            issuer += f". Once unblocked, {route[c['kind']]} allows about ${c['dollars']/1e6:.1f}M"
    elif issuing:
        c = issuing[0]
        issuer = f"Not right now: {route[c['kind']]} (about ${c['dollars']/1e6:.1f}M) isn't usable yet"
    elif any(c.get("kind") in route for c in cfg["curves"]):
        issuer = ("Very little: it has a shelf, but the size limit for small companies is used up (about $0 now). "
                  "The limit grows if the share price rises")
    else:
        issuer = "No shelf, ATM or equity line ready: a new raise needs a new filing"

    # exchange clock in plain words
    st = m["streak"]
    if streak_target < 30:
        clock = (f"A single close under $1.00 triggers another reverse split")
    elif st >= 30:
        clock = f"30 straight closes under $1.00 done ({md(m['prev_date'])}): Nasdaq delisting notice expected"
    elif st > 0 and cfg["levels"] and any(L.get("type") == "rule" and L["price"] == 1.0 for L in cfg["levels"]):
        clock = f"{st} of 30 closes under $1.00 so far; 30 in a row starts delisting"
    else:
        clock = "No Nasdaq price problem right now" if last >= 1 else f"{st} closes under $1.00"

    def fsh(n):
        return f"{n/1e6:.1f}M" if n >= 1e6 else f"{n/1e3:.0f}K"
    head, flow_info = [], None
    ratio = (f" ({profit_n/flt:.1f}x the free float)" if flt else "")
    if profit_n and any_n >= profit_n:
        head.append(f"About {fsh(profit_n)} shares can be sold right now at almost no cost to the holder{ratio}: "
                    f"they come from warrants that convert for ~$0.")
    elif profit_n:
        head.append(f"About {fsh(profit_n)} shares can be sold right now at a profit{ratio}"
                    + (f", including {fsh(any_n)} that cost almost nothing" if any_n else "") + ".")
    else:
        head.append("Nobody who bought shares from the company is in profit at this price.")
    # a past-conversion lot is an upper bound (dispositions unknown): don't headline it over live variable-price paper
    resets = [c for c in cfg["curves"] if c.get("kind") == "convert_reset" and c.get("dollars")]
    under = sorted((x for x in sell_now if not x["in_profit"] and x["price"]
                    and not (x.get("kind") == "conversion" and (resets or live_caps))), key=lambda x: -x["shares"])
    if under and under[0]["shares"] > (locked[0]["shares"] if locked else 0):
        u, os_ = under[0], cfg.get("os_sh") or 0
        pct = f" ({u['shares']/os_:.0%} of all shares)" if os_ else ""
        head.append(f"Biggest overhang: {fsh(u['shares'])} shares{pct} held by {u['who']} can be sold now; "
                    f"they get back to even at ${u['price']:,.2f}.")
    elif locked:
        b = locked[0]
        head.append(f"Biggest overhang: {fsh(b['shares'])} shares held by {b['who']}, locked until {b['until']}.")
    if resets and not (under and under[0]["shares"] > (locked[0]["shares"] if locked else 0)):
        rd = sum(c["dollars"] for c in resets)
        head.append(f"Notes with a price tied to the market (about ${rd/1e6:.1f}M principal) can still convert into "
                    f"new shares at a discount, so supply grows if the price falls.")
    flow = [c for c in live_caps if c.get("kind") in ("equity_line", "atm")]
    if flow:
        c = max(flow, key=lambda x: x["dollars"])
        mcap = (cfg.get("os_sh") or 0) * last
        size = (f", about {c['dollars']/mcap:.0f}x the company's market value" if mcap and c["dollars"] > 2 * mcap else "")
        head.append(f"The company can keep selling new shares into the market: {route[c['kind']]} has about "
                    f"${c['dollars']/1e6:.0f}M left{size}.")
        flow_info = {"route": route[c["kind"]], "dollars": c["dollars"]}
    head.append(clock + ".")
    if flow:
        flow_info["os_sh"] = cfg.get("os_sh") or 0

    keep = [d for d in cfg["dates"] if (d.get("computed") and d.get("plain")) or
            (not d.get("computed") and SUPPLY_WORDS.search(d.get("text", "")))]
    if any(d.get("computed") and "Annual report" in (d.get("plain") or "") for d in keep):   # avoid a duplicate
        keep = [d for d in keep if d.get("date") or not re.search(r"20-F|10-K|annual report", d.get("text", ""), re.I)]
    dates = [{"date": (md(d["date"]) + "/" + d["date"][2:4]) if d.get("date") else (d.get("when") or "TBD"),
              "text": d.get("plain") or _plainify(_short_text(d.get("text"), 70))} for d in keep][:5]
    co = cfg.get("company") or {}
    facts = []
    cb = co.get("cash")
    if cb:
        facts.append({"label": "CASH (OUR ESTIMATE)", "value": f"~${max(cb['estimate'], 0)/1e6:.1f}M" if cb["estimate"] > 0
                      else "likely raised more", "sub": f"last reported {md(cb['reported_date'])}/{cb['reported_date'][2:4]}, "
                      f"{cb['age_days']} days ago" + (", stale" if cb["stale"] else "")})
    cd = co.get("cadence") or {}
    if cd.get("last_date"):
        recent = cd["days_since_last"] is not None and cd["days_since_last"] < 90
        facts.append({"label": "HOW OFTEN IT RAISES", "value": f"{cd['raises_12m']}x in 12 months",
                      "sub": f"last {cd['days_since_last']} days ago" + (" (buyers may still be selling)" if recent else "")})
    hr = co.get("headroom")
    if hr:
        huge = (hr.get("headroom_x_os") or 0) > 1000      # e.g. an Irish plc after many consolidations
        facts.append({"label": "ROOM TO ISSUE",
                      "value": ("nearly used up" if hr["tight"] else "effectively unlimited" if huge
                                else f"{fsh(max(hr['headroom'], 0))} shares"),
                      "sub": ("a shareholder vote is needed to issue much more" if hr["tight"] else
                              ("authorized room only; deal terms block sales for now" if not live_caps and frozen else
                               "more than 1,000x shares outstanding" if huge else
                               f"{hr['headroom_x_os']:.0f}x shares outstanding")
                              + ("" if not live_caps and frozen else ", no vote needed"))})
    ins = co.get("insiders") or {}
    if ins.get("foreign"):
        facts.append({"label": "INSIDER TRADES", "value": "not reported", "sub": "foreign issuer: no Form 4 filings"})
    elif ins:
        b, sl, db = ins["buys"], ins["sells"], ins.get("deal_buys") or {"count": 0}
        val_ = ("none" if not (b["count"] or sl["count"]) else
                f"{b['count']} buy{'s' if b['count'] != 1 else ''} / {sl['count']} sale{'s' if sl['count'] != 1 else ''}")
        last = max([x for x in (b.get("last"), sl.get("last")) if x], default=None)
        sub = "open-market, last 12 months" + (f"; latest {md(last)}/{last[2:4]}" if last else "")
        if db["count"]:
            sub += f"; {db['count']} bought in a company deal"
        facts.append({"label": "INSIDER TRADES", "value": val_, "sub": sub})
    return {"headline": head, "facts": facts[:4], "sell_now": sell_now[:4], "locked": locked[:4], "issuer": issuer, "clock": clock,
            "dates": dates, **({"flow": flow_info} if flow_info else {}), "profit_shares": profit_n, "any_price_shares": any_n, "small_locked_shares": small_locked}


def _accessions(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == "accession" and isinstance(v, str):
                yield v
            else:
                yield from _accessions(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _accessions(v)

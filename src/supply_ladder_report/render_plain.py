"""Trader view of the supply ladder: plain English, fixed space budget, nothing cut off.

Reads the same config as render.py, plus its additive `plain` block (built by emit.plain_view). It is meant for
readers who don't work in dilution mechanics. The detailed view (render.py, vendored from the supply-ladder skill)
stays the reference.

Layout: headline (bottom line) | price ladder (only levels near the price) | four cards | glossary.
Every text item has a hard length budget, and cards show at most four rows plus "+N more".
"""

from __future__ import annotations

import datetime as dt
import textwrap

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

BG, PANEL, FG, MUTED = "#0f141a", "#18202a", "#e8ecf1", "#8a96a3"
RED, ORANGE, GREY, BLUE, PURPLE, GREEN = "#ff5c5c", "#f5a623", "#7d8794", "#4da3ff", "#b48cff", "#5cd68a"
NEAR = 4.0          # draw levels within live/4 .. live*4
MAX_LINES = 7


def _fsh(n: float) -> str:
    return f"{n/1e6:.1f}M" if n >= 1e6 else f"{n/1e3:.0f}K" if n >= 1e3 else f"{n:.0f}"


def _px(p: float) -> str:
    return f"${p:,.2f}" if p >= 0.1 else f"${p:.3f}"


def _nice(L) -> str:
    t = L.get("short") or L["label"]
    for a, b in (("PFW", "pre-funded"), ("PIPE", "private placement"), ("S-1", "offering")):
        t = t.replace(a, b)
    return t[:36]


def _wrap(t: str, w: int) -> list[str]:
    return textwrap.wrap(t, w) or [""]


THEMES = {
    "dark": dict(BG="#0f141a", PANEL="#18202a", EDGE="#2a3542", FG="#e8ecf1", MUTED="#8a96a3", RED="#ff5c5c",
                 ORANGE="#f5a623", GREY="#7d8794", BLUE="#4da3ff", PURPLE="#b48cff", GREEN="#5cd68a"),
    "light": dict(BG="#ffffff", PANEL="#f3f5f8", EDGE="#d3d9e0", FG="#1b2430", MUTED="#5d6875", RED="#d32f2f",
                  ORANGE="#c46a00", GREY="#8a939d", BLUE="#1f6fd1", PURPLE="#7446c9", GREEN="#2e8b57"),
}


def render_plain(cfg: dict, bars: list[dict], quote: dict, today: dt.date, out, theme: str = "light") -> None:
    global BG, PANEL, EDGE, FG, MUTED, RED, ORANGE, GREY, BLUE, PURPLE, GREEN
    BG, PANEL, EDGE, FG, MUTED, RED, ORANGE, GREY, BLUE, PURPLE, GREEN = (THEMES[theme][k] for k in
        ("BG", "PANEL", "EDGE", "FG", "MUTED", "RED", "ORANGE", "GREY", "BLUE", "PURPLE", "GREEN"))
    P = dict(cfg["plain"])
    live = float(quote["lastPrice"])
    # judge "in profit" at the live price, not the report's previous close
    rows_live = [dict(r, in_profit=(r["price"] is None or r["price"] <= live)) for r in P["sell_now"]]
    rows_live.sort(key=lambda r: (not r["in_profit"], -r["shares"]))
    P["sell_now"] = rows_live
    prof = sum(r["shares"] for r in rows_live if r["in_profit"])
    zero = sum(r["shares"] for r in rows_live if r["in_profit"] and r["price"] is None)
    flt = cfg.get("float_sh") or 0
    ratio = f" ({prof/flt:.1f}x the free float)" if flt else ""
    if prof and zero >= prof:
        first = f"About {_fsh(prof)} shares can be sold right now at almost no cost to the holder{ratio}."
    elif prof:
        first = (f"About {_fsh(prof)} shares can be sold right now at a profit{ratio}"
                 + (f", including {_fsh(zero)} that cost almost nothing" if zero else "") + ".")
    else:
        first = "Nobody who bought shares from the company and can sell is in profit at this price."
    rest = list(P["headline"][1:])
    fl = P.get("flow")
    if fl and fl.get("os_sh"):      # the market-value multiple belongs to the live price, not the report's prev close
        mcap = fl["os_sh"] * live
        size = f", about {fl['dollars']/mcap:.0f}x the company's market value" if fl["dollars"] > 2 * mcap else ""
        rest = [f"The company can keep selling new shares into the market: {fl['route']} has about "
                f"${fl['dollars']/1e6:.0f}M left{size}." if x.startswith("The company can keep selling") else x
                for x in rest]
    tp = cfg.get("tape")
    if tp and flt and tp.get("recent", {}).get("complete"):
        tot = sum(v for _, v in tp["profile"])
        below = sum(v for p_, v in tp["profile"] if p_ <= live)
        r = tp["recent"]
        share = ("all of it" if below >= 0.95 * tot else "none of it" if below <= 0.05 * tot
                 else f"{below/flt:.0f}x of it")
        span = (f"{r['to'][5:7].lstrip('0')}/{r['to'][8:].lstrip('0')}" if r["from"] == r["to"] else "recent sessions")
        g = live / r["vwap"] - 1
        rest.insert(0, f"Market buyers: the free float changed hands {tp['turnover_x']:.0f}x in the last "
                       f"{tp['sessions']} sessions, {share} below {_px(live)}. The latest float's worth ({span}) "
                       f"averaged {_px(r['vwap'])}, so recent buyers are {'up' if g >= 0 else 'down'} about "
                       f"{abs(g):.0%} (from trading volume, not filings).")
    P["headline"] = [first] + rest
    fig = plt.figure(figsize=(16, 9), dpi=150, facecolor=BG)

    # ---- header + bottom line
    fig.text(0.03, 0.955, f"{cfg['ticker']}: who can sell, and at what price", color=FG, fontsize=22, weight="bold")
    chg = quote.get("changePercent")
    fig.text(0.97, 0.958, f"Price {_px(live)}" + (f" ({chg:+.0f}% today)" if chg is not None else ""),
             color=BLUE, fontsize=16, weight="bold", ha="right")
    fig.text(0.97, 0.93, f"as of {today.strftime('%b %-d, %Y')} · from SEC filings · not investment advice",
             color=MUTED, fontsize=9, ha="right")
    y = 0.895
    fig.text(0.03, y, "BOTTOM LINE", color=MUTED, fontsize=9, weight="bold")
    for line in P["headline"][:3]:
        for i, seg in enumerate(_wrap(line, 150)[:2]):
            y -= 0.03
            fig.text(0.03, y, ("•  " if i == 0 else "   ") + seg, color=FG, fontsize=12.5)

    # ---- company facts row (cash, raise cadence, room to issue, insiders)
    facts = P.get("facts") or []
    if facts:
        y -= 0.025
        n, x0f, wf, gapf, hf = len(facts), 0.03, 0.94, 0.012, 0.072
        cw = (wf - gapf * (n - 1)) / n
        for i, f in enumerate(facts):
            xi = x0f + i * (cw + gapf)
            fig.patches.append(matplotlib.patches.FancyBboxPatch((xi, y - hf), cw, hf, boxstyle="round,pad=0.003,rounding_size=0.006",
                                                                 transform=fig.transFigure, fc=PANEL, ec=EDGE, lw=1))
            fig.text(xi + 0.01, y - 0.018, f["label"], color=MUTED, fontsize=8.5, weight="bold")
            fig.text(xi + 0.01, y - 0.043, textwrap.shorten(f["value"], 30, placeholder="…"), color=FG, fontsize=13, weight="bold")
            fig.text(xi + 0.01, y - 0.062, textwrap.shorten(f["sub"], 62, placeholder="…"), color=MUTED, fontsize=8.5)
        y -= hf

    # ---- ladder (left)
    ax = fig.add_axes([0.075, 0.13, 0.485, y - 0.17])
    ax.set_facecolor(BG)
    lo, hi = live / NEAR, live * NEAR
    technical = {"hi60", "bs_exit"}        # shelf-size mechanics: detailed view only
    lv = [L for L in cfg["levels"] if lo <= L["price"] <= hi and L.get("id") not in technical
          and L["type"] in ("seller_basis", "gated_basis", "rule", "test")]
    lv.sort(key=lambda L: (L["type"] == "test", -(L.get("shares") or 0)))
    lv = sorted(lv[:MAX_LINES], key=lambda L: L["price"])
    far = [L for L in cfg["levels"] if L not in lv and L["type"] in ("seller_basis", "gated_basis")]
    prices = [L["price"] for L in lv] + [live]
    ymin, ymax = min(prices) / 1.35, max(prices) * 1.35
    ax.set_yscale("log")
    ax.set_ylim(ymin, ymax)
    ax.set_xlim(0, 1)
    ax.set_xticks([])
    for k, sp in ax.spines.items():
        sp.set_visible(k == "left")
        sp.set_color(EDGE)
    ticks = [m * 10 ** e for e in range(-3, 4) for m in (1, 1.5, 2, 3, 5, 7.5) if ymin <= m * 10 ** e <= ymax]
    ax.yaxis.set_major_locator(matplotlib.ticker.FixedLocator(ticks))
    ax.yaxis.set_minor_locator(matplotlib.ticker.NullLocator())
    ax.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: _px(v)))
    ax.tick_params(axis="y", colors=MUTED, labelsize=9.5)
    ax.set_ylabel("Share price ($, log scale)", color=MUTED, fontsize=9.5)
    ax.grid(axis="y", color=EDGE, lw=0.6, alpha=0.6)

    items = []
    for L in lv:
        p, n = L["price"], L.get("shares")
        if L["type"] == "rule":
            col, ls = PURPLE, ":"
            if L.get("id") == "bid":
                txt, tag = f"{_px(p)}  Nasdaq minimum price", ("one close below triggers a reverse split"
                                                                 if cfg.get("streak_target", 30) < 30 else
                                                                 "30 closes in a row below it starts delisting")
            else:
                txt, tag = f"{_px(p)}  {L['label'][:48]}", "Nasdaq listing rule"
        elif L["type"] == "test":
            col, ls = GREY, ":"
            txt = f"{_px(p)}  {textwrap.shorten(L['label'], 44, placeholder='…')}"
            tag = "reference price"
        elif L.get("sellable_now"):
            gain = live >= p
            col, ls = (RED if gain else ORANGE), "-"
            tag = "CAN SELL NOW, IN PROFIT" if gain else "can sell, but at a loss"
            txt = f"{_px(p)}  {_fsh(n or 0)} shares  ·  {_nice(L)}"
        else:
            col, ls, tag = GREY, "--", "LOCKED for now"
            txt = f"{_px(p)}  {_fsh(n or 0)} shares  ·  {_nice(L)}"
        ax.axhline(p, xmin=0, xmax=0.42, color=col, lw=2.2 if ls == "-" else 1.6, ls=ls)
        items.append((p, txt, tag, col))
    ax.axhline(live, xmin=0, xmax=0.42, color=BLUE, lw=4)
    items.append((live, f"{_px(live)}  PRICE NOW", "", BLUE))
    # label placement: spread in log space so labels never overlap
    import math
    items.sort(key=lambda t: t[0])
    span = math.log(ymax) - math.log(ymin)
    gap = span / max(len(items) + 1, 9)
    lo_b, hi_b = math.log(ymin) + gap / 2, math.log(ymax) - gap / 2
    gap = min(gap, (hi_b - lo_b) / max(len(items) - 1, 1))      # always fits inside the axes
    ys, prev = [], lo_b - gap
    for p, *_ in items:                  # push up from the bottom so labels never overlap...
        prev = max(math.log(p), prev + gap, lo_b)
        ys.append(prev)
    nxt = hi_b + gap
    for i in range(len(ys) - 1, -1, -1):  # ...then pull back down from the top, never past the bottom clamp
        nxt = min(ys[i], nxt - gap, hi_b)
        ys[i] = nxt
    for (p, txt, tag, col), v in zip(items, ys):
        yl = math.exp(v)
        ax.plot([0.42, 0.47], [p, yl], color=col, lw=0.8)
        ax.text(0.48, yl, txt, color=col, fontsize=11.5, weight="bold", va="bottom" if tag else "center")
        if tag:
            ax.text(0.48, yl, tag, color=col if col in (RED, BLUE) else MUTED, fontsize=9, va="top")
    if far:
        f_txt = "Far from the price: " + ";  ".join(f"{_px(L['price'])} ({_fsh(L.get('shares') or 0)} sh"
                                                      f"{', locked' if not L.get('sellable_now') else ''})"
                                                      for L in sorted(far, key=lambda L: L["price"])[:5])
        fig.text(0.06, 0.105, textwrap.shorten(f_txt, 140), color=MUTED, fontsize=9)

    # ---- cards (right)
    x0, w = 0.60, 0.37
    cards = []
    rows = []
    for r in P["sell_now"]:
        basis = ("cost ~$0" if r["price"] is None else
                 f"exercise price {_px(r['price'])}" if r.get("kind") == "warrant" else f"paid {_px(r['price'])}")
        mark = "in profit" if r["in_profit"] else "at a loss"
        if r.get("any_price"):
            mark += "; can sell at any price"
        rows.append((f"{_fsh(r['shares'])}  {r['who']}", f"{basis}, {mark}", RED if r["in_profit"] else ORANGE))
    cards.append(("CAN SELL RIGHT NOW", rows or [("Nobody with a known cost", "", MUTED)]))
    rows = [(f"{_fsh(r['shares'])}  {r['who']}", f"until {r['until']}", GREY) for r in P["locked"]]
    sm = P.get("small_locked_shares") or 0
    if not rows:
        rows = [(f"No large locked blocks" + (f" ({_fsh(sm)} shares in small locked holdings)" if sm else
                                                " in the filings"), "", MUTED)]
    cards.append(("LOCKED: CAN'T SELL YET", rows))
    cards.append(("CAN THE COMPANY SELL NEW SHARES?", [(P["issuer"], "", FG)]))
    cards.append(("DATES TO WATCH", [(f"{d['date']}  {d['text']}", "", FG) for d in P["dates"]]
                  or [("No dated events in the filings", "", MUTED)]))
    top, bottom = y - 0.035, 0.10
    heights = []
    for title, rws in cards:
        h = 0.045 + sum(0.026 * len(_wrap(a, 52)[:(3 if len(rws) == 1 else 2)]) + (0.02 if b else 0.004) for a, b, _ in rws[:4])
        heights.append(h)
    scale = min(1.0, (top - bottom - 0.015 * (len(cards) - 1)) / sum(heights))
    yy = top
    for (title, rws), h in zip(cards, heights):
        h *= scale
        fig.patches.append(matplotlib.patches.FancyBboxPatch((x0, yy - h), w, h, boxstyle="round,pad=0.004,rounding_size=0.008",
                                                             transform=fig.transFigure, fc=PANEL, ec=EDGE, lw=1))
        fig.text(x0 + 0.012, yy - 0.025 * scale, title, color=MUTED, fontsize=10, weight="bold")
        ty = yy - 0.05 * scale
        for a, b, col in rws[:4]:
            for seg in _wrap(a, 52)[:(3 if len(rws) == 1 else 2)]:
                fig.text(x0 + 0.015, ty, seg, color=col, fontsize=11.5 * max(scale, 0.85), weight="bold" if col != FG else None)
                ty -= 0.026 * scale
            if b:
                fig.text(x0 + 0.03, ty + 0.004, b, color=MUTED, fontsize=9.5 * max(scale, 0.85))
                ty -= 0.02 * scale
        if len(rws) > 4:
            fig.text(x0 + w - 0.012, yy - h + 0.01, f"+{len(rws) - 4} more", color=MUTED, fontsize=8.5, ha="right")
        yy -= h + 0.015

    # ---- glossary
    gl = ("In profit = the price is above what that holder paid, so selling locks in a gain.   "
          "Pre-funded warrant = shares paid for up front, converted for ~$0.01 and sold any time.   "
          "Free float = shares that can trade today.   Locked = can't be sold yet (unregistered or under lock-up).")
    for i, seg in enumerate(_wrap(gl, 210)[:2]):
        fig.text(0.03, 0.055 - i * 0.022, seg, color=MUTED, fontsize=9)
    fig.text(0.03, 0.012, f"Detailed view with every holder, rule and source: ladder_{today.isoformat()}.png. "
             f"Levels from SEC filings (accessions in config.json); prices from daily bars.", color=MUTED, fontsize=8)
    fig.savefig(out, facecolor=BG)
    plt.close(fig)

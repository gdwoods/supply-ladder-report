#!/usr/bin/env python3
"""Supply-pressure price ladder renderer (v1).

Vendored from the `supply-ladder` skill (scripts/ladder.py, 2026-11-04 version with streak_target, live_summary and
no-curve handling). Keep in sync with that copy. The only local change is one additive, optional config field,
`source_note`: when present it replaces the "forensic report" wording in the title-strip source and the footer,
because configs emitted by `research ladder` come from SEC filings, not a report. Configs without it render as upstream.
Second local change: an optional `theme` argument to render() ("dark" = upstream colors, "light" = white background).

Inputs : level config JSON (extracted from a forensic report), daily bars CSV, live quote JSON.
Output : PNG price ladder + validation report on stdout.

usage: python3 ladder.py --config chsn.json --bars chsn_bars.csv --quote chsn_quote.json \
                         --today 2026-11-03 --out chsn_ladder.png
"""
import argparse
import csv
import datetime as dt
import json
import math
import textwrap

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle

# '$' must render literally everywhere (default mathtext garbles "$1.00 ... $0.80")
_orig_text_init = matplotlib.text.Text.__init__


def _text_init(self, *a, **k):
    k.setdefault("parse_math", False)
    _orig_text_init(self, *a, **k)


matplotlib.text.Text.__init__ = _text_init

BG, PANEL = "#0f141a", "#18202c"
FG, MUTED, GREY = "#e6e8eb", "#8b94a1", "#6b7480"
RED, GOLD, BLUE = "#ff5c5c", "#f2c14e", "#5aa7ff"
GREY_TITLE, OK_GREEN = "#aab2bd", "#6fcf97"
THEMES = {
    "dark": dict(BG="#0f141a", PANEL="#18202c", FG="#e6e8eb", MUTED="#8b94a1", GREY="#6b7480", RED="#ff5c5c",
                 GOLD="#f2c14e", BLUE="#5aa7ff", GREY_TITLE="#aab2bd", OK_GREEN="#6fcf97"),
    "light": dict(BG="#ffffff", PANEL="#f3f5f8", FG="#1b2430", MUTED="#5d6875", GREY="#8a939e", RED="#d32f2f",
                  GOLD="#a87400", BLUE="#1f6fd1", GREY_TITLE="#5d6875", OK_GREEN="#2e7d4f"),
}


def set_theme(theme: str = "dark") -> None:
    """Swap the module color globals; every drawing helper reads them at call time."""
    globals().update(THEMES[theme])
SPIKE_MULT = 3.0      # chart-level sessions must exceed this x ADV20
DEDUPE = 0.05         # drop a chart level within 5% of another line
MAX_CHART_LEVELS = 4
ON_AXIS_FACTOR = 6.0  # seller/rule levels farther than this from live go to the panel
CHECK_TOL = 0.015     # tolerance when checking curve math against the report


# ---------------------------------------------------------------- helpers
def fmt_sh(n):
    if n >= 1e9:
        return f"{n/1e9:.1f}B"
    if n >= 1e6:
        return f"{n/1e6:.1f}M" if n < 100e6 else f"{n/1e6:.0f}M"
    if n >= 1e3:
        return f"{n/1e3:.0f}K" if n >= 1e4 else f"{n/1e3:.1f}K"
    return f"{int(n)}"


def fmt_px(p):
    return f"${p:.3f}" if p < 1 else f"${p:.2f}"


def load_bars(path):
    with open(path) as f:
        rows = list(csv.DictReader(f))
    return [dict(date=r["date"], vol=float(r["volume"]), high=float(r["high"]),
                 low=float(r["low"]), close=float(r["close"])) for r in rows]


def curve_dollars(c, today):
    d = c["dollars"]
    for when, val in c.get("dollars_schedule", []):
        if dt.date.fromisoformat(when) <= today:
            d = val
    return d


# ---------------------------------------------------------------- analysis
def analyse(cfg, bars, quote, today):
    live = quote["lastPrice"]
    today_s = today.isoformat()
    prior = [b for b in bars if b["date"] < today_s]
    adv20 = sum(b["vol"] for b in prior[-20:]) / len(prior[-20:])

    # sub-$1 streak, with today's bar replaced by the live price
    closes = [b["close"] for b in prior] + [live]
    bid = cfg["bid_line"]
    streak = 0
    for c in reversed(closes):
        if c < bid:
            streak += 1
        else:
            break

    # chart-only levels from volume-spike sessions
    sessions = [b for b in bars if b["vol"] > SPIKE_MULT * adv20]
    sessions.sort(key=lambda b: -b["vol"])
    existing = [L["price"] for L in cfg["levels"]] + [live]
    chart = []
    close_done = False

    def far(p):
        return all(abs(p - e) / e > DEDUPE for e in existing + [c["price"] for c in chart])

    for i, b in enumerate(sessions):
        is_today = b["date"] == today_s
        tag = "today's" if is_today else dt.date.fromisoformat(b["date"]).strftime("%b %-d")
        vol_txt = f"{b['vol']/1e6:.1f}M sh = {b['vol']/adv20:.0f}x ADV20"
        if far(b["high"]) and len(chart) < MAX_CHART_LEVELS:
            chart.append(dict(price=b["high"], type="chart", label=f"{tag} high",
                              desc=f"Chart level only (no filing). {vol_txt}.", fi="fact"))
        if not is_today and not close_done:
            close_done = True
            if far(b["close"]) and len(chart) < MAX_CHART_LEVELS:
                chart.append(dict(price=b["close"], type="chart", label=f"{tag} close",
                                  desc="Chart level only.", fi="fact"))

    main, off = [], []
    for L in cfg["levels"]:
        near = live / ON_AXIS_FACTOR <= L["price"] <= live * ON_AXIS_FACTOR
        pinned = L.get("axis")
        on = pinned == "main" or (pinned != "panel" and near and L["type"] in ("seller_basis", "rule", "gated_basis"))
        (main if on else off).append(L)
    main += chart

    # table prices
    prices = [live if p == "live" else p for p in cfg["table_prices"]]
    return dict(live=live, adv20=adv20, streak=streak, main=main, off=off, chart=chart,
                prices=prices, sessions=sessions)


def validate(cfg, A, today):
    flags = []
    rep = cfg["adv20_report"]
    if abs(A["adv20"] - rep) / rep > 0.15:
        flags.append(f"ADV20 mismatch: computed {fmt_sh(A['adv20'])} vs report {fmt_sh(rep)} "
                     f"(data vendor window differs or report is stale)")
    for c in cfg["curves"]:
        for p, rep_sh in c.get("report_checks", []):
            calc = c["dollars"] / p
            err = abs(calc - rep_sh) / rep_sh
            if err > CHECK_TOL:
                flags.append(f"{c['name']} @ {fmt_px(p)}: calc {fmt_sh(calc)} vs report {fmt_sh(rep_sh)} ({err:.1%})")
    # basis sanity: live vs report prev close
    m = [L for L in cfg["levels"] if L["type"] == "rule"]
    if A["live"] > 20 * cfg["bid_line"] or A["live"] < cfg["bid_line"] / 50:
        flags.append("Live price is >20x or <1/50 of the bid line: possible split-basis mismatch")
    return flags


# ---------------------------------------------------------------- render
def resolve_labels(items, gap=0.012, bottom=0.005, top=0.995):
    """items: dicts with y (line position, axes frac) and h (block height, axes frac).
    Adds 'c' = label block centre, stacked top->bottom so blocks never overlap."""
    items.sort(key=lambda d: -d["y"])
    prev = None
    for d in items:
        c = d["y"]
        if prev is not None:
            c = min(c, prev["c"] - (prev["h"] + d["h"]) / 2 - gap)
        d["c"] = c
        prev = d
    # push back up if the stack ran off the bottom
    floor = bottom
    for d in reversed(items):
        d["c"] = max(d["c"], floor + d["h"] / 2)
        floor = d["c"] + d["h"] / 2 + gap
    # clamp the top, then re-clamp downward
    ceil = top
    for d in items:
        d["c"] = min(d["c"], ceil - d["h"] / 2)
        ceil = d["c"] - d["h"] / 2 - gap
    return items


def render(cfg, bars, quote, today, out, theme="dark"):
    set_theme(theme)
    A = analyse(cfg, bars, quote, today)
    flags = validate(cfg, A, today)
    live, adv20 = A["live"], A["adv20"]
    float_sh = cfg["float_sh"]
    float_lo = cfg.get("float_lo")

    fig = plt.figure(figsize=(17, 10.6), facecolor=BG, dpi=130)       # same dpi as savefig so text measures true
    plt.rcParams["font.family"] = "DejaVu Sans"

    # -------- title + status strip
    chg = quote.get("changePercent", 0.0)
    fig.text(0.03, 0.962, f"{cfg['ticker']} — Who sells, and where", color=FG, fontsize=22,
             fontweight="bold", va="center")
    fig.text(0.03, 0.927,
             "Red band = sellable holders in profit (resistance).  Gold = their cost basis.  "
             "Grey dotted = chart levels, not filings.  Blue = live price.",
             color=MUTED, fontsize=10.5, va="center")
    src = cfg.get("source_note") or f"{cfg['ticker']} forensic report {dt.date.fromisoformat(cfg['report_date']).strftime('%-m/%-d/%y')}"
    fig.text(0.97, 0.962, f"Source: {src} ({cfg['report_basis']}). Not investment advice.", color=MUTED, fontsize=9,
             ha="right", va="center")

    sub1 = A["streak"]
    strip = [
        (f"LIVE {fmt_px(live)} ({chg:+.1f}%)  vol {quote['volume']/1e6:.1f}M = "
         f"{quote['volume']/adv20:.1f}x ADV20 ({fmt_sh(adv20)})", BLUE),
        (f"SUB-${cfg['bid_line']:.0f} STREAK {sub1}/{cfg.get('streak_target', 30)} now  |  report: {cfg['report_streak']}",
         RED if sub1 else GREY),
    ]
    y = 0.893
    for txt, col in strip:
        fig.text(0.03, y, txt, color=col, fontsize=10.5, fontweight="bold", va="center")
        y -= 0.024
    xt = fig.text(0.03, y, "   |   ".join(cfg["strip_extra"]), color=MUTED, fontsize=9.3, va="center")
    rend = fig.canvas.get_renderer()
    while xt.get_fontsize() > 6.5 and xt.get_window_extent(rend).x1 > 0.975 * fig.bbox.width:
        xt.set_fontsize(xt.get_fontsize() - 0.3)          # keep the strip inside the figure
    parts = list(cfg["strip_extra"])
    while len(parts) > 1 and xt.get_window_extent(rend).x1 > 0.975 * fig.bbox.width:
        parts.pop()                                       # still too wide at the smallest size: drop the last item
        xt.set_text("   |   ".join(parts))

    # -------- main axes
    main = A["main"]
    prices = [L["price"] for L in main] + [live]
    lo, hi = min(prices) / 1.4, max(prices) * 1.4
    ax = fig.add_axes([0.075, 0.115, 0.555, 0.715], facecolor=BG)
    ax.set_yscale("log")
    ax.set_ylim(lo, hi)
    ax.set_xlim(0, 1)
    ax.set_xticks([])
    for s in ("top", "right", "bottom"):
        ax.spines[s].set_visible(False)
    ax.spines["left"].set_color(GREY)
    ticks = [t for t in (0.25, 0.5, 0.75, 1, 1.5, 2, 3, 4, 5, 7.5, 10, 15, 20, 30, 50, 75, 100) if lo <= t <= hi]
    ax.set_yticks(ticks)
    ax.set_yticklabels([f"{t:g}" if t >= 1 else f"{t:.2f}" for t in ticks], color=FG, fontsize=10)
    ax.yaxis.set_minor_formatter(matplotlib.ticker.NullFormatter())
    ax.set_ylabel("Price ($, log scale)", color=FG, fontsize=11)
    ax.tick_params(axis="y", colors=FG, which="both")

    def frac(p):
        return (math.log(p) - math.log(lo)) / (math.log(hi) - math.log(lo))

    # sellers-in-profit band
    sell = [L["price"] for L in main if L["type"] == "seller_basis" and L.get("sellable_now")]
    band_w = 0.03
    if sell:
        b0 = min(sell)
        ax.add_patch(Rectangle((0, b0), band_w, hi - b0, color=RED, alpha=0.30, lw=0))
        ax.add_patch(Rectangle((0, lo), band_w, b0 - lo, color=GREY, alpha=0.18, lw=0))
        if frac(b0) < 0.85:
            ymid = math.exp((math.log(b0) + math.log(hi)) / 2)
            ax.text(band_w / 2, ymid, "SELLERS IN PROFIT", rotation=90, color=FG, fontsize=8.5,
                    fontweight="bold", ha="center", va="center", alpha=0.9)
        if live < b0:
            ax.text(0.985, frac(b0) - 0.0, "", transform=ax.transAxes)

    # lines span the left of the axes; labels sit in their own column so no line ever crosses text
    LINE_X1, COL_X = 0.40, 0.47
    AX_H_IN = 0.715 * 10.6
    LINE_IN = 0.173  # inches per 9.6pt text line at linespacing 1.3
    items = []
    for L in main:
        t = L["type"]
        style = L.get("style")
        if t == "seller_basis":
            col, ls, lw = GOLD, "-", 2.2
        elif t == "gated_basis":
            col, ls, lw = GOLD, (0, (5, 3)), 1.8
        elif t == "rule" and style == "red_dashed":
            col, ls, lw = RED, (0, (6, 4)), 2.0
        else:
            col, ls, lw = GREY, (0, (1, 3)), 1.3
        if L.get("fi") == "inference":
            ls, lw = (0, (1, 3)), 1.3
        ax.hlines(L["price"], band_w, LINE_X1, colors=col, linestyles=ls, linewidth=lw, zorder=2)
        title = f"{fmt_px(L['price'])} — {L['label']}"
        if L.get("fi") == "inference":
            title += "  (inference)"
        if t == "gated_basis":
            title += "  [gated]"
        desc = textwrap.wrap(L["desc"], 62)
        items.append(dict(y=frac(L["price"]), col=col if col != GREY else GREY_TITLE, title=title,
                          tsize=11.5, tin=0.215, desc=desc, h=(0.215 + LINE_IN * len(desc) + 0.04) / AX_H_IN))

    # live price: what is in profit and what is underwater at this price
    holders = [L for L in main if L["type"] == "seller_basis" and L.get("sellable_now") and L.get("shares")]
    prof = [L for L in holders if L["price"] <= live]
    under = [L for L in holders if L["price"] > live]

    def hold_txt(Ls):
        return "; ".join(f"{fmt_sh(L['shares'])} sh {L.get('short', L['label'])} (basis {fmt_px(L['price'])})" for L in Ls)

    live_desc = ("In profit now (can sell): " + hold_txt(prof) + "." if prof
                 else "No sellable holder is in profit at this price.")
    if under:
        live_desc += "  Underwater: " + hold_txt(under) + "."
    if cfg.get("live_summary"):  # explicit override when auto in-profit/underwater text would mislead
        live_desc = cfg["live_summary"]
    if cfg.get("live_note"):
        live_desc += "  " + cfg["live_note"]
    ax.hlines(live, band_w, LINE_X1, colors=BLUE, linewidth=3.2, zorder=4)
    ldesc = textwrap.wrap(live_desc, 62)
    items.append(dict(y=frac(live), col=BLUE, title=f"▶ YOU ARE HERE — {fmt_px(live)}", tsize=14.5,
                      tin=0.29, desc=ldesc, h=(0.29 + LINE_IN * len(ldesc) + 0.04) / AX_H_IN))

    # too many labels for the axis height: shorten descriptions of the least important blocks (grey chart levels
    # first, then gold, never the live block) until the stack fits, instead of running into the footer
    def stack_h():
        return sum(d["h"] for d in items) + 0.012 * (len(items) - 1)
    for tier in (GREY_TITLE, GOLD):
        for keep in (1, 0):
            for d in sorted((d for d in items if d["col"] == tier and d["col"] != BLUE), key=lambda d: d["y"]):
                if stack_h() <= 0.99:
                    break
                if len(d["desc"]) > keep:
                    d["desc"] = d["desc"][:keep]
                    d["h"] = (d["tin"] + LINE_IN * len(d["desc"]) + 0.04) / AX_H_IN
    resolve_labels(items)
    for d in items:
        top = d["c"] + d["h"] / 2
        ax.text(COL_X, top, d["title"], transform=ax.transAxes, color=d["col"], fontsize=d["tsize"],
                fontweight="bold", va="top")
        ax.text(COL_X, top - d["tin"] / AX_H_IN, "\n".join(d["desc"]), transform=ax.transAxes, color=FG,
                fontsize=9.6, va="top", linespacing=1.3)
        # elbow connector: line end -> label centre line
        ty = top - 0.12 / AX_H_IN
        ax.plot([LINE_X1, LINE_X1 + 0.025, COL_X - 0.012], [d["y"], d["y"], ty], transform=ax.transAxes,
                color=d["col"], lw=1.0, alpha=0.85, solid_capstyle="round")

    # right column: both panels are sized from their own line counts, then stretched/shrunk to the axes height
    PAD_IN, LH_IN = 0.50, 0.148
    sup, dat = [], []  # sup: (gap, text, col, bold, size)   dat: (gap, when, text, col, bold, size)

    def S(txt, col=FG, bold=False, size=8.6, gap=0.0):
        sup.append((gap, txt, col, bold, size))

    S("Sells at ANY price:", GOLD, True)
    for t in cfg["any_price"]:
        for i, line in enumerate(textwrap.wrap(t, 68)):
            S(("- " if i == 0 else "  ") + line)
    if cfg.get("frozen"):
        S("Frozen (cannot issue):", RED, True, gap=0.3)
        for t in cfg["frozen"]:
            for i, line in enumerate(textwrap.wrap(t, 68)):
                S(("- " if i == 0 else "  ") + line)
    flt_txt = f"{fmt_sh(float_lo)}-{fmt_sh(float_sh)}" if float_lo else fmt_sh(float_sh)
    xw, pw = (12, 22) if float_lo else (8, 26)
    if cfg["curves"]:
        S(f"Max shares at price  (float {flt_txt}, ADV20 {fmt_sh(adv20)})", GOLD, True, gap=0.4)
        S(f"{'':<{pw}}{'price':>8}{'shares':>8}{'xfloat':>{xw}}{'xADV':>7}", MUTED)
    else:
        S(f"Share-count supply  (float {flt_txt}, ADV20 {fmt_sh(adv20)})", GOLD, True, gap=0.4)
    for c in cfg["curves"]:
        dollars = curve_dollars(c, today)
        tag = "LIVE" if c["live"] else "GATED"
        S(f"{c['name'][:34]}  [{tag}]  ${dollars/1e6:.2f}M", FG, True)
        for p in A["prices"]:
            if c.get("valid_below") and p >= c["valid_below"]:
                continue
            if dollars <= 0:
                continue
            sh = dollars / p
            xf = f"{sh/float_sh:.1f}-{sh/float_lo:.1f}x" if float_lo else f"{sh/float_sh:.1f}x"
            S(f"{'':<{pw}}{fmt_px(p):>8}{fmt_sh(sh):>8}{xf:>{xw}}{sh/adv20:>6.1f}x")
        if c.get("assumption"):
            for i, line in enumerate(textwrap.wrap(c["assumption"], 66)):
                S(("  * " if i == 0 else "    ") + line, MUTED, size=8)
    for k, fx in enumerate(cfg.get("fixed_supply", [])):
        S(f"Fixed: {fmt_sh(fx['shares'])} {fx['name']}", FG, gap=0.3 if k == 0 else 0.0)
        for line in textwrap.wrap(fx["note"], 64):
            S("  " + line, MUTED, size=8)
    if cfg["curves"]:
        S("Cap = theoretical maximum, not a forecast; xADV shows", MUTED, size=8, gap=0.3)
        S("how many normal sessions of volume that would take.", MUTED, size=8)


    for d in sorted(cfg["dates"], key=lambda d: d.get("date") or d.get("sort_date") or "9999"):
        if d["date"]:
            dd = dt.date.fromisoformat(d["date"])
            delta = (dd - today).days
            if delta < 0:
                continue
            when = f"{dd.strftime('%b %-d')} (+{delta}d)"
        else:
            when = d.get("when", "TBD")
        for i, line in enumerate(textwrap.wrap(d["text"], 54)):
            dat.append((0.0, when if i == 0 else None, line, FG, False, 8.6, 0.23))
    if A["off"]:
        dat.append((0.4, None, "Off-axis levels:", MUTED, True, 8.6, 0.03))
        for L in A["off"]:
            for i, line in enumerate(textwrap.wrap(f"{fmt_px(L['price'])} {L['label']}: {L['desc']}", 68)):
                dat.append((0.0, None, ("" if i == 0 else "  ") + line, MUTED, False, 8, 0.03))

    def need(lines):
        return PAD_IN + sum(1 + l[0] for l in lines) * LH_IN

    avail, gap_in = 0.715 * 10.6, 0.15
    hs, hd = need(sup), need(dat)
    tot = hs + hd
    if tot + gap_in > avail:
        sc = (avail - gap_in) / tot
        hs, hd = hs * sc, hd * sc
    else:
        sc = 1.0
        extra = avail - gap_in - tot
        hs, hd = hs + extra * hs / tot, hd + extra * hd / tot
    lh_in = LH_IN * sc
    top_y = 0.83

    def panel(h_in, y_top, title):
        a = fig.add_axes([0.655, y_top - h_in / 10.6, 0.335, h_in / 10.6], facecolor=PANEL)
        a.set_xticks([])
        a.set_yticks([])
        a.set_xlim(0, 1)
        a.set_ylim(0, 1)
        for s in a.spines.values():
            s.set_color(RED)
            s.set_linewidth(1.6)
        a.text(0.03, 1 - 0.12 / h_in, title, color=FG, fontsize=11, fontweight="bold", family="monospace", va="top")
        return a

    sp = panel(hs, top_y, "WHO CAN PRINT, HOW MUCH, VS LIQUIDITY")
    yi = 0.42
    for gap, txt, col, bold, size in sup:
        yi += gap * lh_in
        sp.text(0.03, 1 - yi / hs, txt, color=col, fontsize=size * min(1, sc + 0.1), family="monospace",
                fontweight="bold" if bold else "normal", va="top")
        yi += lh_in

    dp = panel(hd, top_y - (hs + gap_in) / 10.6, "CLOCK + OFF-AXIS LEVELS")
    yi = 0.42
    for gap, when, txt, col, bold, size, tx in dat:
        yi += gap * lh_in
        if when:
            dp.text(0.03, 1 - yi / hd, when, color=GOLD if col == FG else MUTED, fontsize=8.6 * min(1, sc + 0.1),
                    family="monospace", fontweight="bold", va="top")
        if txt:
            dp.text(tx, 1 - yi / hd, txt, color=col, fontsize=size * min(1, sc + 0.1), family="monospace",
                    fontweight="bold" if bold else "normal", va="top")
        yi += lh_in

    # -------- footer
    foot = cfg["price_basis_note"]
    fig.text(0.03, 0.062, foot, color=GOLD, fontsize=9.6, va="center")
    fig.text(0.03, 0.040,
             f"Chart-only levels = highs/closes of sessions > {SPIKE_MULT:.0f}x ADV20 (max {MAX_CHART_LEVELS}); live price from "
             f"quote feed {today.isoformat()}; " + ("supply, basis and dates from SEC filings (accessions in the config)."
                                                  if cfg.get("source_note") else
                                                  "supply, basis and dates from the report (not re-verified against filings)."),
             color=MUTED, fontsize=8.6, va="center")
    if flags:
        fig.text(0.03, 0.017, "CHECKS FAILED: " + " | ".join(flags), color=RED, fontsize=8.6, va="center")
    else:
        fig.text(0.03, 0.017, ("Checks passed: curve math matches report figures; ADV20 within 15% of report."
                               if cfg["curves"] else "Checks passed: ADV20 within 15% of report (no dollar-capped curves to check)."),
                 color=OK_GREEN, fontsize=8.6, va="center")

    fig.savefig(out, dpi=130, facecolor=BG)
    plt.close(fig)

    # stdout validation report
    print(f"[{cfg['ticker']}] live {live}  ADV20 calc {fmt_sh(adv20)} (report {fmt_sh(cfg['adv20_report'])})  "
          f"streak {A['streak']}")
    print(f"[{cfg['ticker']}] spike sessions: " + ", ".join(
        f"{b['date']} ({b['vol']/adv20:.0f}x)" for b in A["sessions"]))
    print(f"[{cfg['ticker']}] chart levels: " + ", ".join(f"{c['price']} {c['label']}" for c in A["chart"]))
    print(f"[{cfg['ticker']}] on-axis: " + ", ".join(fmt_px(L['price']) for L in A["main"]))
    print(f"[{cfg['ticker']}] off-axis: " + ", ".join(fmt_px(L['price']) for L in A["off"]))
    print(f"[{cfg['ticker']}] flags: {flags or 'none'}")
    return flags


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)
    ap.add_argument("--bars", required=True)
    ap.add_argument("--quote", required=True)
    ap.add_argument("--today", default=dt.date.today().isoformat())
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    cfg = json.load(open(a.config))
    render(cfg, load_bars(a.bars), json.load(open(a.quote)), dt.date.fromisoformat(a.today), a.out)

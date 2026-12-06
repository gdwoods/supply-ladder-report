"""Command bodies for fetch, check, validate, render and diff (the old `ladder-*` names are used internally)."""

import datetime as dt
import json

from .paths import company_dir
from .fetch import ladder_dir, ladder_fetch


def run(args, t: str) -> None:
    d = ladder_dir(t)
    as_of = dt.date.fromisoformat(args.as_of) if getattr(args, "as_of", None) else None
    if args.cmd == "ladder-fetch":
        meta = ladder_fetch(t, as_of=as_of, months=args.months, full=args.full)
        print(f"{t}: {len(meta['new'])} new of {meta['filings']} supply filings -> {d['base'] / 'passages.md'}")
        return
    if args.cmd == "ladder-check":
        from .checks import write_checks
        p = write_checks(d["base"] / "ledger.json")
        print(f"{t}: {p.read_text().splitlines()[1].split()[0]} checks -> {p}")
        return
    if args.cmd == "ladder-diff":
        from .diff import diff, print_diff
        got = json.loads((d["base"] / "config.json").read_text())
        print_diff(t, diff(got, json.loads(open(args.reference).read())))
        return
    from .ledger import check_file, rebase_report
    if args.cmd == "ladder-validate":
        _, issues = check_file(d["base"] / "ledger.json")
        for i in issues:
            print(f"  {i}")
        n_err = sum(i.level == "error" for i in issues)
        print(f"{t}: {n_err} errors, {len(issues) - n_err} warnings")
        raise SystemExit(1 if n_err else 0)
    from .emit import emit, load_bars
    ledger, issues = check_file(d["base"] / "ledger.json")
    for i in issues:
        print(f"  {i}")
    if any(i.level == "error" for i in issues) and not getattr(args, "skip_validate", False):
        raise SystemExit(f"{t}: ledger has errors; fix them (or pass --skip-validate)")
    if ledger.get("rebase_log"):
        (d["base"] / "rebase.md").write_text(rebase_report(ledger))
        print(f"{t}: {len(ledger['rebase_log'])} figures rebased to the as_of basis -> {d['base'] / 'rebase.md'}")
    bars = load_bars(d["base"] / "bars.csv")
    as_of = as_of or dt.date.fromisoformat(ledger["as_of"])
    def _j(name, default):
        q = d["base"] / name
        return json.loads(q.read_text()) if q.exists() else default
    meta = _j("fetch_meta.json", {})
    extras = {"xbrl": _j("xbrl.json", {}), "filing_list": meta.get("filing_list", []), "foreign": meta.get("foreign"),
              "raise_candidates": _j("raise_candidates.json", []), "insiders": _j("insiders.json", [])}
    cfg = emit(ledger, bars, as_of, extras)
    if "verification" not in ledger:
        print(f"{t}: WARNING ledger not verified yet (run `ladder verify`)")
    still = ledger.get("open_items", [])
    if still:
        print(f"{t}: {len(still)} open items in the ledger (review before delivering)")
    (d["base"] / "config.json").write_text(json.dumps(cfg, indent=1))
    # vendor-bar sanity: a session with huge volume but a flat close often includes extended-hours prints
    prior = [b for b in bars if b["date"] < as_of.isoformat()]
    for i in range(max(1, len(prior) - 20), len(prior)):
        win = [x["vol"] for x in prior[max(0, i - 20):i]]
        med = sum(win) / len(win) if win else 0   # mean of the prior 20 sessions
        chg = abs(prior[i]["close"] / prior[i - 1]["close"] - 1)
        if med and prior[i]["vol"] > 5 * med and chg < 0.05:
            print(f"  FLAG suspect volume {prior[i]['date']}: {prior[i]['vol']:,.0f} sh ({prior[i]['vol']/med:.1f}x the 20-day mean) "
                  f"on a {chg:.1%} move; vendor bar may include extended-hours prints. ADV20 and the os-vs-volume "
                  f"check use it.")
    print(f"{t}: config -> {d['base'] / 'config.json'} ({len(cfg['levels'])} levels, {len(cfg['curves'])} curves)")
    if args.no_render:
        return
    from .render import render
    today = dt.date.fromisoformat(args.today) if args.today else as_of
    day = [b for b in bars if b["date"] == today.isoformat()]
    prev = [b for b in bars if b["date"] < today.isoformat()][-1]["close"]
    if getattr(args, "price", None):    # e.g. a pre-market or vendor quote that yfinance doesn't carry
        quote = {"lastPrice": args.price, "volume": args.volume or 0.0, "changePercent": 100 * (args.price / prev - 1)}
    elif day:
        quote = {"lastPrice": day[0]["close"], "volume": day[0]["vol"], "changePercent": 100 * (day[0]["close"] / prev - 1)}
    elif today == dt.date.today():
        import yfinance as yf          # no bar yet today: use the live quote
        fi = yf.Ticker(t).fast_info
        quote = {"lastPrice": float(fi.last_price), "volume": float(fi.last_volume or 0),
                 "changePercent": 100 * (float(fi.last_price) / prev - 1)}
    else:
        raise SystemExit(f"no bar for {today}; pass --today with a session date")
    (d["base"] / "quote.json").write_text(json.dumps(quote))
    charts = company_dir(t) / "charts"
    charts.mkdir(parents=True, exist_ok=True)
    from .render_plain import render_plain
    flags = []
    for theme in getattr(args, "themes", "light").split(","):   # first theme gets the unsuffixed file names
        sfx = "" if theme == getattr(args, "themes", "light").split(",")[0] else "_" + theme
        out = charts / f"ladder{sfx}_{today.isoformat()}.png"
        flags = render(cfg, bars, quote, today, out, theme=theme)
        print(f"{t}: detailed view ({theme}) -> {out}")
        out2 = charts / f"ladder_plain{sfx}_{today.isoformat()}.png"
        render_plain(cfg, bars, quote, today, out2, theme=theme)
        print(f"{t}: trader view ({theme}) -> {out2}")
    for f in flags:
        print("  FLAG", f)

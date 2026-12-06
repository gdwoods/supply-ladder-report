"""Light fetch for the supply ladder: only the filings that move supply, plus bars, then a keyword prefilter.

Writes TICKER/ladder/:
  filings/<filed>_<form>_<accession>.txt   main document + exhibits as text (cached by accession)
  passages.md                               keyword windows from filings not yet in the ledger (what the extractor reads)
  xbrl.json                                 cover shares, public float, cash from XBRL (latest on or before as_of)
  bars.csv                                  daily bars, split-adjusted, through as_of (or today)
"""

from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path

from . import sec
from .paths import company_dir

SUPPLY_FORMS = (
    "S-1", "S-1/A", "S-3", "S-3/A", "F-1", "F-1/A", "F-3", "F-3/A", "S-1MEF", "S-3MEF",
    "424B1", "424B2", "424B3", "424B4", "424B5", "424B7", "EFFECT",
    "DEF 14A", "PRE 14A", "DEFA14A", "DEF 14C", "PRE 14C",
    "SC 13G", "SC 13G/A", "SC 13D", "SC 13D/A", "SCHEDULE 13G", "SCHEDULE 13G/A", "SCHEDULE 13D", "SCHEDULE 13D/A",
    "8-K", "8-K/A", "6-K", "6-K/A", "10-Q", "10-K", "20-F", "10-K/A", "20-F/A",
)
SHELF_FORMS = ("S-3", "S-3/A", "F-3", "F-3/A", "EFFECT")
SHELF_MONTHS = 40
# 8-K items that change supply or listing status
ITEMS = ("1.01", "2.03", "3.01", "3.02", "3.03", "5.03", "5.07", "8.01")
PERIODIC = ("10-Q", "10-K", "20-F", "10-K/A", "20-F/A")

KEYWORDS = [
    r"pre-?funded", r"warrants? to purchase", r"exercise price", r"conversion price", r"purchase price",
    r"offering price", r"public offering", r"at[- ]the[- ]market", r"sales agreement", r"equity (line|purchase)",
    r"I\.B\.6", r"baby shelf", r"public float", r"non-?affiliates?", r"aggregate market value",
    r"standstill", r"lock-?up", r"shall not .{0,40}(issue|file|register)", r"reverse (stock )?split", r"share consolidation",
    r"bid price", r"listing rule", r"5550|5810|5450", r"delist", r"hearings? panel", r"market value of listed",
    r"stockholders.? equity requirement", r"shares (of common stock |of class a )?(were |are )?(issued and )?outstanding",
    r"registration rights", r"resale registration", r"rule 144", r"regulation s", r"private placement",
    r"securities purchase agreement", r"convertible (note|debenture|preferred)", r"reset", r"alternate cashless",
    r"beneficial(ly)? own", r"blocker", r"cash and cash equivalents", r"net cash used in operating",
]
KW = re.compile("|".join(KEYWORDS), re.I)
WIN = 450
CAP_DEFAULT, CAP_BIG = 7000, 14000


def ladder_dir(ticker: str) -> dict[str, Path]:
    base = company_dir(ticker) / "ladder"
    d = {"base": base, "filings": base / "filings"}
    for p in d.values():
        p.mkdir(parents=True, exist_ok=True)
    return d


def select_filings(subs: dict, as_of: dt.date, months: int) -> list[dict]:
    lo = (as_of - dt.timedelta(days=int(months * 30.5))).isoformat()
    lo_shelf = (as_of - dt.timedelta(days=int(SHELF_MONTHS * 30.5))).isoformat()   # shelves live 3 years
    fs = [f for f in sec.recent_filings(subs, SUPPLY_FORMS) if f["filed"] <= as_of.isoformat()
          and (lo <= f["filed"] or (f["form"] in SHELF_FORMS and lo_shelf <= f["filed"]))]
    out, periodic_kept = [], set()
    for f in fs:  # newest first
        if f["form"].startswith("8-K") and not any(i in (f.get("items") or "") for i in ITEMS):
            continue
        if f["form"] in PERIODIC:
            kind = "annual" if f["form"] in ("10-K", "20-F", "10-K/A", "20-F/A") else "q"
            if kind in periodic_kept:
                continue
            periodic_kept.add(kind)
        out.append(f)
    return out


def fetch_text(cik: int, f: dict, dest: Path) -> Path:
    p = dest / f"{f['filed']}_{f['form'].replace('/', '').replace(' ', '')}_{f['accession']}.txt"
    if p.exists() and p.stat().st_size > 0:
        return p
    parts = [f"# {f['form']} filed {f['filed']} accession {f['accession']} items {f.get('items') or '-'}\n"]
    try:
        parts.append(sec.html_to_text(sec._get(sec.filing_url(cik, f)).text))
    except Exception as e:  # noqa: BLE001
        parts.append(f"[main document not retrieved: {e}]")
    if f["form"].startswith(("8-K", "6-K", "S-1", "F-1", "S-3", "F-3")):   # registration exhibits: EX-1.1, EX-4.x
        try:
            for u in sec.filing_exhibits(cik, f):
                if u.lower().endswith(".pdf"):
                    continue
                parts.append(f"\n\n## Exhibit {u.rsplit('/', 1)[-1]}\n")
                parts.append(sec.html_to_text(sec._get(u).text))
        except Exception as e:  # noqa: BLE001
            parts.append(f"[exhibits not retrieved: {e}]")
    p.write_text("\n".join(parts))
    return p


def passages(text: str, cap: int) -> str:
    spans = []
    for m in KW.finditer(text):
        a, b = max(0, m.start() - WIN), min(len(text), m.end() + WIN)
        if spans and a <= spans[-1][1]:
            spans[-1][1] = max(spans[-1][1], b)
        else:
            spans.append([a, b])
    out, n = [], 0
    for a, b in spans:
        chunk = re.sub(r"\s+", " ", text[a:b]).strip()
        if n + len(chunk) > cap:
            out.append("[... truncated; grep the full file for more ...]")
            break
        out.append(f"[@{a}] {chunk}")
        n += len(chunk)
    return "\n\n".join(out)


def xbrl_facts(cik: int, as_of: dt.date) -> dict:
    try:
        facts = sec.company_facts(cik)["facts"]
    except Exception as e:  # noqa: BLE001
        return {"error": str(e)}
    want = {
        "shares_outstanding_cover": ("dei", "EntityCommonStockSharesOutstanding"),
        "public_float_usd": ("dei", "EntityPublicFloat"),
        "cash": ("us-gaap", "CashAndCashEquivalentsAtCarryingValue"),
        "cash_ifrs": ("ifrs-full", "CashAndCashEquivalents"),
        "op_cash_flow": ("us-gaap", "NetCashProvidedByUsedInOperatingActivities"),
        "shares_authorized": ("us-gaap", "CommonStockSharesAuthorized"),
    }
    out = {}
    for k, (ns, tag) in want.items():
        units = facts.get(ns, {}).get(tag, {}).get("units", {})
        rows = [r | {"unit": u} for u, rs in units.items() for r in rs if r.get("filed", "9999") <= as_of.isoformat()]
        if rows:
            r = max(rows, key=lambda r: (r.get("end", ""), r.get("filed", "")))
            out[k] = {"value": r["val"], "end": r.get("end"), "start": r.get("start"), "form": r.get("form"),
                      "accession": r.get("accn"), "unit": r["unit"]}
    return out


def fetch_bars(ticker: str, as_of: dt.date, dest: Path) -> Path:
    import yfinance as yf
    end = max(as_of, dt.date.today()) + dt.timedelta(days=1)
    h = yf.Ticker(ticker).history(start=(as_of - dt.timedelta(days=150)).isoformat(), end=end.isoformat(),
                                  auto_adjust=False, actions=False)
    p = dest / "bars.csv"
    pin = dest / "bars_source.json"
    if pin.exists() and p.exists():
        # bars pulled by hand from another vendor (split-day gap, VWAP column): never overwrite them silently
        print(f"  BARS: keeping {p.name} (source pinned in {pin.name}); delete {pin.name} to refetch from yfinance, "
              f"or append the newest sessions from the pinned vendor.")
        return p
    if len(h) < MIN_BARS:
        # yfinance sometimes returns only the split-day bar after a reverse split (WCT 2026-11-09)
        have = len(p.read_text().splitlines()) - 1 if p.exists() else 0
        print(f"  BARS: yfinance returned {len(h)} bars for {ticker} (fewer than {MIN_BARS}); "
              f"{'keeping the existing bars.csv (' + str(have) + ' rows)' if have >= MIN_BARS else 'bars.csv not usable'}. "
              f"Pull split-adjusted daily aggregates from Massive or Tradier into bars.csv "
              f"(date,volume,high,low,close[,vwap]) and note the source in bars_source.json.")
        if have >= MIN_BARS:
            return p
    rth = _rth_volume(yf, ticker)
    adj = []
    with open(p, "w") as f:
        f.write("date,volume,high,low,close\n")
        for d, r in h.iterrows():
            day, vol = d.date().isoformat(), int(r.Volume)
            rv = rth.get(day)
            if rv and vol > EXT_HOURS_MULT * rv:      # daily bar polluted by extended-hours prints
                adj.append({"date": day, "vendor_volume": vol, "regular_session_volume": rv})
                vol = rv
            f.write(f"{day},{vol},{r.High:.4f},{r.Low:.4f},{r.Close:.4f}\n")
    sec.save_json(adj, dest / "bars_adjustments.json")
    for a in adj:
        print(f"  bars: {a['date']} volume {a['vendor_volume']:,} -> {a['regular_session_volume']:,} "
              f"(regular session only; vendor daily bar included extended hours)")
    return p


EXT_HOURS_MULT = 3.0
MIN_BARS = 25


def _rth_volume(yf, ticker: str) -> dict[str, int]:
    """Regular-session (09:30-16:00 ET) volume per day from 5-minute bars, last ~60 days."""
    try:
        h = yf.Ticker(ticker).history(period="60d", interval="5m", prepost=False)
        return {str(k): int(v) for k, v in h["Volume"].groupby(h.index.date).sum().items()}
    except Exception:  # noqa: BLE001
        return {}


def raise_candidates(fs: list[dict], fdir: Path, as_of: dt.date) -> list[dict]:
    """Net (else gross) proceeds sentences from offering filings: 424B, 8-K 3.02/8.01, 6-K. Auto-extracted, cited."""
    from .company import proceeds_from_text
    out = []
    for f in fs:
        form, items = f["form"], f.get("items") or ""
        if not (form in ("424B1", "424B2", "424B4", "424B5", "424B7") or form.startswith("6-K")
                or (form.startswith("8-K") and ("3.02" in items or "8.01" in items or "1.01" in items))):
            continue
        p = fdir / f"{f['filed']}_{form.replace('/', '').replace(' ', '')}_{f['accession']}.txt"
        if not p.exists():
            continue
        amend = form.endswith("/A")
        txt = p.read_text(errors="ignore")
        if re.search(r"at[- ]the[- ]market offering|sales agent|equity distribution agreement", txt[:60000], re.I) \
                and form.startswith("424B5"):
            continue                      # ATM prospectus: the amount is the program size, not money raised
        hit = proceeds_from_text(txt, amendment=amend, filed=dt.date.fromisoformat(f["filed"]))
        if hit:
            out.append({"date": f["filed"], "form": form, "accession": f["accession"], "basis": hit[0],
                        "amount": hit[1], "quote": hit[2][:240], "amendment": amend})
    # one per offering: 424B and the closing 8-K/6-K of the same deal usually sit within a week; keep the net one.
    # An amendment (6-K/A, 8-K/A) replaces the same-form original from the prior 60 days.
    out.sort(key=lambda r: r["date"])
    keep = []
    for r in out:
        if r.get("amendment"):
            base = r["form"][:-2]
            prev = [k for k in keep if k["form"] == base and
                    0 <= (dt.date.fromisoformat(r["date"]) - dt.date.fromisoformat(k["date"])).days <= 60]
            if prev:
                keep[keep.index(prev[-1])] = r | {"replaces": prev[-1]["accession"], "date": prev[-1]["date"],
                                                  "amended_on": r["date"]}   # the raise happened on the original date
                continue
        if keep and (dt.date.fromisoformat(r["date"]) - dt.date.fromisoformat(keep[-1]["date"])).days <= 7:
            if keep[-1]["basis"] == "gross" and r["basis"] == "net":
                keep[-1] = r
            continue
        keep.append(r)
    return keep


def fetch_form4(cik: int, subs: dict, as_of: dt.date, dest: Path, months: int = 12) -> list[dict]:
    """Parse every Form 4 / 4/A filed for this issuer in the last `months` (raw ownership XML, cached)."""
    from .company import parse_form4
    lo = (as_of - dt.timedelta(days=int(months * 30.5))).isoformat()
    cache = dest / "form4"
    cache.mkdir(exist_ok=True)
    trades = []
    for f in sec.recent_filings(subs, ("4", "4/A")):
        if not (lo <= f["filed"] <= as_of.isoformat()):
            continue
        raw = f["doc"].split("/")[-1]                     # primaryDocument is the XSL-rendered path
        p = cache / f"{f['accession']}.xml"
        try:
            if not p.exists():
                p.write_bytes(sec._get(f"{sec._archive_base(cik, f['accession'])}/{raw}").content)
            for t in parse_form4(p.read_text(errors="ignore")):
                trades.append(t | {"accession": f["accession"], "filed": f["filed"], "form": f["form"]})
        except Exception as e:  # noqa: BLE001
            trades.append({"accession": f["accession"], "error": str(e)[:120]})
    return trades


def ladder_fetch(ticker: str, as_of: dt.date | None = None, months: int = 18, full: bool = False) -> dict:
    as_of = as_of or dt.date.today()
    d = ladder_dir(ticker)
    cik, title = sec.cik_for(ticker)
    subs = sec.submissions(cik)
    fs = select_filings(subs, as_of, months)
    ledger_p = d["base"] / "ledger.json"
    seen = set(json.loads(ledger_p.read_text()).get("accessions_seen", [])) if ledger_p.exists() and not full else set()
    new = [f for f in fs if f["accession"] not in seen]
    xb = xbrl_facts(cik, as_of)
    sec.save_json(xb, d["base"] / "xbrl.json")
    bars = fetch_bars(ticker, as_of, d["base"])
    out = [f"# {ticker} ({title}) supply passages, as_of {as_of}, CIK {cik}",
           f"{len(new)} new filings of {len(fs)} in the {months}-month window "
           f"({len(fs) - len(new)} already in the ledger).",
           "", "## XBRL (latest filed on or before as_of)", "```json", json.dumps(xb, indent=1), "```"]
    for f in new:  # newest first
        p = fetch_text(cik, f, d["filings"])
        cap = CAP_BIG if f["form"] in PERIODIC or f["form"].startswith(("S-1", "F-1", "424B", "DEF", "PRE")) else CAP_DEFAULT
        out += ["", f"## {f['form']} {f['filed']} {f['accession']} items={f.get('items') or '-'}",
                f"file: {p.relative_to(company_dir(ticker))}", "", passages(p.read_text(), cap)]
    (d["base"] / "passages.md").write_text("\n".join(out))
    sec.save_json(raise_candidates(fs, d["filings"], as_of), d["base"] / "raise_candidates.json")
    sec.save_json(fetch_form4(cik, subs, as_of, d["base"]), d["base"] / "insiders.json")
    meta = {"ticker": ticker, "name": title, "cik": cik, "as_of": as_of.isoformat(), "filings": len(fs),
            "new": [f["accession"] for f in new], "bars": str(bars),
            "foreign": any(f["form"] in ("20-F", "6-K", "F-1", "F-3") for f in fs),
            "filing_list": [{k: f.get(k) for k in ("form", "filed", "accession", "items")} for f in fs]}
    sec.save_json(meta, d["base"] / "fetch_meta.json")
    return meta

"""Company-level facts for the ladder: pro forma cash, raise cadence, authorized-share headroom, insider trades.

All deterministic. Inputs are the ledger (cited facts), xbrl.json, the fetched filing list (fetch_meta.json),
raise_candidates.json (net-proceeds sentences pulled from offering filings) and insiders.json (parsed Form 4s).
Each result carries its sources and how old its inputs are.
"""

from __future__ import annotations

import datetime as dt
import re
import xml.etree.ElementTree as ET

RAISE_FORMS = ("424B1", "424B2", "424B4", "424B5", "424B7")      # 424B3 is a resale prospectus, not a raise
RAISE_8K_ITEMS = ("3.02",)                                        # unregistered sale of equity
STALE_DAYS = 90


def _v(x):
    return x.get("value") if isinstance(x, dict) else x


def _d(s: str) -> dt.date:
    return dt.date.fromisoformat(s[:10])


# ---------------------------------------------------------------- raises
def raise_events(filings: list[dict], ledger: dict, as_of: dt.date, candidates: list[dict] | None = None) -> list[dict]:
    """Capital raises: ledger `raises`, 424B prospectus supplements, 8-K item 3.02, and filings with a proceeds sentence
    (how 6-K filers announce raises), deduped within 7 days."""
    ev = [{"date": r["date"], "source": r.get("accession"), "form": "ledger"} for r in ledger.get("raises", []) if r.get("date")]
    ev += [{"date": c["date"], "source": c["accession"], "form": c["form"]} for c in (candidates or [])]
    for f in filings:
        form = f.get("form", "")
        if form in RAISE_FORMS or (form.startswith("8-K") and any(i in (f.get("items") or "") for i in RAISE_8K_ITEMS)):
            ev.append({"date": f["filed"], "source": f["accession"], "form": form})
    ev = [e for e in ev if e["date"] <= as_of.isoformat()]
    ev.sort(key=lambda e: e["date"])
    out = []
    for e in ev:
        if out and (_d(e["date"]) - _d(out[-1]["date"])).days <= 7:
            continue
        out.append(e)
    return out


def raise_cadence(events: list[dict], as_of: dt.date) -> dict:
    def n(days):
        return sum(1 for e in events if (as_of - _d(e["date"])).days <= days)
    last = events[-1] if events else None
    return {"raises_12m": n(365), "raises_24m": n(730),
            "last_date": last["date"] if last else None,
            "days_since_last": (as_of - _d(last["date"])).days if last else None,
            "last_source": last["source"] if last else None}


# ---------------------------------------------------------------- pro forma cash
def cash_bridge(ledger: dict, xbrl: dict, candidates: list[dict], as_of: dt.date) -> dict | None:
    """Reported cash + net proceeds of raises after the balance-sheet date - burn since then."""
    rep = None
    c = ledger.get("cash") or {}
    if c.get("reported") and c.get("reported_date"):
        rep = {"value": _v(c["reported"]), "date": c["reported_date"], "source": c.get("accession") or "ledger"}
    for k in ("cash", "cash_ifrs"):
        x = (xbrl or {}).get(k)
        if x and x.get("end") and (rep is None or x["end"] > rep["date"]):
            rep = {"value": x["value"], "date": x["end"], "source": x.get("accession") or "XBRL"}
    if not rep or rep["value"] is None:
        return None
    since = rep["date"]
    lines = []
    ledger_raises = [r for r in ledger.get("raises", []) if r.get("date", "") > since and r.get("date", "") <= as_of.isoformat()]
    if ledger_raises:
        for r in ledger_raises:
            amt, basis = (_v(r.get("net")), "net") if _v(r.get("net")) else (_v(r.get("gross")), "gross")
            if amt:
                lines.append({"date": r["date"], "amount": float(amt), "basis": basis, "source": r.get("accession"),
                              "quote": r.get("quote"), "auto": False})
    else:
        for r in candidates:
            if since < r["date"] <= as_of.isoformat():
                lines.append({"date": r["date"], "amount": r["amount"], "basis": r["basis"], "source": r["accession"],
                              "quote": r["quote"], "auto": True})
    burn_q = _v(ledger.get("burn_qtr"))
    months = (as_of - _d(since)).days / 30.44
    burn = (burn_q / 3.0) * months if burn_q else None
    raised = sum(x["amount"] for x in lines)
    est = rep["value"] + raised - (burn or 0)
    age = (as_of - _d(since)).days
    return {"reported": rep["value"], "reported_date": since, "reported_source": rep["source"], "age_days": age,
            "stale": age > STALE_DAYS, "raises": lines, "raised": raised,
            "burn_per_month": burn_q / 3.0 if burn_q else None, "months": round(months, 1), "burn": burn,
            "estimate": est, "runway_months": (est / (burn_q / 3.0)) if burn_q and est > 0 else (0.0 if burn_q else None)}


PROCEEDS = re.compile(r"(net|gross) proceeds[^.$]{0,160}?(?:of|were|was|be|approximately|totaled|totalling|about|of approximately)?"
                      r"[^.$]{0,40}?(?:US)?\$\s?([\d,]+(?:\.\d+)?)\s*(million|billion|thousand)?", re.I)


AMOUNT = re.compile(r"(?:US)?\$\s?([\d,]+(?:\.\d+)?)\s*(million|billion|thousand)?", re.I)


def _amt(m) -> float:
    return float(m.group(1).replace(",", "")) * {"million": 1e6, "billion": 1e9, "thousand": 1e3}.get((m.group(2) or "").lower(), 1.0)


MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December"
DATE_RX = re.compile(rf"\b({MONTHS})\s+(\d{{1,2}}),\s+(\d{{4}})")
HISTORY_DAYS = 120


def _dated_before(t: str, pos: int, filed: dt.date | None) -> bool:
    """True when the nearest full date in the 1,200 chars before `pos` is more than HISTORY_DAYS before the filing,
    i.e. the sentence recounts an old raise (restated notes, a share-capital history), not a new one."""
    if not filed:
        return False
    ds = list(DATE_RX.finditer(t[max(0, pos - 1200):pos]))
    if not ds:
        return False
    m = ds[-1]
    try:
        d = dt.datetime.strptime(f"{m.group(1)} {m.group(2)} {m.group(3)}", "%B %d %Y").date()
    except ValueError:
        return False
    return (filed - d).days > HISTORY_DAYS


def proceeds_from_text(text: str, amendment: bool = False, filed: dt.date | None = None) -> tuple[str, float, str] | None:
    """First 'net proceeds ... $X' sentence (else gross). Returns (basis, dollars, quote).
    For an amendment that corrects a figure ("incorrectly stated $A instead of $B"), the corrected (last) amount wins."""
    import html as _html
    best = None
    t = re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", " ", text)))
    if amendment:
        m = re.search(r"(net|gross) proceeds(?:[^.]|\.(?=\d)){0,300}", t, re.I)   # a decimal point doesn't end the sentence
        if m:
            amts = [a for a in AMOUNT.finditer(m.group(0)) if 1e5 <= _amt(a) <= 5e9]
            if amts:
                return (m.group(1).lower(), _amt(amts[-1]), m.group(0)[:240])
    for m in PROCEEDS.finditer(t):
        num = float(m.group(2).replace(",", ""))
        mult = {"million": 1e6, "billion": 1e9, "thousand": 1e3}.get((m.group(3) or "").lower(), 1.0)
        amt = num * mult
        if amt < 1e5 or amt > 5e9 or _dated_before(t, m.start(), filed):
            continue
        cand = (m.group(1).lower(), amt, t[max(0, m.start() - 20): m.end() + 20].strip())
        if cand[0] == "net":
            return cand
        best = best or cand
    return best


# ---------------------------------------------------------------- authorized headroom
RESERVE_KINDS = ("warrant", "prefunded_warrant", "convertible", "preferred")


def authorized_headroom(ledger: dict, xbrl: dict, os_sh: float) -> dict | None:
    sh = ledger.get("shares", {})
    auth, src, date = _v(sh.get("authorized")), (sh.get("authorized") or {}).get("accession") if isinstance(sh.get("authorized"), dict) else None, None
    if not auth:
        x = (xbrl or {}).get("shares_authorized")
        if x and x["value"] > os_sh:          # a value below shares outstanding is stale (pre-split or pre-IPO)
            auth, src, date = x["value"], x.get("accession"), x.get("end")
    if not auth:
        return None
    reserved = sum(_v(l.get("shares")) or 0 for l in ledger.get("lots", [])
                   if l.get("kind") in RESERVE_KINDS and not l.get("reference_only"))
    free = auth - os_sh - reserved
    return {"authorized": auth, "outstanding": os_sh, "reserved": reserved, "headroom": free,
            "headroom_x_os": free / os_sh if os_sh else None, "source": src, "as_of": date,
            "tight": free < 0.25 * os_sh}


# ---------------------------------------------------------------- insiders (Form 4)
CODES = {"P": "open-market buy", "S": "open-market sale", "A": "grant", "M": "option exercise", "F": "tax withholding",
         "C": "conversion", "G": "gift", "D": "disposition to issuer", "J": "other", "X": "warrant exercise"}


def parse_form4(xml_text: str) -> list[dict]:
    root = ET.fromstring(xml_text.encode() if isinstance(xml_text, str) else xml_text)

    def g(el, path):
        x = el.find(path)
        return x.text.strip() if x is not None and x.text else None
    owners = []
    for o in root.findall("reportingOwner"):
        rel = o.find("reportingOwnerRelationship")
        role = []
        if rel is not None:
            if (g(rel, "isDirector") or "") in ("1", "true"):
                role.append("director")
            if (g(rel, "isOfficer") or "") in ("1", "true"):
                role.append(g(rel, "officerTitle") or "officer")
            if (g(rel, "isTenPercentOwner") or "") in ("1", "true"):
                role.append("10% owner")
        owners.append({"name": g(o, "reportingOwnerId/rptOwnerName"), "role": ", ".join(role) or "other"})
    out = []
    for t in root.findall("nonDerivativeTable/nonDerivativeTransaction"):
        sh = g(t, "transactionAmounts/transactionShares/value")
        if not sh:
            continue
        pr = g(t, "transactionAmounts/transactionPricePerShare/value")
        out.append({"owner": owners[0]["name"] if owners else None, "role": owners[0]["role"] if owners else None,
                    "date": g(t, "transactionDate/value"), "code": g(t, "transactionCoding/transactionCode"),
                    "shares": float(sh), "price": float(pr) if pr else None,
                    "ad": g(t, "transactionAmounts/transactionAcquiredDisposedCode/value"),
                    "after": float(g(t, "postTransactionAmounts/sharesOwnedFollowingTransaction/value") or 0)})
    return out


def _split_factor_after(splits: list[dict], date: str) -> float:
    f = 1.0
    for s in splits:
        if s.get("status") == "effected" and s.get("date") and s["date"] > date:
            r = s.get("ratio")
            n = float(r) if isinstance(r, (int, float)) else max([float(x) for x in re.findall(r"\d+", str(r)) if x != "1"] or [1])
            f *= n
    return f


def insider_summary(trades: list[dict], splits: list[dict], as_of: dt.date, foreign: bool,
                    deal_prices: list[float] | None = None) -> dict:
    if foreign and not trades:
        return {"foreign": True, "note": "Foreign private issuer: insiders don't file Form 4"}
    rows = []
    for t in trades:
        if not t.get("date") or t["date"] > as_of.isoformat() or (as_of - _d(t["date"])).days > 365:
            continue
        f = _split_factor_after(splits, t["date"])
        rows.append(t | {"shares_adj": t["shares"] / f, "price_adj": (t["price"] * f) if t.get("price") else None})
    deal = [r for r in rows if r["code"] == "P" and r.get("price_adj") and any(
        abs(r["price_adj"] - p) / p < 0.02 for p in (deal_prices or []) if p)]
    buys = [r for r in rows if r["code"] == "P" and r not in deal]
    sells = [r for r in rows if r["code"] == "S"]

    def tot(rs):
        return {"count": len(rs), "shares": sum(r["shares_adj"] for r in rs),
                "dollars": sum(r["shares"] * (r["price"] or 0) for r in rs),
                "names": sorted({r["owner"] for r in rs if r.get("owner")})[:4],
                "last": max((r["date"] for r in rs), default=None)}
    return {"foreign": False, "window_days": 365, "buys": tot(buys), "sells": tot(sells), "deal_buys": tot(deal),
            "other": len(rows) - len(buys) - len(sells), "filings": len({(t.get("owner"), t.get("date")) for t in rows})}

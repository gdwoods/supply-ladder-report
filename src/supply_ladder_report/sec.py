"""Minimal SEC EDGAR client: ticker->CIK, filing index, XBRL company facts, document downloads.

SEC asks for a descriptive User-Agent with contact info. Set it with `ladder init`
(or SEC_USER_AGENT), e.g. "Your Name you@example.com". There is no default: every user identifies themselves.
"""

import json
import os
import re
import time
from pathlib import Path

import requests

from .config import get

_session = requests.Session()
_session.headers.update({"Accept-Encoding": "gzip, deflate"})
_last_call = 0.0


def _get(url: str) -> requests.Response:
    # SEC fair-access limit is 10 req/s; stay well under it.
    global _last_call
    _session.headers["User-Agent"] = get("sec_user_agent", required=True)
    wait = 0.15 - (time.monotonic() - _last_call)
    if wait > 0:
        time.sleep(wait)
    resp = _session.get(url, timeout=60)
    _last_call = time.monotonic()
    resp.raise_for_status()
    return resp


def cik_for(ticker: str) -> tuple[int, str]:
    data = _get("https://www.sec.gov/files/company_tickers.json").json()
    for row in data.values():
        if row["ticker"].upper() == ticker.upper():
            return int(row["cik_str"]), row["title"]
    raise LookupError(f"{ticker} not found in SEC ticker list (non-SEC filer?)")


def submissions(cik: int) -> dict:
    return _get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json").json()


def company_facts(cik: int) -> dict:
    return _get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json").json()


def recent_filings(subs: dict, forms: tuple[str, ...]) -> list[dict]:
    r = subs["filings"]["recent"]
    out = []
    for i, form in enumerate(r["form"]):
        if form in forms:
            out.append(
                {
                    "form": form,
                    "filed": r["filingDate"][i],
                    "period": r["reportDate"][i],
                    "accession": r["accessionNumber"][i],
                    "doc": r["primaryDocument"][i],
                    "items": r.get("items", [""] * len(r["form"]))[i],
                }
            )
    return out


def _archive_base(cik: int, accession: str) -> str:
    return f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}"


def filing_url(cik: int, f: dict) -> str:
    return f"{_archive_base(cik, f['accession'])}/{f['doc']}"


def filing_exhibits(cik: int, f: dict) -> list[str]:
    """Return URLs of the exhibit documents (earnings releases, letters, transcripts) in a filing.

    Exhibit naming varies by filing agent (ex99-1.htm, irenreportsfy26results.htm, ...), so take
    every HTML/PDF document except the cover 8-K, XBRL viewer pages and index files.
    """
    idx = _get(f"{_archive_base(cik, f['accession'])}/index.json").json()
    names = [it["name"] for it in idx["directory"]["item"]]
    return [
        f"{_archive_base(cik, f['accession'])}/{n}"
        for n in names
        if n.lower().endswith((".htm", ".html", ".pdf"))
        and n != f["doc"]
        and not re.match(r"(R\d+\.htm|.*-index(-headers)?\.html)$", n)
    ]


def download(url: str, dest: Path) -> Path:
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    dest.write_bytes(_get(url).content)
    return dest


def html_to_text(html: str) -> str:
    """Crude but dependency-free HTML -> text, good enough for reading filings."""
    html = re.sub(r"(?is)<(script|style|ix:header).*?</\1>", " ", html)
    html = re.sub(r"(?i)<br\s*/?>|</(p|div|tr|li|h\d)>", "\n", html)
    html = re.sub(r"(?i)</t[dh]>", " | ", html)
    text = re.sub(r"<[^>]+>", " ", html)
    for ent, ch in (("&nbsp;", " "), ("&#160;", " "), ("&amp;", "&"), ("&#8217;", "'"), ("&#8220;", '"'),
                    ("&#8221;", '"'), ("&#8212;", "-"), ("&#8211;", "-"), ("&lt;", "<"), ("&gt;", ">")):
        text = text.replace(ent, ch)
    text = re.sub(r"&#\d+;", " ", text)
    text = re.sub(r"[ \t\xa0]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return text.strip()


def save_json(obj, path: Path) -> None:
    path.write_text(json.dumps(obj, indent=1))

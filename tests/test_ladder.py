"""Layer 1: the ledger -> config emitter reproduces the reference ladder configs (tier-1 fields) and renders."""

import datetime as dt
import json
from pathlib import Path

import pytest

from supply_ladder_report.diff import diff
from supply_ladder_report.emit import emit, load_bars, nth_session, hi60

FX = Path(__file__).parent / "fixtures" / "ladder"
TICKERS = ["cris", "sgrx", "chsn"]


def _emit(t):
    return emit(json.loads((FX / f"{t}_ledger.json").read_text()), load_bars(FX / f"{t}_bars.csv"))


@pytest.mark.parametrize("t", TICKERS)
def test_tier1_matches_reference(t):
    d = diff(_emit(t), json.loads((FX / f"example_{t}.json").read_text()))
    assert d["tier1"] == [], "\n".join(d["tier1"])


@pytest.mark.parametrize("t", TICKERS)
def test_renders_without_curve_flags(t, tmp_path):
    from supply_ladder_report.render import render
    cfg = _emit(t)
    bars = [dict(date=b["date"], vol=b["vol"], high=b["high"], low=b["low"], close=b["close"])
            for b in load_bars(FX / f"{t}_bars.csv")]
    today = dt.date(2026, 11, 3)
    flags = render(cfg, bars, {"lastPrice": bars[-1]["close"], "changePercent": 0.0, "volume": bars[-1]["vol"]}, today, tmp_path / "x.png")
    assert (tmp_path / "x.png").stat().st_size > 10_000
    assert not [f for f in flags if "calc" in f or "ADV20" in f], flags


def test_market_numbers():
    bars = load_bars(FX / "cris_bars.csv")
    cfg = _emit("cris")
    assert cfg["report_basis"] == "prev close $0.66 (Nov 2)"
    assert cfg["adv20_report"] == 657805
    assert cfg["report_streak"].startswith("29 of 30")
    assert round(hi60(bars, dt.date(2026, 11, 4)), 2) == 1.27
    assert nth_session(dt.date(2026, 11, 3), 10) == dt.date(2026, 11, 16)   # Veterans Day is a session
    assert nth_session(dt.date(2026, 11, 25), 2) == dt.date(2026, 11, 27)   # Thanksgiving is not


def test_any_price_lot_not_a_level():
    cfg = _emit("cris")
    assert all(L["price"] > 0.02 for L in cfg["levels"])
    assert len(cfg["any_price"]) == 1


def test_small_lot_goes_to_text():
    L = json.loads((FX / "chsn_ledger.json").read_text())
    L["lots"].append({"id": "tiny", "price": 3.0, "shares": 100_000, "sellable_now": True, "short": "Tiny block"})
    cfg = emit(L, load_bars(FX / "chsn_bars.csv"))
    assert not any(abs(x["price"] - 3.0) < 1e-9 for x in cfg["levels"])
    assert any("Tiny block" in s for s in cfg["strip_extra"])


def test_checklist_targets_known_risks(tmp_path):
    from supply_ladder_report.checks import build_checks
    L = json.loads((FX / "cris_ledger.json").read_text())
    L["capacity"][0].pop("expires")
    asks = [c for c in build_checks(L, tmp_path)]
    text = " ".join(c["ask"] for c in asks)
    assert any(c["item"] == "reg_warrants" and "weighted average" in c["ask"] for c in asks)
    assert "Shelf expiry missing" in text and "I.B.6 applicability" in text
    assert [c["n"] for c in asks] == list(range(1, len(asks) + 1))

"""Ledger rebase (split chain, ADS ratio) and schema validation. Each case replays a failure from the blind runs."""

import copy
import json
from pathlib import Path

import pytest

from supply_ladder_report.ledger import check_file, normalize, sanity, validate

FX = Path(__file__).parent / "fixtures" / "ladder"


def base():
    return {
        "ticker": "TEST", "as_of": "2026-12-04",
        "shares": {"os": 646641, "float_hi": 640210},
        "splits": [{"ratio": "1:7", "date": "2026-12-02", "status": "effected"}],
        "lots": [{"id": "a", "kind": "pipe", "price": 1.5, "shares": 100000, "sellable_now": False,
                  "gate": {"type": "lockup"}}],
        "capacity": [], "standstills": [], "catalysts": [], "compliance": [],
    }


def errs(ledger):
    return [i for i in validate(ledger) if i.level == "error"]


# ---------------------------------------------------------------- rebase
def test_split_after_basis_converts_shares_and_price():
    L = base()
    L["lots"][0].update(basis_date="2026-11-20", price=1.5, shares=700000)
    n = normalize(L)["lots"][0]
    assert n["shares"] == 100000 and n["price"] == 10.5          # 1:7 after the basis date
    assert "basis_date" not in n


def test_split_before_or_on_basis_is_not_applied():
    for d in ("2026-12-02", "2026-12-03"):
        L = base()
        L["lots"][0].update(basis_date=d)
        n = normalize(L)["lots"][0]
        assert n["shares"] == 100000 and n["price"] == 1.5


def test_chain_of_splits_multiplies():
    L = base()
    L["splits"] = [{"ratio": "1:30", "date": "2025-09-19", "status": "effected"},
                   {"ratio": "1:15", "date": "2026-08-24", "status": "effected"},
                   {"ratio": "1:5", "date": "2027-01-01", "status": "effected"}]      # after as_of: ignored
    L["lots"][0].update(basis_date="2025-06-01", shares=45000000, price=0.01)
    n = normalize(L)["lots"][0]
    assert n["shares"] == 100000 and n["price"] == pytest.approx(4.5)                   # 450:1


def test_pending_and_approved_splits_are_ignored():
    L = base()
    L["splits"] = [{"ratio": "1:10", "date": "2026-11-30", "status": "approved"}]
    L["lots"][0].update(basis_date="2026-01-01")
    assert normalize(L)["lots"][0]["shares"] == 100000


def test_fact_object_keeps_audit_trail_and_idempotent():
    L = base()
    L["lots"][0]["shares"] = {"value": 700000, "basis_date": "2026-11-20", "accession": "0001213900-26-000001", "quote": "q"}
    once = normalize(L)
    f = once["lots"][0]["shares"]
    assert f["value"] == 100000 and f["rebased_from"] == 700000
    assert normalize(once)["lots"][0]["shares"]["value"] == 100000                      # no double conversion
    assert L["lots"][0]["shares"]["value"] == 700000                                    # input untouched
    assert once["rebase_log"][0]["path"] == "lots[a].shares"


def test_shares_block_and_tests_and_valid_below():
    L = base()
    L["shares"].update(basis_date="2026-11-20", os=4526487, float_hi=4481470)
    L["tests"] = [{"id": "t", "price": 2.0, "label": "x", "basis_date": "2026-11-20"}]
    L["capacity"] = [{"kind": "convert_reset", "name": "n", "live": True, "dollars": 1e6, "valid_below": 1.0,
                      "basis_date": "2026-11-20", "assumption": "a"}]
    n = normalize(L)
    assert n["shares"]["os"] == 646641 and n["shares"]["float_hi"] == 640210
    assert n["tests"][0]["price"] == 14.0 and n["capacity"][0]["valid_below"] == 7.0


def test_ads_ordinary_to_ads():
    """AIXI: ordinary-share O/S beside per-ADS prices. 420 ordinary per ADS."""
    L = base()
    L["splits"] = []
    L["ads_ratio"] = 420
    L["shares"].update(unit="ordinary", os=411136320, float_hi=407880480)
    L["lots"][0].update(unit="ordinary", shares=42000000, price=0.0036)
    n = normalize(L)
    assert n["shares"]["os"] == 978896 and n["lots"][0]["shares"] == 100000
    assert n["lots"][0]["price"] == pytest.approx(1.512)


def test_ads_ratio_change_does_not_touch_ordinary_figures():
    L = base()
    L["ads_ratio"] = 420
    L["splits"] = [{"ratio": "1:7", "kind": "ads_ratio", "date": "2026-09-08", "status": "effected"}]
    L["lots"][0].update(unit="ordinary", basis_date="2026-06-01", shares=42000000, price=0.0036)
    assert normalize(L)["lots"][0]["shares"] == 100000                                  # only the 420 ratio applies
    L["lots"][0].pop("unit")
    L["lots"][0].update(shares=700000)                                                   # ADS count as filed pre-change
    assert normalize(L)["lots"][0]["shares"] == 100000                                  # ads change applies


def test_unit_ordinary_without_ads_ratio_is_an_error():
    L = base()
    L["lots"][0]["unit"] = "ordinary"
    with pytest.raises(ValueError, match="ads_ratio"):
        normalize(L)
    assert any(i.path == "ads_ratio" for i in check_file_of(L)[1])


def test_unreadable_split_ratio_refuses_to_rebase():
    L = base()
    L["splits"][0]["ratio"] = "consolidation"
    L["lots"][0]["basis_date"] = "2026-01-01"
    with pytest.raises(ValueError, match="unreadable ratio"):
        normalize(L)


def check_file_of(L, tmp=[]):
    import tempfile
    d = Path(tempfile.mkdtemp())
    (d / "ledger.json").write_text(json.dumps(L))
    return check_file(d / "ledger.json")


# ---------------------------------------------------------------- validate
def test_clean_ledger_has_no_errors():
    assert validate(base()) == []


def test_standstill_without_text_names_field_and_entry():
    """AIXI crashed with KeyError: 'text'."""
    L = base()
    L["standstills"] = [{"desc": "no new shelf takedowns", "accession": "0001213900-26-000001", "quote": "q"}]
    e = errs(L)
    assert [i.path for i in e] == ["standstills[0].text"] and "no new shelf takedowns" in e[0].msg


def test_toplevel_shelf_block_and_dotted_key_are_errors():
    L = base()
    L["shelf"] = {"dollars": 1}
    L["cash.reported"] = 5
    assert {i.path for i in errs(L)} == {"shelf", "cash.reported"}


def test_convertible_lot_without_convert_reset_warns():
    """SXTP: Knight's preferred was missing from capacity."""
    L = base()
    L["lots"].append({"id": "k", "kind": "preferred", "price": 6.0, "shares": 5000, "sellable_now": False,
                      "gate": {"type": "rule144"}})
    w = [i for i in validate(L) if i.level == "warn" and i.path == "lots[k]"]
    assert w and "convert_reset" in w[0].msg
    L["capacity"] = [{"kind": "convert_reset", "name": "Knight", "live": True, "dollars": 6808000,
                      "valid_below": 6.3, "assumption": "company-elected", "accession": "0001213900-26-000002"}]
    assert not [i for i in validate(L) if i.path == "lots[k]"]
    L["capacity"] = []
    L["lots"][1]["fixed_conversion"] = True
    assert not [i for i in validate(L) if i.path == "lots[k]"]


def test_convert_reset_missing_assumption_is_error():
    L = base()
    L["capacity"] = [{"kind": "convert_reset", "name": "n", "live": True, "dollars": 1, "valid_below": 1}]
    assert [i.path for i in errs(L)] == ["capacity[n].assumption"]


def test_bad_enums_and_dates():
    L = base()
    L["lots"][0]["kind"] = "note"
    L["splits"][0]["status"] = "done"
    L["as_of"] = "12/4/26"
    assert {i.path for i in errs(L)} == {"lots[a].kind", "splits[0].status", "as_of"}


def test_duplicate_lot_ids_and_float_above_os():
    L = base()
    L["lots"].append(copy.deepcopy(L["lots"][0]))
    L["shares"]["float_hi"] = 700000
    assert {i.path for i in errs(L)} == {"lots[a]", "shares.float_hi"}


def test_sanity_catches_mixed_units():
    L = base()
    L["lots"][0]["shares"] = 100000 * 420            # ordinary count next to an ADS os
    assert [i.path for i in sanity(L)] == ["lots[a].shares"]


def test_variable_paper_in_filings_without_ledger_row_warns(tmp_path):
    (tmp_path / "filings").mkdir()
    (tmp_path / "filings" / "2026-06-01_8-K_0001213900-26-000003.txt").write_text(
        "The convertible note converts at a conversion price equal to 90% of the lowest daily VWAP "
        "during the ten trading days prior to conversion.")
    w = [i for i in validate(base(), tmp_path) if i.path == "capacity"]
    assert w and "convert_reset" in w[0].msg
    L = base()
    L["no_variable_paper"] = "note is fixed-price at $5.00"
    assert not [i for i in validate(L, tmp_path) if i.path == "capacity"]


# ---------------------------------------------------------------- the stored ledgers
@pytest.mark.parametrize("t", ["cris", "sgrx", "chsn"])
def test_fixture_ledgers_validate(t):
    L = json.loads((FX / f"{t}_ledger.json").read_text())
    known = {"chsn": {"splits[0].ratio"}}.get(t, set())          # the CHSN fixture carries ratio 'split'
    assert {i.path for i in errs(L)} <= known
    if t != "chsn":
        assert normalize(L) == L                                   # untagged ledgers are unchanged

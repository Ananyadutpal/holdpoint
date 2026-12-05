"""Deterministic compute: arithmetic, leveling, units, column mapping, buffers, mutations, trap detection.
No API calls. Fixtures are made up inline; nothing here reads the sample files."""
from datetime import date

from holdpoint.models import Assumption, Document, Envelope, Finding, Page, Receipt, Table
from holdpoint.selftest import mutate
from holdpoint.selftest.detect import alarm_on_control, detect
from holdpoint.specialists.delivery import (PO_FIELDS, SCHEDULE_FIELDS, combine_maps, compute_buffer, fuzzy_map,
                                            header_score, submittal_adder)
from holdpoint.specialists.leveler import _arith, _level
from holdpoint.units import compare


# ---------------------------------------------------------------- arithmetic
def test_arith_lines_match_total():
    lines = [{"kind": "base", "amount": 100000}, {"kind": "line", "amount": 25000}]
    assert _arith(125000, lines)["status"] == "ok"


def test_arith_tax_combination():
    lines = [{"kind": "base", "amount": 100000}, {"kind": "tax", "amount": 8000}]
    r = _arith(108000, lines)
    assert r["status"] == "ok" and r["basis"] == "base+tax"


def test_arith_mismatch_reports_difference():
    lines = [{"kind": "line", "amount": 300000}, {"kind": "line", "amount": 186750}]
    r = _arith(468750, lines)
    assert r["status"] == "mismatch" and r["lines_sum"] == 486750 and r["difference"] == 18000


def test_arith_without_total_is_not_checked():
    assert _arith(None, [{"kind": "line", "amount": 5}])["status"] == "not_checked"


# ------------------------------------------------------------------ leveling
def _lev_fixture(b_status="excluded", b_option=None):
    scope = [{"id": "S01", "name": "Gear"}, {"id": "S02", "name": "Start-up"}]
    rec = [{"doc_id": "x", "page_or_row": "1", "quote": "q"}]
    matrix = {
        "B1": {"S01": {"status": "included"}, "S02": {"status": "included", "price": 9000, "priced_as": "line", "receipts": rec}},
        "B2": {"S01": {"status": "included"}, "S02": {"status": b_status, "price": b_option, "priced_as": "option" if b_option else "",
                                                       "receipts": rec}},
        "B3": {"S01": {"status": "included"}, "S02": {"status": "included", "price": 12000, "priced_as": "line", "receipts": rec}},
    }
    eff = {b: {s: matrix[b][s]["status"] for s in matrix[b]} for b in matrix}
    rows = {"B1": {"stated_total": 100000}, "B2": {"stated_total": 90000}, "B3": {"stated_total": 105000}}
    return rows, matrix, eff, scope


def test_gap_priced_from_other_bidders_as_range():
    rows, matrix, eff, scope = _lev_fixture("excluded")
    out = _level(rows, matrix, eff, scope, critical=set())
    assert out["B2"]["leveled_low"] == 99000 and out["B2"]["leveled_high"] == 102000
    assert out["B2"]["adders"][0]["scope_id"] == "S02"


def test_silent_item_starts_at_zero():
    rows, matrix, eff, scope = _lev_fixture("not_mentioned")
    out = _level(rows, matrix, eff, scope, critical=set())
    assert out["B2"]["leveled_low"] == 90000 and out["B2"]["leveled_high"] == 102000


def test_own_option_beats_other_prices():
    rows, matrix, eff, scope = _lev_fixture("excluded", b_option=4200)
    out = _level(rows, matrix, eff, scope, critical=set())
    assert out["B2"]["leveled_low"] == out["B2"]["leveled_high"] == 94200
    assert out["B2"]["adders"][0]["basis"] == "own option"


def test_unpriceable_critical_gap_is_flagged_not_invented():
    rows, matrix, eff, scope = _lev_fixture("excluded")
    for b in ("B1", "B3"):  # nobody prices it
        matrix[b]["S02"]["price"] = None
    out = _level(rows, matrix, eff, scope, critical={"S02"})
    assert out["B2"]["unpriced_gaps"] == ["S02"] and out["B2"]["leveled_high"] == 90000


def test_arith_mismatch_gives_base_range_until_resolved():
    rows, matrix, eff, scope = _lev_fixture("included")
    rows["B1"].update(arith="mismatch", lines_sum=118000)
    assert (_level(rows, matrix, eff, scope, set())["B1"]["base_low"], _level(rows, matrix, eff, scope, set())["B1"]["base_high"]) == (100000, 118000)
    rows["B1"]["total_choice"] = "Sum of lines governs"
    assert _level(rows, matrix, eff, scope, set())["B1"]["base_low"] == 118000


# --------------------------------------------------------------------- units
def test_units_deviation():
    assert compare(">=", 200, "kA", 160, "kA")[0] == "deviates"


def test_units_convert_before_comparing():
    assert compare("<=", 40, "degC", 104, "degF")[0] == "complies"
    assert compare(">=", 24, "months", 2, "years")[0] == "complies"


def test_units_incomparable_is_unclear():
    assert compare(">=", 65, "kA", 480, "V")[0] == "unclear"
    assert compare(">=", 65, "kA", 65, "furlongs per fortnight squared")[0] == "unclear"


# ------------------------------------------------------------ column mapper
def test_fuzzy_map_handles_renamed_headers():
    po = fuzzy_map(["PO No.", "Line Desc", "Supplier", "Vendor Promise (Ship)", "Sub. Status", "Sched Ref"], PO_FIELDS)
    assert po["vendor"][0] == "Supplier"
    assert po["promised_date"][0] == "Vendor Promise (Ship)"
    assert po["po_number"][0] == "PO No." and po["activity_ref"][0] == "Sched Ref"
    sc = fuzzy_map(["Act ID", "Activity Description", "Early Start", "TF (days)", "Crit?"], SCHEDULE_FIELDS)
    assert sc["start_date"][0] == "Early Start" and sc["critical"][0] == "Crit?"


def test_partial_header_scores_below_exact():
    assert header_score("Vendor", "vendor") == 1.0
    assert header_score("Vendor Promise (Ship)", "vendor") < header_score("Vendor Promise (Ship)", "vendor promise")


def test_mapper_and_model_disagreeing_caps_confidence():
    from holdpoint.specialists.delivery import FieldMap

    out = combine_maps({"promised_date": ("Ship Date", 0.9)}, {"promised_date": FieldMap(field="promised_date", header="ETA", confidence=0.95)})
    assert out["promised_date"]["confidence"] <= 0.6 and set(out["promised_date"]["alternatives"]) == {"ETA", "Ship Date"}


# ------------------------------------------------------------------ buffers
def test_buffer_is_a_range_with_transit_and_resubmittal():
    t = Assumption(name="transit_days", low=3, high=10)
    b = compute_buffer(date(2027, 8, 30), date(2027, 8, 1), "ship", t, (14, 28), slip_days=0)
    assert b["buffer_best"] == 29 - 3 - 14 and b["buffer_worst"] == 29 - 10 - 28


def test_submittal_status_adds_cycle():
    cyc = Assumption(name="resubmittal_cycle_days", low=14, high=28)
    assert submittal_adder("Approved", cyc)[:2] == (0, 0)
    assert submittal_adder("Revise & Resubmit", cyc)[:2] == (14, 28)
    assert submittal_adder("", cyc)[:2] == (0, 28)


# ----------------------------------------------------------------- mutations
def _bid():
    return Document(id="b1", filename="b1.pdf", path="b1.pdf", sha256="0", kind="pdf", pages=[
        Page(n=1, text="Proposal\nBase bid: $250,000\nTotal: $250,000\nShort-circuit rating 65 kA symmetrical."),
        Page(n=2, text="Terms\nThis proposal is valid for 60 days from the date above.\nWarranty 24 months.")])


def test_mutations_change_only_the_target():
    d = _bid()
    md, t = mutate.change_validity(d)
    assert t.old == "60" and "valid for 15 days" in md.pages[1].text and md.pages[0].text == d.pages[0].text
    md, t = mutate.change_rated_value(d)
    assert (t.old, t.new) == ("65 kA", "42 kA") and "42 kA" in md.pages[0].text
    md, t = mutate.break_total(d)
    assert "262,000" in md.pages[0].text and "Base bid: $250,000" in md.pages[0].text
    md, t = mutate.insert_exclusion(d, "arc-flash study", seed=1)
    assert "arc-flash study" in md.text.lower() and "arc-flash study" not in d.text.lower()


def test_date_swap_on_a_table():
    t = Table(name="po", header=["PO", "Item", "Promise Date"], header_row=1, rows=[["P1", "Pump", "2027-05-01"]], row_numbers=[2])
    d = Document(id="po", filename="po.csv", path="po.csv", sha256="0", kind="csv", tables=[t],
                 pages=[Page(n=1, text="po!R1: PO | Item | Promise Date\npo!R2: P1 | Pump | 2027-05-01")])
    md, trap = mutate.swap_delivery_date(d, days=35)
    assert md.tables[0].rows[0][2] == "2027-06-05" and "2027-06-05" in md.pages[0].text


# ------------------------------------------------------------------ detection
def test_detect_needs_a_verified_receipt_on_the_mutated_text():
    d = _bid()
    md, trap = mutate.insert_exclusion(d, "arc-flash study", seed=1)
    quote = trap.inserted_text
    good = Finding(id="F1", specialist="bid_leveler", kind="scope_status", subject="B1:S11", claim="excluded", status="excluded",
                   receipts=[Receipt(doc_id="b1", page_or_row=trap.page_or_row, quote=quote, verified=True)])
    unverified = good.model_copy(update={"receipts": [Receipt(doc_id="b1", page_or_row="1", quote=quote, verified=False)]})
    env = lambda fs: Envelope(run_id="r", specialist="bid_leveler", created_at="t", findings=fs)  # noqa: E731
    assert detect(trap, env([good]))["caught"]
    assert not detect(trap, env([unverified]))["caught"]
    assert not alarm_on_control(trap, env([]))

"""Tests for the checks around the model: receipt verifier, entity guard, text normalisation and the
confidence score. No API calls."""
from holdpoint.confidence import score
from holdpoint.entities import EntityGuard
from holdpoint.models import Document, Page, Receipt, Table
from holdpoint.textnorm import amount_in_text, key, money_values
from holdpoint.verify import match_score, verify


def _doc():
    return Document(
        id="bid_x", filename="bid_x.pdf", path="bid_x.pdf", sha256="0", kind="pdf",
        pages=[
            Page(n=1, text="Proposal for the 480 V switchgear.\nLead time 28 weeks."),
            Page(n=2, text="11.4 Validity. Prices are firm for 45 days.\nStart-up and commis-\nsioning are excluded."),
        ],
    )


def _sheet():
    return Document(
        id="bid_y", filename="bid_y.xlsx", path="bid_y.xlsx", sha256="0", kind="xlsx",
        pages=[Page(n=1, text="Pricing!R6: 1 | Switchgear | 389000\nPricing!R16:  | Total Bid | 468750", label="Pricing")],
        tables=[Table(name="Pricing", header=["Item", "Description", "Amount"], header_row=5,
                      rows=[["1", "Switchgear", "389000"], ["", "Total Bid", "468750"]], row_numbers=[6, 16])],
    )


def test_exact_quote_verifies():
    r = verify(Receipt(doc_id="bid_x", page_or_row="2", quote="Prices are firm for 45 days."), {"bid_x": _doc()})
    assert r.verified and r.match_score == 100


def test_wrong_page_is_corrected():
    r = verify(Receipt(doc_id="bid_x", page_or_row="1", quote="Prices are firm for 45 days"), {"bid_x": _doc()})
    assert r.verified and r.page_or_row == "2" and "corrected" in (r.note or "")


def test_hyphenation_and_quotes_normalised():
    r = verify(Receipt(doc_id="bid_x", page_or_row="2", quote="“Start-up and commissioning are excluded”"), {"bid_x": _doc()})
    assert r.verified


def test_changed_number_fails():
    assert match_score("Prices are firm for 90 days from the proposal date", "Prices are firm for 45 days from the proposal date") < 92
    r = verify(Receipt(doc_id="bid_x", page_or_row="2", quote="Prices are firm for 30 days."), {"bid_x": _doc()})
    assert not r.verified


def test_invented_quote_fails():
    r = verify(Receipt(doc_id="bid_x", page_or_row="2", quote="Seller accepts liquidated damages of 1% per week"), {"bid_x": _doc()})
    assert not r.verified


def test_unknown_document_fails():
    r = verify(Receipt(doc_id="nope", page_or_row="1", quote="anything"), {"bid_x": _doc()})
    assert not r.verified and "unknown" in r.note


def test_row_receipt_and_row_correction():
    docs = {"bid_y": _sheet()}
    assert verify(Receipt(doc_id="bid_y", page_or_row="Pricing!R16", quote="Total Bid | 468,750"), docs).verified
    r = verify(Receipt(doc_id="bid_y", page_or_row="Pricing!R6", quote="Total Bid | 468750"), docs)
    assert r.verified and r.page_or_row == "Pricing!R16"
    assert not verify(Receipt(doc_id="bid_y", page_or_row="Pricing!R16", quote="Total Bid | 486750"), docs).verified


def test_short_quotes_need_exact_match():
    assert match_score("45 days", "firm for 45 days") == 100
    assert match_score("46 days", "firm for 45 days") == 0


def test_entity_guard_strips_unknowns():
    g = EntityGuard([_doc(), Document(id="s", filename="s", path="s", sha256="0", kind="txt",
                                      pages=[Page(n=1, text="Listed to UL 1558. Model HX-4000. Halvex Switchgear Inc")])])
    assert g.known("UL1558") and g.known("HX-4000") and g.known("Halvex Switchgear Inc")
    res = g.guard("Halvex Switchgear Inc offers HX-4000 to UL 1558; consider Zentrix Power Systems ZX-900 per IEEE C37.99")
    assert "ZX-900" in res.unknown and any("Zentrix" in u for u in res.unknown) and any("C37.99" in u for u in res.unknown)
    assert "HX-4000" not in res.unknown and "[unverified entity]" in res.text


def test_entity_guard_ignores_units_and_dates():
    g = EntityGuard([_doc()])
    assert g.guard("4000A main at 480V, 65kA, due 2027-08-30").unknown == []


def test_money_second_pass():
    assert 468750 in money_values("Total Bid | $468,750.00")
    assert amount_in_text(38000, "add $38k for start-up")
    assert not amount_in_text(38000, "add $36,800")


def test_key_normalisation():
    assert key("ﬁrm – 45 days") == key("firm - 45 days")


def test_confidence_formula():
    good = Receipt(doc_id="d", page_or_row="1", quote="q", verified=True, match_score=100)
    bad = Receipt(doc_id="d", page_or_row="1", quote="q", verified=False, match_score=40)
    c1, _ = score(0.9, [good], "agrees", True)
    c2, _ = score(0.9, [bad], "agrees", True)
    c3, parts = score(0.9, [good], "agrees", True, vision=True)
    c4, _ = score(0.9, [good], "objects", None)
    assert c1 > 0.95 and c2 < 0.75 and c3 == 0.70 and parts["vision_cap"] == 0.7 and c4 < 0.75

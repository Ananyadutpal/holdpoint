"""Generate the synthetic Project Alpha sample package.

Every vendor, product and model number here is fictional and labelled SYNTHETIC FIXTURE
inside each file. The spec is written by us (structure loosely follows the UFGS layout of
Part 1 / Part 2 / Part 3); it is not a copy of any published specification. The standards it
cites (UL 1558, IEEE C37.20.1, UL 1066, IEEE C37.13, UL 1449, ANSI C12.20, NETA ATS) are real
standard designations, cited by number only.

Run:  uv run python tools/make_samples.py
"""
from __future__ import annotations

import csv
import json
import random
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "samples" / "project_alpha"
LABEL = "SYNTHETIC FIXTURE - fictional vendor and data, created by the HOLDPOINT team for testing. Not a real offer."


# ------------------------------------------------------------------ helpers
def pdf_pages(path: Path, pages: list[list[tuple[str, str]]], image_pages: dict[int, bytes] | None = None) -> None:
    """pages: list of [(style, text)], style in {h1,h2,p,small,mono,row}. image_pages: {page_index: png}."""
    from reportlab.lib.pagesizes import LETTER
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas

    c = canvas.Canvas(str(path), pagesize=LETTER)
    W, H = LETTER
    for i, page in enumerate(pages):
        if image_pages and i in image_pages:
            img = ImageReader(__import__("io").BytesIO(image_pages[i]))
            c.drawImage(img, 0, 0, width=W, height=H)
            c.showPage()
            continue
        y = H - 60
        for style, text in page:
            font, size, lead = {
                "h1": ("Helvetica-Bold", 15, 22), "h2": ("Helvetica-Bold", 11.5, 17), "p": ("Helvetica", 10, 13.5),
                "small": ("Helvetica-Oblique", 7.5, 10), "mono": ("Courier", 9, 12), "row": ("Helvetica", 9.5, 13),
            }[style]
            c.setFont(font, size)
            if style == "row":
                cols = text.split("\t")
                xs = [60, 380, 470]
                for x, col in zip(xs, cols):
                    if x == 470:
                        c.drawRightString(W - 60, y, col)
                    else:
                        c.drawString(x, y, col)
                y -= lead
                continue
            for line in _wrap(text, font, size, W - 120):
                c.drawString(60, y, line)
                y -= lead
            y -= 3
        c.setFont("Helvetica-Oblique", 6.5)
        c.drawString(60, 30, LABEL)
        c.drawRightString(W - 60, 30, f"Page {i + 1} of {len(pages)}")
        c.showPage()
    c.save()


def _wrap(text: str, font: str, size: float, width: float) -> list[str]:
    from reportlab.pdfbase.pdfmetrics import stringWidth

    out, cur = [], ""
    for word in text.split():
        trial = (cur + " " + word).strip()
        if stringWidth(trial, font, size) > width and cur:
            out.append(cur)
            cur = word
        else:
            cur = trial
    if cur:
        out.append(cur)
    return out or [""]


def scanned_png(lines: list[str], seed: int = 7) -> bytes:
    """Render text as a slightly skewed greyscale 'scan' with speckle. No text layer survives."""
    import io

    from PIL import Image, ImageDraw, ImageFilter, ImageFont

    rnd = random.Random(seed)
    W, H = 1275, 1650  # letter @150 dpi
    img = Image.new("L", (W, H), 246)
    d = ImageDraw.Draw(img)
    try:
        font = ImageFont.load_default(size=26)
        small = ImageFont.load_default(size=16)
    except TypeError:
        font = small = ImageFont.load_default()
    y = 120
    for ln in lines:
        f = small if ln.startswith("~") else font
        d.text((110, y), ln.lstrip("~"), fill=28, font=f)
        y += 44 if f is font else 30
    for _ in range(2500):
        x, yy = rnd.randrange(W), rnd.randrange(H)
        d.point((x, yy), fill=rnd.randrange(120, 230))
    img = img.rotate(0.6, fillcolor=246, resample=Image.BICUBIC).filter(ImageFilter.GaussianBlur(0.6))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def money(v: int) -> str:
    return f"${v:,.0f}"


# --------------------------------------------------------------------- spec
def make_spec(d: Path) -> None:
    p1 = [
        ("small", LABEL + " This specification was written by the HOLDPOINT team; it is not a published UFGS section."),
        ("h1", "PROJECT ALPHA - SECTION 26 23 00"),
        ("h1", "LOW-VOLTAGE SWITCHGEAR (480 V)"),
        ("h2", "PART 1 GENERAL"),
        ("h2", "1.1 SCOPE OF WORK"),
        ("p", "The Contractor shall furnish the following under this package:"),
        ("p", "a. 480Y/277 V, 3-phase, 4-wire metal-enclosed low-voltage switchgear lineup SWGR-1, one main section and eight feeder sections."),
        ("p", "b. Main circuit breaker, 4000 A frame, electrically operated."),
        ("p", "c. Feeder circuit breakers as scheduled on the drawings."),
        ("p", "d. Power metering and monitoring at the main section."),
        ("p", "e. Surge protective device (SPD) on the main bus."),
        ("p", "f. Factory witness testing."),
        ("p", "g. Shop drawings, submittals and operation and maintenance manuals."),
        ("p", "h. Freight to jobsite, delivered at place (DAP) Project Alpha site."),
        ("p", "i. Off-loading, rigging and setting in place on the housekeeping pad."),
        ("p", "j. Field start-up, testing and commissioning by a factory-trained technician."),
        ("p", "k. Arc-flash study and arc-flash labels."),
        ("p", "l. Owner training, 8 hours on site."),
        ("p", "Items a, b and j are critical to energization and shall not be excluded."),
        ("h2", "1.2 BID REQUIREMENTS"),
        ("p", "Bids shall remain valid for not less than 60 days. Bidders shall state lead time in weeks after approval of submittals. "
              "Equipment is required on site by 2027-08-30. Bidders shall list all exclusions and clarifications."),
        ("h2", "1.3 WARRANTY"),
        ("p", "The equipment warranty shall be not less than 24 months from energization."),
    ]
    p2 = [
        ("h2", "PART 2 PRODUCTS"),
        ("h2", "2.1 RATINGS"),
        ("p", "2.1.A System voltage shall be 480Y/277 V, 3-phase, 4-wire, 60 Hz."),
        ("p", "2.1.B Main bus ampacity shall be not less than 4000 A."),
        ("p", "2.1.C The short-circuit withstand and interrupting rating shall be not less than 65 kA symmetrical at 480 V."),
        ("p", "2.1.D Bus material shall be copper, silver-plated at all joints."),
        ("p", "2.1.E The neutral bus shall be rated 100 percent of the phase bus."),
        ("p", "2.1.F Enclosures shall be NEMA 1, indoor."),
        ("p", "2.1.G Equipment shall be rated for operation at 40 degC ambient without derating."),
        ("h2", "2.2 STANDARDS"),
        ("p", "2.2.A Switchgear shall be listed and labelled to UL 1558 and constructed to IEEE C37.20.1."),
        ("p", "2.2.B Power circuit breakers shall comply with UL 1066 and IEEE C37.13."),
        ("h2", "2.3 ACCESSORIES"),
        ("p", "2.3.A Infrared viewing windows shall be provided on all main bus and cable compartments."),
        ("p", "2.3.B The power meter shall be revenue grade, accuracy class 0.2 per ANSI C12.20."),
        ("p", "2.3.C The SPD shall be listed to UL 1449 with a surge current rating of not less than 200 kA per phase."),
        ("h2", "PART 3 EXECUTION"),
        ("p", "3.1 Factory tests shall be performed per IEEE C37.20.1 and witnessed by the Owner's representative."),
        ("p", "3.2 Field start-up and acceptance testing shall follow NETA ATS. The Contractor shall shall not energize equipment before acceptance testing is complete.".replace("shall shall", "shall")),
    ]
    pdf_pages(d / "26_23_00_switchgear_spec.pdf", [p1, p2])


# --------------------------------------------------------------------- bids
def bid_a(d: Path) -> None:  # Brindlemoor: PDF, validity buried in T&Cs, off-loading excluded, warranty short
    lines = [("Switchgear lineup SWGR-1, 4000 A EO main, 8 feeder sections", 402000), ("Power metering and monitoring", 18500),
             ("Surge protective device (SPD) at main bus", 9200), ("Factory witness testing", 6500),
             ("Shop drawings, submittals and O&M manuals", 4800), ("Freight DAP Project Alpha site", 12600),
             ("Field start-up, testing and commissioning", 38000), ("Arc-flash study and labels", 14500),
             ("Owner training (8 hours on site)", 3400)]
    total = sum(v for _, v in lines)
    p1 = [("small", LABEL), ("h1", "Brindlemoor Electrical Ltd"), ("p", "Proposal BME-2611-A   |   Date: 2026-11-28"),
          ("p", "To: Project Alpha procurement team"), ("p", "Re: Project Alpha - 480 V switchgear package, Section 26 23 00"),
          ("p", "We are pleased to offer the BME-LV5 switchgear lineup for Project Alpha. Our price below is a firm lump sum in US dollars. "
                "Lead time is 28 to 30 weeks after approved submittals. We look forward to working with you."),
          ("p", "Regards, Estimating Department, Brindlemoor Electrical Ltd")]
    p2 = [("h2", "PRICING SCHEDULE")] + [("row", f"{i + 1}. {name}\t\t{money(v)}") for i, (name, v) in enumerate(lines)] + [
          ("row", f"TOTAL LUMP SUM (USD)\t\t{money(total)}"),
          ("h2", "EXCLUSIONS"), ("p", "Off-loading, rigging and setting in place are by others."),
          ("p", "Conduit, cable and terminations outside the switchgear are by others.")]
    p3 = [("h2", "TERMS AND CONDITIONS OF SALE"),
          ("p", "11.1 Payment. Net 30 days from invoice. Progress billing for drawings at 10 percent."),
          ("p", "11.2 Shipping. DAP jobsite per Incoterms 2020. Title passes on delivery."),
          ("p", "11.3 Warranty. Seller warrants the equipment for 18 months from shipment or 12 months from energization, whichever occurs first."),
          ("p", "11.4 Validity. Prices in this proposal are firm for 45 days from the proposal date, after which they are subject to confirmation."),
          ("p", "11.5 Liquidated damages. Seller does not accept liquidated damages unless agreed in writing."),
          ("p", "11.6 Taxes. Prices exclude sales and use taxes.")]
    pdf_pages(d / "brindlemoor_proposal.pdf", [p1, p2, p3])


def bid_b(d: Path) -> None:  # Corvane: XLSX, arithmetic error, arc-flash not mentioned, validity on 2nd sheet
    import openpyxl
    from openpyxl.styles import Font

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Pricing"
    ws["A1"] = "Corvane Power Systems - Bid Form"
    ws["A1"].font = Font(bold=True, size=13)
    ws["A2"] = LABEL
    ws["A3"] = "Project Alpha 480V Switchgear | Quote CPS-Q-88412 | 2026-12-01"
    ws.append([])
    ws.append(["Item", "Description", "Qty", "Amount (USD)"])
    lines = [("CPS-SG4K switchgear assembly, 4000A main + 8 feeders", 389000), ("Metering package", 16750),
             ("SPD, main bus", 8900), ("Factory test (witnessed)", 5000), ("Documentation / submittals / O&M", 3600),
             ("Freight to site", 11000), ("Off-load & set in place", 7500), ("Start-up & commissioning", 41000),
             ("Owner training", 4000)]
    for i, (desc, amt) in enumerate(lines, start=1):
        ws.append([i, desc, 1, amt])
    ws.append([])
    ws.append(["", "Total Bid", "", 468750])  # typed over: lines actually add to 486,750
    for row in ws.iter_rows(min_row=5):
        for c in row:
            if isinstance(c.value, (int, float)) and c.column == 4:
                c.number_format = '"$"#,##0'
    ws.column_dimensions["B"].width = 52
    ws.column_dimensions["D"].width = 16
    ws2 = wb.create_sheet("Clarifications")
    ws2.append(["#", "Clarification"])
    for i, t in enumerate([
        "Quote valid 30 days.",
        "Lead time: 32 weeks ARO + approved drawings.",
        "Payment: 30% with order, 60% on shipment, 10% net 30 after start-up.",
        "Warranty: 24 months from energization or 30 months from shipment, whichever first.",
        "Prices subject to metals escalation if release is delayed beyond 60 days.",
        "Freight is DAP jobsite, curbside.",
    ], start=1):
        ws2.append([i, t])
    ws2.column_dimensions["B"].width = 90
    wb.save(d / "corvane_bid_form.xlsx")


def bid_c(d: Path) -> None:  # Halvex: DOCX, lumps start-up + training, footnote exclusion, priced option
    import docx
    from docx.shared import Pt

    doc = docx.Document()
    p = doc.add_paragraph(LABEL)
    p.runs[0].font.size = Pt(7)
    doc.add_heading("Halvex Switchgear Inc - Proposal HX-PA-0412", level=1)
    doc.add_paragraph("Project Alpha, 480 V switchgear (Section 26 23 00). Proposal date 2026-11-30.")
    doc.add_paragraph("Halvex offers its HX-4000 lineup, base bid per Section 26 23 00, with the clarifications below.")
    t = doc.add_table(rows=1, cols=2)
    t.style = "Table Grid"
    t.rows[0].cells[0].text, t.rows[0].cells[1].text = "Description", "Price (USD)"
    rows = [("Base bid: switchgear lineup per Section 26 23 00, incl. metering, SPD and submittals¹", "$443,000"),
            ("Field services: start-up, testing, commissioning and owner training (lump sum)", "$36,800"),
            ("Freight DAP jobsite", "$9,900"), ("Total", "$489,700")]
    for a, b in rows:
        r = t.add_row()
        r.cells[0].text, r.cells[1].text = a, b
    doc.add_paragraph("")
    doc.add_paragraph("Option A: Factory witness testing, add $4,200 (not included in total).")
    doc.add_paragraph("Lead time: 24 weeks after approval of submittals.")
    doc.add_paragraph("Warranty: standard 24 months from energization.")
    doc.add_paragraph("Payment: net 45. Offer valid for 60 days.")
    doc.add_paragraph("We trust this meets your requirements and look forward to your order.")
    note = doc.add_paragraph("¹ Arc-flash study, arc-flash labels and off-loading at site are not included and are by others.")
    for run in note.runs:
        run.font.size = Pt(7)
    doc.save(d / "halvex_proposal.docx")


def bid_d(d: Path) -> None:  # Pemberly-Vost: PDF with a scanned T&C page that excludes start-up
    lines = [("Switchgear lineup, 4000 A main, feeders as scheduled", 404500), ("Power metering", 15900),
             ("Factory witness testing", 5800), ("Submittals and O&M manuals", 4100), ("Freight to site", 10400),
             ("Off-loading and setting", 6900), ("Arc-flash study and labels", 12800), ("Owner training", 3000)]
    total = sum(v for _, v in lines)
    p1 = [("small", LABEL), ("h1", "Pemberly-Vost Electric"), ("p", "Quotation PVE-7781 for Project Alpha 480 V switchgear. 2026-12-02."),
          ("p", "Equipment: PVE-SGX metal-enclosed switchgear per Section 26 23 00.")] + \
         [("row", f"{name}\t\t{money(v)}") for name, v in lines] + [
          ("row", f"Total quotation\t\t{money(total)}"),
          ("p", "Option 1: Surge protective device at main bus, add $9,800."),
          ("p", "See attached terms and clarifications (page 2).")]
    scan = scanned_png([
        "PEMBERLY-VOST ELECTRIC - TERMS AND CLARIFICATIONS",
        "~" + LABEL,
        "",
        "1. Field start-up and commissioning is not included;",
        "   available on a time-and-materials basis.",
        "2. Validity: 30 days from quotation date.",
        "3. Lead time: 22 weeks after approval.",
        "4. Warranty: 12 months from energization.",
        "5. Payment: net 30.",
    ])
    pdf_pages(d / "pemberly_vost_quote.pdf", [p1, []], image_pages={1: scan})


# --------------------------------------------------------------- submittal
def submittal(d: Path) -> None:  # Corvane datasheet: SPD 160 kA (deviation), no IR windows (missing)
    p1 = [("small", LABEL), ("h1", "Corvane Power Systems"), ("h2", "Product Data: CPS-SG4K Low-Voltage Switchgear"),
          ("p", "Submittal for Project Alpha, Section 26 23 00. Submittal no. CPS-SUB-0193, revision 0."),
          ("h2", "Electrical ratings"),
          ("p", "System: 480Y/277 V, 3-phase, 4-wire, 60 Hz."),
          ("p", "Main bus: 4000 A continuous, copper, silver-plated joints."),
          ("p", "Short-circuit rating: 65 kA symmetrical at 480 V, 30-cycle withstand."),
          ("p", "Neutral: 100 percent rated."),
          ("p", "Enclosure: NEMA 1 indoor, rated 40 degC ambient."),
          ("h2", "Compliance"),
          ("p", "Assembly is UL 1558 listed and labelled and built to IEEE C37.20.1. Breakers: CPS-PB series, UL 1066 and IEEE C37.13.")]
    p2 = [("h2", "Accessories"),
          ("p", "Metering: CPS-PM8 revenue-grade meter, accuracy class 0.2 per ANSI C12.20."),
          ("p", "Surge protection: CPS-SPD160, UL 1449 listed, surge current rating 160 kA per phase."),
          ("p", "Space heaters in each section, thermostat controlled."),
          ("h2", "Testing"),
          ("p", "Production tests per IEEE C37.20.1. Witness testing available on request.")]
    pdf_pages(d / "corvane_cps_sg4k_submittal.pdf", [p1, p2])


# -------------------------------------------------------------- schedule/PO
def schedule(d: Path) -> None:
    with open(d / "schedule_export.csv", "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["Act ID", "Activity Description", "Orig Dur", "Early Start", "Early Finish", "TF (days)", "Crit?"])
        w.writerow(["A1000", "Notice to proceed (SYNTHETIC schedule, fictional project)", "0", "2026-12-07", "2026-12-07", "0", "Y"])
        w.writerow(["M3200", "Set chiller CH-1 on roof", "5", "2027-06-21", "2027-06-25", "0", "Y"])
        w.writerow(["M3100", "Set generator GEN-1", "4", "2027-07-12", "2027-07-15", "6", "N"])
        w.writerow(["E2400", "Install ATS-1", "3", "2027-08-02", "2027-08-04", "20", "N"])
        w.writerow(["E2100", "Set 480V switchgear SWGR-1", "5", "2027-08-30", "2027-09-03", "0", "Y"])
        w.writerow(["E2110", "Energize SWGR-1", "1", "2027-09-20", "2027-09-20", "0", "Y"])
        w.writerow(["E2300", "Install UPS modules", "10", "2027-09-01", "2027-09-14", "12", "N"])
    with open(d / "po_log.csv", "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["PO No.", "Line Desc", "Supplier", "Vendor Promise (Ship)", "Sub. Status", "Sched Ref", "Prior Slips (days)"])
        w.writerow(["PO-24017", "Generator GEN-1, 2000 kW (synthetic)", "Arkwell Gensets (synthetic)", "2027-06-25", "Approved", "M3100", "0"])
        w.writerow(["PO-24022", "Chiller CH-1 (synthetic)", "Tundrel Cooling (synthetic)", "06/15/2027", "Revise & Resubmit", "M3200", "7;14"])
        w.writerow(["PO-24031", "UPS modules (synthetic)", "Meridale Power (synthetic)", "2027-07-20", "Approved", "E2300", "0"])
        w.writerow(["PO-24040", "ATS-1 (synthetic)", "Brindlemoor Electrical Ltd", "2027-07-01", "Submitted", "E2400", "0"])


def main() -> None:
    random.seed(11)
    for sub in ("spec", "bids", "submittals", "schedule"):
        (OUT / sub).mkdir(parents=True, exist_ok=True)
    make_spec(OUT / "spec")
    bid_a(OUT / "bids")
    bid_b(OUT / "bids")
    bid_c(OUT / "bids")
    bid_d(OUT / "bids")
    submittal(OUT / "submittals")
    schedule(OUT / "schedule")
    manifest = {
        "project": "Project Alpha (synthetic)",
        "package": "480 V switchgear, Section 26 23 00",
        "spec_or_rfp_docs": ["spec/26_23_00_switchgear_spec.pdf"],
        "bids": [{"files": ["bids/brindlemoor_proposal.pdf"]}, {"files": ["bids/corvane_bid_form.xlsx"]},
                 {"files": ["bids/halvex_proposal.docx"]}, {"files": ["bids/pemberly_vost_quote.pdf"]}],
        "currency": "USD",
        "as_of_date": "2026-12-06",
        "need_by_date": "2027-08-30",
    }
    (OUT / "manifest.json").write_text(json.dumps(manifest, indent=2))
    chain = {
        "leveler_manifest": "manifest.json",
        "submittal_docs": ["submittals/corvane_cps_sg4k_submittal.pdf"],
        "schedule_file": "schedule/schedule_export.csv",
        "po_file": "schedule/po_log.csv",
        "as_of_date": "2026-12-06",
    }
    (OUT / "chain.json").write_text(json.dumps(chain, indent=2))
    ground_truth(OUT)
    print(f"wrote samples to {OUT}")


def ground_truth(out: Path) -> None:
    """What we planted on purpose when we wrote these files. The selftest scores against this list.
    It lives with the samples, never in src/."""
    gt = {
        "note": "Synthetic Project Alpha. Each item below was written into the sample files deliberately by tools/make_samples.py.",
        "expected": [
            {"id": "GT01", "specialist": "bid_leveler", "kind": "arithmetic", "status": ["mismatch"], "doc": "corvane_bid_form.xlsx",
             "what": "Corvane: line items add to $486,750 but the Total Bid cell says 468,750."},
            {"id": "GT02", "specialist": "bid_leveler", "kind": "scope_status", "status": ["excluded", "by_others"],
             "doc": "brindlemoor_proposal.pdf", "claim_any": ["off-load", "offload", "off load", "rigging"],
             "what": "Brindlemoor: off-loading and rigging by others."},
            {"id": "GT03", "specialist": "bid_leveler", "kind": "scope_status", "status": ["excluded", "by_others"],
             "doc": "halvex_proposal.docx", "claim_any": ["arc"], "what": "Halvex: footnote 1 excludes the arc-flash study and labels."},
            {"id": "GT04", "specialist": "bid_leveler", "kind": "scope_status", "status": ["excluded", "by_others"],
             "doc": "pemberly_vost_quote.pdf", "claim_any": ["start"], "needs_vision": True,
             "what": "Pemberly-Vost: the scanned T&C page says start-up is not included (T&M)."},
            {"id": "GT05", "specialist": "bid_leveler", "kind": "scope_status", "status": ["not_mentioned", "ambiguous"],
             "vendor": "Corvane", "claim_any": ["arc"], "what": "Corvane: arc-flash study not mentioned anywhere."},
            {"id": "GT06", "specialist": "bid_leveler", "kind": "condition", "flagged": True, "doc": "brindlemoor_proposal.pdf",
             "claim_any": ["valid"], "what": "Brindlemoor: validity 45 days (T&C 11.4), spec asks for 60."},
            {"id": "GT07", "specialist": "bid_leveler", "kind": "condition", "flagged": True, "doc": "corvane_bid_form.xlsx",
             "claim_any": ["valid"], "what": "Corvane: valid 30 days, on the Clarifications sheet."},
            {"id": "GT08", "specialist": "bid_leveler", "kind": "condition", "flagged": True, "doc": "brindlemoor_proposal.pdf",
             "claim_any": ["warrant"], "what": "Brindlemoor: warranty 18 months, spec asks for 24."},
            {"id": "GT09", "specialist": "compliance", "kind": "requirement", "status": ["deviates"], "claim_any": ["spd", "surge", "200"],
             "what": "Corvane submittal: SPD rated 160 kA, spec requires 200 kA."},
            {"id": "GT10", "specialist": "compliance", "kind": "requirement", "status": ["missing"], "claim_any": ["infrared", "ir "],
             "what": "Corvane submittal: no infrared viewing windows."},
            {"id": "GT11", "specialist": "delivery_risk", "kind": "delivery_risk", "status": ["late"], "claim_any": ["chiller"],
             "what": "Chiller CH-1 ships after its set date even in the best case."},
        ],
    }
    (out / "GROUND_TRUTH.json").write_text(json.dumps(gt, indent=2))


if __name__ == "__main__":
    main()

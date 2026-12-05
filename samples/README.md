# Samples

**Everything here is synthetic.** We made it ourselves with [`tools/make_samples.py`](../tools/make_samples.py)
(reportlab for PDFs, python-docx, openpyxl, csv). The vendors, people, quote numbers and prices are made up.
Each file carries a "SYNTHETIC FIXTURE" label or a "(synthetic)" tag. No confidential or customer data.

Regenerate with `uv run python tools/make_samples.py`.

## Project Alpha: 480 V switchgear (Section 26 23 00, our own text)

| File | What it is | What we planted on purpose |
|---|---|---|
| `spec/26_23_00_switchgear_spec.pdf` | 2-page spec we wrote. Scope items a–l, items a, b, j critical; 60-day validity; 24-month warranty; ratings 2.1.A–G; accessories 2.3. | Standards are cited by real designation only (UL 1558, IEEE C37.20.1, UL 1066, IEEE C37.13, UL 1449, ANSI C12.20, NETA ATS). It is **not** a UFGS section (DECISIONS.md #2). |
| `bids/brindlemoor_proposal.pdf` | 3-page PDF proposal | Off-loading and rigging by others; validity 45 days buried in T&C 11.4; warranty 18 months. |
| `bids/corvane_bid_form.xlsx` | Bid form workbook, two sheets | Line items add to $486,750 but the Total Bid cell says 468,750; arc-flash study not mentioned; validity 30 days and escalation on the *Clarifications* sheet. |
| `bids/halvex_proposal.docx` | Word proposal | Start-up and training lumped into one field-services line; footnote 1 excludes the arc-flash study, labels and off-loading; witness test as a priced option. |
| `bids/pemberly_vost_quote.pdf` | 2-page PDF; page 2 is a **scanned image** with no text layer | The scan says start-up is not included (T&M). Without a vision-capable model this page is held, not read. |
| `submittals/corvane_cps_sg4k_submittal.pdf` | Product data for the Corvane lineup | SPD rated 160 kA against a 200 kA requirement (deviation); no infrared viewing windows (missing). |
| `schedule/schedule_export.csv` | Schedule export with P6-style headers (`Act ID`, `Early Start`, `TF (days)`, `Crit?`) | Column names differ from the PO log on purpose. |
| `schedule/po_log.csv` | PO log (`PO No.`, `Vendor Promise (Ship)`, `Sub. Status`, `Sched Ref`, `Prior Slips (days)`) | Chiller ships after its set date even in the best case; it is in Revise & Resubmit and has slipped twice. One date is in a different format (`06/15/2027`). |
| `manifest.json`, `chain.json` | Inputs for `holdpoint level` and `holdpoint chain` | |
| `GROUND_TRUTH.json` | The list above as data | Used only by `holdpoint selftest` to score the clean runs. Nothing in `src/` reads sample names or expected answers. |

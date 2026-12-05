# Demo script (5 minutes)

Record at 1440×900 with The Desk open (`uv run holdpoint desk`). Run the chain once before recording so the cache
is warm, then run it again on camera: the second run replays cached model calls and shows the same receipts.
**Say only numbers that are on screen or in docs/SCORECARD.md from that run.** If a number isn't there, don't say it.

| Time | On screen | Say |
|---|---|---|
| 0:00–0:20 | Title block: SHEET H-03, DRAWN BY: the agents, CHECKED BY: you | "Bid leveling is where fine print turns into change orders. HOLDPOINT is three specialists that read the fine print, show their receipts, and stop when they're not sure." |
| 0:20–0:45 | File tray: drop `samples/project_alpha` (label it synthetic out loud) | "Four bids, four formats: PDF, Excel, Word, and one with a scanned page. A spec, a submittal, a schedule and a PO log. All synthetic, made by us." |
| 0:45–1:30 | Ledger fills: scope matrix with stamps | Click a Halvex cell that says excluded. Source viewer jumps to the footnote, quote highlighted. "Arc-flash study, excluded, in a footnote. The quote is checked by Python against the page, not by the model. VERIFIED means the exact words are there." |
| 1:30–2:00 | Corvane arithmetic finding | "Corvane's lines add to one number and its total says another. Python re-added it. The leveled price shows both until someone decides." Open the hold drawer. |
| 2:00–2:30 | Hold drawer: answer the Corvane total question | "We don't guess which number governs. We ask. Answering recomputes everything without another model call." Show the ranking move (or not), as it happens. |
| 2:30–2:50 | Pemberly-Vost scanned page | Show either the vision transcription (capped at 0.70 confidence) or the *Not read* line, whichever the run did. "If we can't read a page, we say so." |
| 2:50–3:30 | Chain result: compliance on the chosen vendor's submittal | "The chain checks the submittal of whoever we'd award to. SPD: 160 kA against 200 required, deviation, both receipts. IR windows: missing." Then the delivery line for the proposed award, with the resubmittal cycle added. |
| 3:30–4:00 | Award memo, **Before you sign** box | "The memo is a template over verified findings. It can't say anything the findings don't. Everything still open is a checkbox here." |
| 4:00–4:30 | Press **Plant a trap** | "We attack ourselves. This inserts an exclusion into one bid's text and re-runs." Show the result card: caught or missed, with the receipt. Read the result as shown. |
| 4:30–4:50 | docs/SCORECARD.md | Read the recall, false alarms, receipts-verified and calls/tokens/seconds from the table. "Paid: zero dollars. Free tier." |
| 4:50–5:00 | MCP tools list in Claude Desktop (or the `serve --mcp` command) | "Amber can call all of this over MCP. Same envelope, same receipts, same hold points." |

One joke budget: the empty-state line ("We'll read the fine print") or "No hold points. Suspicious, but fine." Not both.

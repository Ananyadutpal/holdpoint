# Deck outline (9 slides)

Same look as The Desk: background #1E1F22, text #DCDDDE, muted #8E9297, gridlines #33353A. One accent, orange
#F28C28, and only for things that need a person. System UI font, two weights, monospace only for IDs and file names.
Flat: no gradients, shadows or stock photos. **Every number on a slide comes from docs/SCORECARD.md
or a run's envelope. If it wasn't measured, the slide says "not measured".**

1. **HOLDPOINT.** Specialist agents for construction procurement that know when to stop.
   Every answer has a receipt. Every doubt has a hold point. Team names, Track 03.
2. **The problem.** Bid leveling, submittal review and delivery tracking are read-heavy and error-prone; the
   expensive mistakes are in footnotes, second sheets and scanned T&Cs. A confident wrong answer is worse than none.
3. **What we built.** Three specialists + chain (one table: input → output). Screenshot of a chain run on The Desk: the verdict, the ledger, Needs a person.
4. **Receipts.** One finding, its quote highlighted on the source page, marked verified. How verification works in
   three lines: exact or fuzzy ≥ 92 with every number matching; Python, not the model.
5. **Hold points.** One hold point row: number, one-line question, its options. List the reasons we stop (receipt failed,
   missing evidence, low confidence, skeptic objects, ambiguous scope, unknown entity, disagreement). Answering
   recomputes with no new model call.
6. **The chain.** Leveler → Compliance on the chosen vendor → Delivery Risk with resubmittal cycle → Award Memo with
   Before-you-sign box. Screenshot of the memo.
7. **We attack ourselves.** The five traps. Scorecard table from docs/SCORECARD.md: recall, false alarms,
   receipts verified, hold rate, per model. Paid: $0.00; list-price reference labelled as reference.
8. **Honest limits.** Three bullets from "What it gets wrong" and the free-tier section of the README.
9. **Plug into Amber.** MCP tool list, one Envelope JSON snippet, the 3-command setup. Repo link.

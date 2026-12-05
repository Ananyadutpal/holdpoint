# Deck outline (9 slides)

Same palette and type as The Desk (night): page #121416, sheet #1B1E21, ink #E7E9EA, graphite #9AA1A8; orange #FF7A1A
only for hold points, pink #FF5C93 only for skeptic objections, green #3FB77D only for verified. Barlow Condensed
headings, Source Serif body, JetBrains Mono for numbers. Flat: no gradients, glows or stock photos. **Every number on a slide comes from docs/SCORECARD.md
or a run's envelope. If it wasn't measured, the slide says "not measured".**

1. **HOLDPOINT.** Specialist agents for construction procurement that know when to stop.
   Every answer has a receipt. Every doubt has a hold point. Team names, Track 03.
2. **The problem.** Bid leveling, submittal review and delivery tracking are read-heavy and error-prone; the
   expensive mistakes are in footnotes, second sheets and scanned T&Cs. A confident wrong answer is worse than none.
3. **What we built.** Three specialists + chain (one table: input → output). Screenshot of a chain run on The Desk: decision strip, leveling ledger, Before you sign.
4. **Receipts.** One finding, its quote highlighted on the source page, VERIFIED stamp. How verification works in
   three lines: exact or fuzzy ≥ 92 with every number matching; Python, not the model.
5. **Hold points.** One hold point row: ID, vendor, one-line question, its option buttons. List the reasons we stop (receipt failed,
   missing evidence, low confidence, skeptic objects, ambiguous scope, unknown entity, disagreement). Answering
   recomputes with no new model call.
6. **The chain.** Leveler → Compliance on the chosen vendor → Delivery Risk with resubmittal cycle → Award Memo with
   Before-you-sign box. Screenshot of the memo.
7. **We attack ourselves.** The five traps. Scorecard table from docs/SCORECARD.md: recall, false alarms,
   receipts verified, hold rate, per model. Paid: $0.00; list-price reference labelled as reference.
8. **Honest limits.** Three bullets from "What it gets wrong" and the free-tier section of the README.
9. **Plug into Amber.** MCP tool list, one Envelope JSON snippet, the 3-command setup. Repo link.

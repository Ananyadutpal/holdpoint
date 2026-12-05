# Decisions

Short log of choices made while building, newest last. Each says what we chose and why.

1. **Free providers only.** No Anthropic API. Adapters for Gemini (google-genai), any OpenAI-compatible endpoint, and Ollama. Model IDs come from the environment only.
2. **Synthetic spec, not UFGS.** We tried to pull UFGS 26 23 00 from wbdg.org on 2026-12-06 to quote real clauses. The page is rendered by JavaScript and our fetcher got 7 characters back, so we could not verify the section number, title or text. We wrote our own spec and labelled it synthetic. The standard numbers it cites (UL 1558, IEEE C37.20.1, UL 1066, IEEE C37.13, UL 1449, ANSI C12.20, NETA ATS) are real designations, cited by number only.
3. **Second extraction pass is deterministic.** The confidence formula wants two independent readings of each key number. A second LLM call per number would double our free-tier quota use, so pass B is a regex money parser run over the verified quote. Agreement means the LLM's number literally appears in its own quote.
4. **Confidence weights 0.35 / 0.30 / 0.20 / 0.15** (self, receipt, skeptic, agreement). With 0.40 on self-rating, a verified skeptic objection scored exactly 0.75 and slipped past the hold threshold. Shifting 0.05 to the skeptic fixed that. Covered by `tests/test_trust.py::test_confidence_formula`.
5. **Extraction and computation are separate.** Every specialist saves what the model read (with verified receipts) to the run directory, then computes results in plain Python. Resolving a hold point re-runs only the computation, so answering a question never costs another model call.
6. **Hold-point ids are derived from what they are about** (`HP-` + 4 hex of a key), so they stay stable when results are recomputed after a resolution.
7. **Mutations for selftest act on ingested text**, not on the original files. That keeps the traps format-independent (PDF, DOCX, XLSX, CSV all get the same treatment) and deterministic.
8. **Venv outside the repo on this machine.** The session folder path is long enough that `.venv/Lib/site-packages/reportlab/...` broke Windows' 260-character limit. We set `UV_PROJECT_ENVIRONMENT` to a short path while developing. Normal checkouts don't need this.
9. **Leveled prices are ranges.** Excluded scope adds the low-high range other bidders priced it at; scope that a bid doesn't mention adds 0 to the high of that range (it may be in the lump sum, it may not). A bid's total that doesn't add up contributes both numbers to its range until a human says which governs.
10. **Clarification emails and the award memo are templates, not model output.** They only restate verified findings, so they cannot introduce anything new.

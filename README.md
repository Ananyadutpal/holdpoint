# HOLDPOINT

**Specialist agents for construction procurement that know when to stop.**
Every answer has a receipt. Every doubt has a hold point.

Kaya AI Grand Challenge, Track 03: Vertical Agents (Amber sub-agents). Team: Ananya Dutpal, Dheeraj Kurapati (Students).

---

A bid leveling sheet is only as good as the fine print someone actually read. We built three specialists an
estimator would hand work to, plus a chain that runs them in order:

| Specialist | Takes | Gives back |
|---|---|---|
| **Bid Leveler** | a folder of bids (PDF, DOCX, XLSX, CSV, TXT) and the spec if there is one | scope matrix (included / excluded / by others / allowance / not mentioned / ambiguous), conditions found wherever they hide, every bid re-added in Python, leveled prices as ranges, an award recommendation or a hold, an Excel sheet with live formulas, clarification email **drafts** (never sent), an award memo |
| **Spec & Submittal Compliance** | spec + a vendor's submittal | one line per atomic requirement: complies / deviates / missing / unclear, with a spec receipt and a submittal receipt; numbers compared with units in Python (pint) |
| **Delivery Risk** | schedule export + PO log + as-of date | items ranked by buffer = need-by − (promised + transit), as ranges, with assumptions labelled *assumption, not data*; the model only writes the suggested next action |
| **Chain** | `chain.json` | Leveler → Compliance on the chosen vendor's submittal → Delivery Risk with the proposed award added (and a resubmittal cycle if the submittal deviates) → Award Memo with a **Before you sign** box |

When a specialist is not sure, it does not guess. It opens a **hold point**: a question for a human, the options,
and the receipts behind it. Answer it and the results recompute without another model call.

## Setup (3 commands)

You need [uv](https://docs.astral.sh/uv/) and a free API key from one provider (we used Google AI Studio's free tier).

```bash
uv sync
cp .env.example .env        # then paste your key into GEMINI_API_KEY (or set up another provider, see below)
uv run holdpoint desk       # opens The Desk at http://127.0.0.1:8765
```

Then type `samples/project_alpha` into the path box and press **Level**, or **Run chain on folder**.

Command line, same thing:

```bash
uv run holdpoint level samples/project_alpha
uv run holdpoint comply --spec samples/project_alpha/spec/26_23_00_switchgear_spec.pdf --submittal samples/project_alpha/submittals/corvane_cps_sg4k_submittal.pdf
uv run holdpoint risk --schedule samples/project_alpha/schedule/schedule_export.csv --po samples/project_alpha/schedule/po_log.csv --as-of 2026-12-06
uv run holdpoint chain samples/project_alpha
uv run holdpoint holds <run_id>                       # what needs a human
uv run holdpoint resolve <run_id> HP-xxxx "<choice>"  # answer one; results recompute, no model call
uv run holdpoint resume <run_id>                      # continue a run that hit a rate limit or crashed
uv run holdpoint verify <run_id>                      # re-check every receipt against the source text
uv run holdpoint selftest                             # plant traps, score ourselves, write docs/SCORECARD.md
```

The specialist commands take `--json` to print the envelope instead of the report.

*Windows note:* if your checkout path is very deep, `uv sync` can hit the 260-character path limit inside
`site-packages`. Set `UV_PROJECT_ENVIRONMENT` to a short folder (for example `C:\venvs\holdpoint`) before `uv sync`.

## Use it from Amber or Claude Desktop (MCP)

```bash
uv run holdpoint serve --mcp      # stdio
```

Tools: `level_bids`, `check_compliance`, `assess_delivery_risk`, `run_chain`, `get_run`, `verify_receipts`,
`list_hold_points`, `resolve_hold_point`. Resources: `holdpoint://runs/{run_id}/progress` and
`holdpoint://runs/{run_id}/envelope`. A run that takes longer than `wait_seconds` keeps going in the background
and the tool returns its `run_id` and progress resource; `get_run` fetches the envelope when it's done.

Claude Desktop (`claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "holdpoint": {
      "command": "uv",
      "args": ["--directory", "/absolute/path/to/holdpoint", "run", "holdpoint", "serve", "--mcp"]
    }
  }
}
```

The server reads the provider and key from `.env` in the repo folder, so the key stays out of the client config.

## One data format

Every specialist takes a pydantic v2 request and returns the same **Envelope**: `findings` (each with `receipts`,
`confidence`, `confidence_parts`, and a `hold_point_id` if it's held), `hold_points`, `skipped` (what we could not
read, said plainly), `result` (specialist-specific), `outputs` (files written), `upstream` (runs this one built on)
and `metrics`. JSON Schemas are in [`schemas/`](schemas/) (`uv run holdpoint schemas` regenerates them).

A **Receipt** is `{doc_id, page_or_row, quote, verified, match_score}`. `page_or_row` is a page number for documents
and `Sheet!R12` for spreadsheets, where the quote is the row's cells joined with ` | `.

## How the trust layer works

None of this depends on which model you use.

1. **Receipts are checked by Python, not by the model.** Each quote is normalised (Unicode, quotes, dashes,
   hyphenated line breaks) and searched for on the cited page. An exact match scores 100. Fuzzy matching is
   allowed only for quotes of 20+ characters at ≥ 92, and only if **every number in the quote** appears in the
   matched text, so "65 kA" can't verify against "42 kA". If the quote is on a different page, we correct the page.
2. **Closed world.** An entity guard pulls standards, model numbers and organisation names out of every claim and
   checks them against the input text. Anything not found is replaced with `[unverified entity]` and held.
3. **Arithmetic and units are Python.** Bids are re-added (base, tax and allowance combinations). Leveling adders
   come only from the bidder's own option price or other bidders' prices, never from a model's estimate. Compliance
   comparisons go through pint, so 104 °F against a 40 °C limit is handled correctly.
4. **A skeptic** (the fast model) reads each positive claim with the source and tries to prove it wrong. An objection
   counts only if its own receipt verifies.
5. **Confidence** = 0.35·self-rating + 0.30·receipt + 0.20·skeptic + 0.15·agreement, where agreement checks the
   model's number against a regex parse of its own verified quote. Pages read by vision are capped at 0.70.
   Below **0.75**, the item becomes a hold point. Weights are in `config/holdpoint.toml`; why these weights is in
   [DECISIONS.md](DECISIONS.md).
6. **Hold, don't guess.** Holds open for: a receipt that doesn't verify, missing evidence, low confidence, the
   skeptic objecting, ambiguous scope (including a bid that contradicts itself), an unknown entity, and two readings
   that disagree. A critical scope item a bid doesn't mention is held, not assumed. The award is held when the top two
   are within 3% after leveling or a critical gap is open.
7. **Extract once, compute many.** What the model read is saved; everything after is plain Python. Answering a hold
   point recomputes the run with no new model call. "Ask vendor (keep held)" keeps the item open.
8. **Nothing is silently dropped.** Long documents are batched, never truncated. A scanned page with no text layer
   is transcribed by a vision-capable model, or, if there isn't one, listed under *Not read* and held.

## Models and providers

Bring your own key. Nothing in `src/` names a model; the provider and models come from the environment.

| Setting | What it does |
|---|---|
| `HOLDPOINT_PROVIDER` | `gemini` (google-genai), `openai_compat` (any OpenAI-compatible base URL + key: Groq, OpenRouter, NIM ...) or `ollama` |
| `HOLDPOINT_MODEL_MAIN` / `HOLDPOINT_MODEL_FAST` | main model reads documents; fast model does the skeptic, header mapping and suggested actions |
| `HOLDPOINT_FALLBACKS` | ordered providers to fail over to after retries (exponential backoff with jitter) |
| `HOLDPOINT_MAX_CALLS` | hard call budget per run (default 60); when it runs out, the rest is held, not guessed |
| `HOLDPOINT_CACHE` | record/replay cache of model calls, on by default for development, gitignored |

Rate limits are enforced client-side with a per-provider token bucket (`config/holdpoint.toml`: Gemini 8 requests
and 200k tokens per minute, concurrency 1). Those are our conservative settings; check your provider's current free-tier limits and adjust.

What we configured: Gemini free tier, `gemini-3.6-flash` (main) and `gemini-3.5-flash-lite` (fast).
**Which models actually produced the numbers below is recorded per run in the scorecard.**

We have **not** run HOLDPOINT on Ollama, so we don't claim it works offline. The adapter is there; it is unmeasured.

## Measured cost and latency

Cost is **$0.00 paid**: free tiers only. Each run also records a *list-price reference*: what the same tokens would
cost at claude-haiku-5-5's list price ($0.10 / $0.50 per million tokens in / out, checked 2026-12-06). That figure
is informational. Nobody paid it.

| What | Provider / models | Calls (+cached) | Tokens in / out | Seconds | List-price reference |
|---|---|---|---|---|---|
| Delivery Risk on the sample, no model (matcher only) | none | 0 | 0 / 0 | 0.1 | $0 |
| Chain on the sample, no key configured (fails honestly, everything held) | none | 0 | 0 / 0 | 2.4 | $0 |
| Bid Leveler, Compliance, Chain with a model | not measured | not measured | not measured | not measured | not measured |

Per-run numbers are in each envelope's `metrics` and in [docs/SCORECARD.md](docs/SCORECARD.md).

## Scorecard

`uv run holdpoint selftest` attacks our own sample. It runs the specialists on the clean files (the controls), scores
them against the issues we wrote into the sample on purpose (`samples/project_alpha/GROUND_TRUTH.json`), then plants
traps in the ingested text and re-runs:

- an exclusion inserted against an item the bid includes
- a shorter validity period
- a rating lowered (65 kA → 42 kA)
- a promised delivery date pushed 35 days
- a stated total that no longer matches its lines

A trap counts as caught only if a finding or hold point cites the mutated text **with a verified receipt**. A false
alarm is the clean run already flagging the trap's signature. The table reports recall, false alarms, known issues
found, % receipts verified, hold rate, calls, tokens, seconds and cost, per provider and model.
See [docs/SCORECARD.md](docs/SCORECARD.md); rows that didn't run say *not measured*.

## What the free tier cost us in accuracy

Not measured yet as a number: we have no paid-model baseline to compare against, and we won't invent one. What we
can say from how it's built:

- **Fewer second opinions.** The confidence formula wants two independent readings of each number. A second model
  call per number would double our quota use, so the second reading is a regex over the verified quote. That catches
  a model misquoting its own source; it does not catch a model that quoted the wrong line.
- **A small skeptic.** The skeptic runs on the fast model to save quota. A weaker skeptic objects less, so more
  weight rests on the receipt check.
- **One call at a time.** Concurrency 1 to stay under free rate limits makes a four-bid package take minutes, not seconds.
- **Scanned pages depend on the model.** If the configured model has no image input, scanned pages are held rather
  than read.

## What it gets wrong

- **Lump sums stay lumped.** When a bid prices start-up and training as one line, we mark both included at the lump
  price; we don't invent a split.
- **Silent scope gives wide ranges.** A bid that doesn't mention an item gets 0 to the highest other price added. That's
  honest about what we don't know, and it can make the ranking look less decisive than an estimator would.
- **Without a model, the column matcher is cautious.** It maps the sample's renamed headers correctly but scores itself
  0.69 on partial matches, so it asks a human about columns a person would map in a second.
- **Lead time is counted from the as-of date** in the chain (i.e. award today). That's labelled an assumption, but it is one.
- **Compliance checks only the requirements it extracted.** If the model misses a requirement in the spec, nothing
  flags the miss. The skeptic checks claims; it does not look for absent requirements.
- **The entity guard is regex.** It can hold a model number that is in the document but formatted differently
  (spaces, dashes).
- **The delivery trap is lenient.** It counts a catch when the recomputed item uses the new date with a verified row
  receipt, even if the item was already late.
- **One currency per package.** Mixed-currency bids are not converted.
- **Our recall numbers are on our own synthetic sample.** Recall on real bid packages is not measured.

## Data

Everything in `samples/` is synthetic and labelled as such in every file: Project Alpha, a 480 V switchgear package
with a spec, four bids from fictional companies in four formats (one with a scanned page), a submittal with one
deviation and one missing item, and a schedule export and PO log with mismatched column names. It was generated by
[`tools/make_samples.py`](tools/make_samples.py); [samples/README.md](samples/README.md) says how and what's planted.
The spec is ours, not a published UFGS section (see DECISIONS.md #2). No confidential data.

## Repository

```
src/holdpoint/          the package (no sample names, no expected answers)
  specialists/          leveler, compliance, delivery, chain
  llm/                  provider adapters, rate limiter, retries, failover, cache, journal
  verify.py entities.py confidence.py units.py   the trust layer
  desk/                 The Desk (FastAPI + plain JS, fonts bundled)
  selftest/             mutation engine, trap detection, scorecard
  mcp_server.py         MCP server
schemas/                JSON Schemas for every shared model
samples/project_alpha/  synthetic sample package + GROUND_TRUTH.json
tests/                  pytest on the deterministic parts only, no API calls
docs/                   SCORECARD.md, demo-script.md, deck-outline.md
DECISIONS.md            what we chose and why
```

`uv run pytest` runs the tests (33, no network).

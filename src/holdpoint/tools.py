"""Standalone receipt re-check. No model calls: every quote is matched again against the source text."""
from __future__ import annotations

import json
from pathlib import Path

from .config import runs_dir
from .models import Document, Envelope
from .verify import verify


def _docs_for(run_ids: list[str]) -> dict[str, Document]:
    docs: dict[str, Document] = {}
    for rid in run_ids:
        p = runs_dir() / rid / "docs.json"
        if p.exists():
            for k, v in json.loads(p.read_text(encoding="utf-8")).items():
                docs.setdefault(k, Document.model_validate(v))
    return docs


def load_any(envelope: str) -> Envelope:
    p = Path(envelope)
    if p.suffix.lower() == ".json" and p.exists():
        return Envelope.model_validate_json(p.read_text(encoding="utf-8"))
    q = runs_dir() / envelope / "envelope.json"
    if q.exists():
        return Envelope.model_validate_json(q.read_text(encoding="utf-8"))
    raise FileNotFoundError(f"{envelope} is neither an envelope file nor a run id")


def verify_envelope_receipts(envelope: str) -> dict:
    env = load_any(envelope)
    docs = _docs_for([env.run_id] + list(env.upstream))
    checked, ok, changed, missing_docs = 0, 0, [], set()
    envs = [env]
    if env.specialist == "chain":  # check the steps' receipts too
        for rid in env.upstream:
            try:
                envs.append(load_any(rid))
            except FileNotFoundError:
                pass
    items = [(f.id, r) for e in envs for f in e.findings for r in f.receipts]
    items += [(h.id, r) for e in envs for h in e.hold_points for r in h.receipts]
    seen = set()
    for owner, r in items:
        sig = (r.doc_id, r.page_or_row, r.quote)
        if sig in seen:
            continue
        seen.add(sig)
        if r.doc_id not in docs:
            missing_docs.add(r.doc_id)
            continue
        checked += 1
        now = verify(r, docs)
        ok += now.verified
        if now.verified != r.verified:
            changed.append({"on": owner, "doc_id": r.doc_id, "page_or_row": r.page_or_row, "quote": r.quote[:120],
                            "claimed": r.verified, "now": now.verified, "score": now.match_score})
    return {"run_id": env.run_id, "specialist": env.specialist, "receipts_checked": checked, "verified_now": ok,
            "pct_verified": round(100 * ok / checked, 1) if checked else None, "disagree_with_envelope": changed,
            "documents_not_available": sorted(missing_docs)}

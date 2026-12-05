"""Confidence formula. Documented in the README; keep the two in step.

confidence = 0.35*self + 0.30*receipt + 0.20*skeptic + 0.15*agreement, then capped:
  self       model's own rating, 0-1 (1.0 for values Python computed itself)
  receipt    mean over receipts of match_score/100; a failed receipt counts 0; no receipt = 0
  skeptic    agrees 1.0 | objection without a verified quote 0.9 | not run 0.6 | objects (verified) 0.0
  agreement  second extraction agrees 1.0 | not applicable 0.6 | disagrees 0.0
  caps       any receipt on a vision-transcribed page: max 0.70
"""
from __future__ import annotations

from .config import settings, trust
from .models import Finding, Receipt

SKEPTIC_VALUE = {"agrees": 1.0, "objection_unproven": 0.9, "not_run": 0.6, "objects": 0.0}


def score(
    self_rating: float,
    receipts: list[Receipt],
    skeptic: str = "not_run",
    agreement: bool | None = None,
    vision: bool = False,
    receipt_override: float | None = None,
) -> tuple[float, dict[str, float]]:
    w = settings()["confidence_weights"]
    s = max(0.0, min(1.0, float(self_rating)))
    r = sum((x.match_score / 100.0) if x.verified else 0.0 for x in receipts) / len(receipts) if receipts else 0.0
    if receipt_override is not None:  # absence confirmed by a deterministic search of the whole document
        r = receipt_override
    k = SKEPTIC_VALUE.get(skeptic, 0.6)
    a = 0.6 if agreement is None else (1.0 if agreement else 0.0)
    c = w["self"] * s + w["receipt"] * r + w["skeptic"] * k + w["agreement"] * a
    parts = {"self": round(s, 3), "receipt": round(r, 3), "skeptic": k, "agreement": a}
    if vision:
        cap = trust("vision_confidence_cap")
        if c > cap:
            parts["vision_cap"] = cap
        c = min(c, cap)
    return round(c, 3), parts


def rescore(f: Finding, vision: bool | None = None) -> Finding:
    vis = vision if vision is not None else f.source_mode == "vision"
    c, parts = score(f.confidence_parts.get("self", 0.8), f.receipts, f.skeptic,
                     None if f.confidence_parts.get("agreement", 0.6) == 0.6 else f.confidence_parts["agreement"] == 1.0, vis)
    if f.values.get("human_confirmed"):
        c, parts = 1.0, {**parts, "human": 1.0}
    f.confidence, f.confidence_parts = c, parts
    return f


def below_threshold(c: float) -> bool:
    return c < trust("hold_threshold")

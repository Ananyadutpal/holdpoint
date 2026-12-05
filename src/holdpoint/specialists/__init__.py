"""Specialist registry plus hold-point resolution, which every specialist shares."""
from __future__ import annotations

import json

from ..config import runs_dir
from ..models import Envelope
from ..run import Run, load_envelope, now_iso


def specialist_of(run_id: str) -> str:
    req = json.loads((runs_dir() / run_id / "request.json").read_text(encoding="utf-8"))
    return req["specialist"]


def recompute(run_id: str) -> Envelope:
    sp = specialist_of(run_id)
    if sp == "bid_leveler":
        from .leveler import recompute as rc
    elif sp == "compliance":
        from .compliance import recompute as rc
    elif sp == "delivery_risk":
        from .delivery import recompute as rc
    elif sp == "chain":
        from .chain import recompute as rc
    else:
        raise ValueError(f"unknown specialist {sp}")
    return rc(run_id)


def resolve_hold(run_id: str, hold_point_id: str, choice: str, resolved_by: str = "human", note: str | None = None) -> Envelope:
    env = load_envelope(run_id)
    h = next((x for x in env.hold_points if x.id == hold_point_id), None)
    if h is None:
        raise KeyError(f"No hold point {hold_point_id} in run {run_id}")
    run = Run(env.specialist, run_id)
    res = run.load_state("resolutions") or {}
    res[hold_point_id] = {"choice": choice, "resolved_by": resolved_by, "note": note, "at": now_iso(),
                          "question": h.question_for_human}
    run.save_state("resolutions", res)
    run.audit("hold_resolved", hold_point_id=hold_point_id, choice=choice, resolved_by=resolved_by, note=note)
    return recompute(run_id)

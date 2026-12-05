"""MCP server (stdio). Amber, Claude Desktop or any MCP client can call the specialists.

Every tool returns the shared Envelope JSON (schemas/Envelope.schema.json). Runs that take longer than
`wait_seconds` keep going in the background; the tool returns the run_id and a progress resource
(holdpoint://runs/{run_id}/progress), and get_run fetches the envelope when it's done.
"""
from __future__ import annotations

import json
import threading
import traceback
from typing import Any

from mcp.server.mcpserver import MCPServer

from .config import runs_dir
from .run import new_run_id

server = MCPServer(
    name="holdpoint",
    instructions=("Specialist agents for construction procurement that know when to stop. Every finding carries "
                  "receipts (document, page or row, verbatim quote) and a confidence. Items below the threshold come "
                  "back as hold points: ask the human, then call resolve_hold_point. Never present a held item as settled."),
)

_jobs: dict[str, dict[str, Any]] = {}


def _env_dict(env) -> dict:
    return json.loads(env.model_dump_json())


def _start(specialist: str, fn, wait_seconds: int) -> dict:
    rid = new_run_id(specialist)
    job: dict[str, Any] = {"done": False, "env": None, "error": None}
    _jobs[rid] = job

    def work():
        try:
            job["env"] = fn(rid)
        except Exception as e:  # report, don't crash the server
            job["error"] = f"{type(e).__name__}: {e}"
            (runs_dir() / rid).mkdir(parents=True, exist_ok=True)
            (runs_dir() / rid / "error.txt").write_text(traceback.format_exc(), encoding="utf-8")
        finally:
            job["done"] = True

    t = threading.Thread(target=work, daemon=True)
    t.start()
    t.join(timeout=max(0, wait_seconds))
    return _job_result(rid)


def _job_result(run_id: str) -> dict:
    job = _jobs.get(run_id)
    if job and job["error"]:
        return {"run_id": run_id, "status": "failed", "error": job["error"]}
    if job and job["done"] and job["env"] is not None:
        return _env_dict(job["env"])
    p = runs_dir() / run_id / "envelope.json"
    if p.exists() and (job is None or job["done"]):
        return json.loads(p.read_text(encoding="utf-8"))
    return {"run_id": run_id, "status": "running", "progress_resource": f"holdpoint://runs/{run_id}/progress",
            "progress": _progress(run_id), "next": "Call get_run with this run_id."}


def _progress(run_id: str) -> dict:
    p = runs_dir() / run_id / "progress.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"run_id": run_id, "state": "unknown"}


@server.tool()
def level_bids(path: str, provider: str | None = None, wait_seconds: int = 240) -> dict:
    """Level bids for one package. `path` is a folder of bids (and optional spec) or a manifest.json.
    Returns an Envelope: scope matrix, leveled prices as ranges, conditions, recommendation or hold points,
    plus an Excel leveling sheet, clarification email drafts (never sent) and an award memo."""
    from .specialists.leveler import level_bids as fn

    return _start("bid_leveler", lambda rid: fn(path=path, run_id=rid, provider=provider), wait_seconds)


@server.tool()
def check_compliance(spec_docs: list[str], submittal_docs: list[str], vendor: str | None = None,
                     provider: str | None = None, wait_seconds: int = 240) -> dict:
    """Check a vendor submittal against the spec, requirement by requirement: complies / deviates / missing /
    unclear, each with a spec receipt and a submittal receipt. Numbers are compared with units in Python."""
    from .specialists.compliance import check_compliance as fn

    return _start("compliance", lambda rid: fn(spec_docs, submittal_docs, vendor=vendor, run_id=rid, provider=provider),
                  wait_seconds)


@server.tool()
def assess_delivery_risk(schedule_file: str, po_file: str, as_of_date: str, transit_days: str = "3-10",
                         resubmittal_cycle_days: str = "14-28", provider: str | None = None, wait_seconds: int = 240) -> dict:
    """Rank purchase orders by delivery risk against the schedule. Buffers are computed in Python as ranges;
    transit and resubmittal times are labelled assumptions. Unsure column mappings come back as hold points."""
    from .specialists.delivery import assess_delivery_risk as fn

    return _start("delivery_risk", lambda rid: fn(schedule_file, po_file, as_of_date, transit=transit_days,
                                                   resubmittal=resubmittal_cycle_days, run_id=rid, provider=provider),
                  wait_seconds)


@server.tool()
def run_chain(path: str, provider: str | None = None, wait_seconds: int = 300) -> dict:
    """Leveler -> Compliance on the chosen vendor's submittal -> Delivery Risk -> Award Memo with a
    'Before you sign' box. `path` is a chain.json or a folder containing one."""
    from .specialists.chain import run_chain as fn

    return _start("chain", lambda rid: fn(path, provider=provider, run_id=rid), wait_seconds)


@server.tool()
def get_run(run_id: str) -> dict:
    """Fetch a run's Envelope, or its progress if it is still running."""
    return _job_result(run_id)


@server.tool()
def verify_receipts(envelope: str) -> dict:
    """Re-check every receipt in an envelope (file path or run_id) against the source text. No model calls."""
    from .tools import verify_envelope_receipts

    return verify_envelope_receipts(envelope)


@server.tool()
def list_hold_points(run_id: str, include_resolved: bool = False) -> list[dict]:
    """The questions a human must answer for this run, with options and the receipts behind each."""
    from .run import load_envelope

    env = load_envelope(run_id)
    return [json.loads(h.model_dump_json()) for h in env.hold_points if include_resolved or h.status == "open"]


@server.tool()
def resolve_hold_point(run_id: str, hold_point_id: str, choice: str, resolved_by: str = "human",
                       note: str | None = None) -> dict:
    """Record a human's answer and recompute the run (no new model calls). Choices that start with
    'Ask vendor' keep the item held. Returns the updated Envelope."""
    from .specialists import resolve_hold

    return _env_dict(resolve_hold(run_id, hold_point_id, choice, resolved_by=resolved_by, note=note))


@server.resource("holdpoint://runs/{run_id}/progress", mime_type="application/json")
def run_progress(run_id: str) -> str:
    """Progress of a running specialist: step, done, total, state."""
    return json.dumps(_progress(run_id))


@server.resource("holdpoint://runs/{run_id}/envelope", mime_type="application/json")
def run_envelope(run_id: str) -> str:
    """The finished Envelope for a run."""
    p = runs_dir() / run_id / "envelope.json"
    return p.read_text(encoding="utf-8") if p.exists() else json.dumps({"run_id": run_id, "status": "not finished"})


def main() -> None:
    server.run("stdio")


if __name__ == "__main__":
    main()

"""A run: its directory, append-only audit log, step journal and hold-point ids."""
from __future__ import annotations

import hashlib
import json
import secrets
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import runs_dir
from .models import Envelope, HoldPoint, Metrics, Receipt


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_run_id(specialist: str) -> str:
    return f"{specialist[:3]}-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}"


class Run:
    def __init__(self, specialist: str, run_id: str | None = None, request: dict | None = None):
        self.specialist = specialist
        self.run_id = run_id or new_run_id(specialist)
        self.dir = runs_dir() / self.run_id
        self.resumed = (self.dir / "request.json").exists()
        (self.dir / "journal").mkdir(parents=True, exist_ok=True)
        (self.dir / "outputs").mkdir(exist_ok=True)
        self._lock = threading.Lock()
        self.metrics = Metrics()
        self.t0 = time.time()
        self.progress: dict[str, Any] = {"run_id": self.run_id, "state": "running", "step": "start", "done": 0, "total": 0}
        if request is not None and not self.resumed:
            (self.dir / "request.json").write_text(json.dumps({"specialist": specialist, "request": request}, indent=2))
        self.audit("run_resumed" if self.resumed else "run_started", specialist=specialist)

    # ---------------------------------------------------------------- audit
    def audit(self, event: str, **data: Any) -> None:
        line = json.dumps({"ts": now_iso(), "run_id": self.run_id, "event": event, **data}, default=str)
        with self._lock, open(self.dir / "audit.jsonl", "a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    def step(self, name: str, done: int | None = None, total: int | None = None) -> None:
        self.progress["step"] = name
        if done is not None:
            self.progress["done"] = done
        if total is not None:
            self.progress["total"] = total
        (self.dir / "progress.json").write_text(json.dumps(self.progress))

    # -------------------------------------------------------------- journal
    def journal_get(self, k: str) -> dict | None:
        p = self.dir / "journal" / f"{k}.json"
        if p.exists():
            return json.loads(p.read_text(encoding="utf-8"))
        return None

    def journal_put(self, k: str, value: dict) -> None:
        (self.dir / "journal" / f"{k}.json").write_text(json.dumps(value), encoding="utf-8")

    # ---------------------------------------------------------------- state
    def save_state(self, name: str, data: Any) -> None:
        (self.dir / f"{name}.json").write_text(json.dumps(data, indent=1, default=str), encoding="utf-8")

    def load_state(self, name: str) -> Any:
        p = self.dir / f"{name}.json"
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None

    def output_path(self, name: str) -> Path:
        return self.dir / "outputs" / name

    def rel_output(self, name: str) -> str:
        """Output path relative to the runs folder, e.g. bid-.../outputs/award_memo.md"""
        return f"{self.run_id}/outputs/{name}"

    def finish(self, env: Envelope) -> Envelope:
        self.metrics.seconds = round(time.time() - self.t0, 2)
        env.metrics = self.metrics
        write_envelope(self.dir, env)
        self.progress["state"] = "done"
        self.step("done")
        self.audit("run_finished", findings=len(env.findings), hold_points=len(env.hold_points),
                   open_holds=len(env.open_holds()), seconds=self.metrics.seconds, calls=self.metrics.calls)
        return env


def write_envelope(run_dir: Path, env: Envelope) -> None:
    """envelope.json plus metrics.json (the Desk footer reads the latter)."""
    (run_dir / "envelope.json").write_text(env.model_dump_json(indent=1), encoding="utf-8")
    (run_dir / "metrics.json").write_text(env.metrics.model_dump_json(indent=1), encoding="utf-8")


def load_envelope(run_id: str) -> Envelope:
    p = runs_dir() / run_id / "envelope.json"
    if not p.exists():
        raise FileNotFoundError(f"No envelope for run {run_id}")
    return Envelope.model_validate_json(p.read_text(encoding="utf-8"))


def list_runs() -> list[dict]:
    out = []
    for d in sorted(runs_dir().iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        env = d / "envelope.json"
        prog = d / "progress.json"
        info = {"run_id": d.name}
        if env.exists():
            try:
                e = json.loads(env.read_text(encoding="utf-8"))
                info.update(specialist=e.get("specialist"), created_at=e.get("created_at"),
                            open_holds=sum(1 for h in e.get("hold_points", []) if h.get("status") == "open"),
                            findings=len(e.get("findings", [])))
            except Exception:
                pass
        elif prog.exists():
            info.update(json.loads(prog.read_text()))
        out.append(info)
    return out


class Holds:
    """Hold points with ids that stay stable across recomputation (derived from a key)."""

    def __init__(self, specialist: str, resolutions: dict[str, dict] | None = None):
        self.specialist = specialist
        self.items: dict[str, HoldPoint] = {}
        self.resolutions = resolutions or {}

    @staticmethod
    def make_id(k: str) -> str:
        return "HP-" + hashlib.sha1(k.encode()).hexdigest()[:4].upper()

    def open(self, k: str, reason: str, question: str, options: list[str] | None = None,
             blocking: list[str] | None = None, receipts: list[Receipt] | None = None) -> HoldPoint:
        hid = self.make_id(k)
        if hid in self.items:
            h = self.items[hid]
            for b in blocking or []:
                if b not in h.blocking:
                    h.blocking.append(b)
            return h
        h = HoldPoint(id=hid, specialist=self.specialist, reason_code=reason, question_for_human=question,
                      options=options or ["Accept as read", "Reject this finding"], blocking=blocking or [],
                      receipts=receipts or [])
        self._apply(h)
        self.items[hid] = h
        return h

    def _apply(self, h: HoldPoint) -> None:
        res = self.resolutions.get(h.id)
        if not res:
            return
        h.resolution, h.resolved_by, h.resolved_at = res.get("choice"), res.get("resolved_by"), res.get("at")
        # "Ask vendor (keep held)" records the answer but leaves the hold open
        h.status = "open" if "keep held" in (res.get("choice") or "").lower() else "resolved"

    def restore(self, data: dict) -> HoldPoint:
        """Re-create a hold raised during extraction, keeping its id."""
        h = HoldPoint.model_validate({**data, "status": "open", "resolution": None, "resolved_by": None, "resolved_at": None})
        self._apply(h)
        self.items[h.id] = h
        return h

    def resolution(self, k: str) -> str | None:
        r = self.resolutions.get(self.make_id(k))
        if not r or "keep held" in (r.get("choice") or "").lower():
            return None
        return r.get("choice")

    def all(self) -> list[HoldPoint]:
        return list(self.items.values())

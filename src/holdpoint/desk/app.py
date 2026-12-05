"""The Desk: a small FastAPI app that serves one static page and the JSON it reads."""
from __future__ import annotations

import json
import random
import shutil
import threading
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from ..config import ROOT, runs_dir
from ..models import Document, LevelerRequest
from ..report import status_counts, status_line
from ..run import list_runs, load_envelope, new_run_id

STATIC = Path(__file__).parent / "static"
app = FastAPI(title="HOLDPOINT Desk")
app.mount("/static", StaticFiles(directory=STATIC), name="static")
_threads: dict[str, dict] = {}


@app.middleware("http")
async def revalidate_static(request, call_next):
    # Without this, a browser that opened an older Desk keeps running the old script after an update.
    resp = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/runs")
def runs():
    return list_runs()[:40]


def _docs(run_id: str) -> dict[str, Document]:
    p = runs_dir() / run_id / "docs.json"
    if not p.exists():
        return {}
    return {k: Document.model_validate(v) for k, v in json.loads(p.read_text(encoding="utf-8")).items()}


@app.get("/api/runs/{run_id}")
def get_run(run_id: str):
    d = runs_dir() / run_id
    if not (d / "envelope.json").exists():
        prog = d / "progress.json"
        state = _threads.get(run_id, {})
        if state.get("error"):
            return JSONResponse({"run_id": run_id, "state": "failed", "error": state["error"]})
        return JSONResponse({"run_id": run_id, "state": "running",
                             "progress": json.loads(prog.read_text()) if prog.exists() else {}})
    env = load_envelope(run_id)
    trap = json.loads((d / "trap.json").read_text(encoding="utf-8")) if (d / "trap.json").exists() else None
    resolutions = json.loads((d / "resolutions.json").read_text(encoding="utf-8")) if (d / "resolutions.json").exists() else {}
    mp = d / "metrics.json"
    metrics = json.loads(mp.read_text(encoding="utf-8")) if mp.exists() else json.loads(env.metrics.model_dump_json())
    children = {}
    if env.specialist == "chain":  # the Desk shows the leveling ledger and per-step holds on the chain's first screen
        for rid in env.upstream:
            try:
                children[rid] = json.loads(load_envelope(rid).model_dump_json())
            except FileNotFoundError:
                pass
    return {"state": "done", "envelope": json.loads(env.model_dump_json()), "status_line": status_line(env),
            "status": status_counts(env), "metrics": metrics, "children": children,
            "trap": trap, "revision": len(resolutions)}


@app.get("/api/runs/{run_id}/doc/{doc_id}")
def get_doc(run_id: str, doc_id: str):
    docs = _docs(run_id)
    d = docs.get(doc_id)
    if not d:
        for rid in json.loads((runs_dir() / run_id / "envelope.json").read_text(encoding="utf-8")).get("upstream", []):
            d = _docs(rid).get(doc_id)
            if d:
                break
    if not d:
        raise HTTPException(404, "document not in this run")
    return {"id": d.id, "filename": d.filename, "kind": d.kind,
            "pages": [{"n": p.n, "text": p.text, "source_mode": p.source_mode, "label": p.label} for p in d.pages]}


@app.get("/api/runs/{run_id}/audit")
def audit(run_id: str):
    p = runs_dir() / run_id / "audit.jsonl"
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()[-200:]] if p.exists() else []


@app.get("/api/runs/{run_id}/file/{name}")
def get_file(run_id: str, name: str):
    p = (runs_dir() / run_id / "outputs" / name).resolve()
    if not str(p).startswith(str((runs_dir() / run_id / "outputs").resolve())) or not p.exists():
        raise HTTPException(404)
    return FileResponse(p, filename=name)


def _start(run_id: str, fn) -> None:
    _threads[run_id] = {"state": "running"}

    def go():
        try:
            fn()
            _threads[run_id]["state"] = "done"
        except Exception as e:  # surfaced in the UI as-is
            _threads[run_id] = {"state": "failed", "error": f"{type(e).__name__}: {e}"}

    threading.Thread(target=go, daemon=True).start()


class LevelBody(BaseModel):
    path: str
    specialist: str = "bid_leveler"


@app.post("/api/level")
def level(body: LevelBody):
    from ..specialists.leveler import level_bids

    p = Path(body.path)
    if not p.is_absolute():
        p = ROOT / p
    if not p.exists():
        raise HTTPException(400, f"{body.path} doesn't exist on this machine.")
    if (p / "chain.json").exists() and body.specialist == "chain":
        from ..specialists.chain import run_chain

        rid = new_run_id("chain")
        _start(rid, lambda: run_chain(str(p), run_id=rid))
        return {"run_id": rid}
    rid = new_run_id("bid_leveler")
    _start(rid, lambda: level_bids(str(p), run_id=rid))
    return {"run_id": rid}


@app.post("/api/upload")
async def upload(files: list[UploadFile] = File(...), paths: list[str] = Form(...)):
    from ..specialists.leveler import level_bids

    rid = new_run_id("bid_leveler")
    dest = runs_dir() / "_uploads" / rid
    for f, rel in zip(files, paths):
        rel_p = Path(*[part for part in Path(rel).parts[1:] if part not in ("..", "")]) if len(Path(rel).parts) > 1 else Path(f.filename)
        out = (dest / rel_p).resolve()
        if not str(out).startswith(str(dest.resolve())):
            continue
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "wb") as fh:
            shutil.copyfileobj(f.file, fh)
    _start(rid, lambda: level_bids(str(dest), run_id=rid))
    return {"run_id": rid}


class ResolveBody(BaseModel):
    choice: str
    note: str | None = None
    resolved_by: str = "human (Desk)"


@app.post("/api/runs/{run_id}/holds/{hold_id}")
def resolve(run_id: str, hold_id: str, body: ResolveBody):
    from ..specialists import resolve_hold

    resolve_hold(run_id, hold_id, body.choice, body.resolved_by, body.note)
    return get_run(run_id)


@app.post("/api/runs/{run_id}/plant-trap")
def plant_trap(run_id: str):
    """Add an exclusion for an item one bid includes, re-run on the changed text, and check whether it gets caught."""
    from ..selftest.detect import detect
    from ..selftest.mutate import insert_exclusion
    from ..specialists.leveler import level_bids

    env = load_envelope(run_id)
    if env.specialist != "bid_leveler":
        raise HTTPException(400, "Plant a trap works on a bid leveling run.")
    docs = _docs(run_id)
    state = json.loads((runs_dir() / run_id / "leveler_state.json").read_text(encoding="utf-8"))
    rnd = random.Random()
    cands = []
    for b in state["bids"]:
        for s in state["scope"]:
            m = env.result["matrix"][b["bid_id"]][s["id"]]
            if m["status"] == "included" and b["doc_ids"]:
                cands.append((b, s))
    if not cands:
        raise HTTPException(400, "No included scope item to plant an exclusion against.")
    b, s = rnd.choice(cands)
    did = b["doc_ids"][0]
    mutated, trap = insert_exclusion(docs[did], s["name"], seed=rnd.randint(0, 10_000))
    req = LevelerRequest.model_validate(state["request"])
    base = Path(state["base"])
    preloaded = {d.path: d for d in docs.values()}
    preloaded[docs[did].path] = mutated
    rid = new_run_id("bid_leveler")
    trap_info = {"trap": trap.model_dump(), "scope_id": s["id"], "bid_id": b["bid_id"], "source_run": run_id}

    def go():
        new_env = level_bids(req=req, base=base, run_id=rid, preloaded=preloaded)
        trap_info["result"] = detect(trap, new_env)
        (runs_dir() / rid / "trap.json").write_text(json.dumps(trap_info, indent=1), encoding="utf-8")

    _start(rid, go)
    return {"run_id": rid, "planted": trap.description}

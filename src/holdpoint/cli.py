"""holdpoint CLI. Every specialist runs standalone from here; `serve --mcp` exposes the same calls to agents."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Optional

import typer

app = typer.Typer(add_completion=False, no_args_is_help=True,
                  help="HOLDPOINT: procurement specialists that cite every answer and stop when unsure.")


def _out(env, as_json: bool) -> None:
    if as_json:
        sys.stdout.write(env.model_dump_json(indent=1) + "\n")
        return
    from .report import text_report

    typer.echo(text_report(env))


@app.command()
def level(path: str = typer.Argument(..., help="Bid folder, or manifest.json"),
          provider: Optional[str] = typer.Option(None, help="gemini | openai_compat | ollama (default: env)"),
          json_out: bool = typer.Option(False, "--json", help="Print the envelope JSON")):
    """Bid Leveler: common scope, hidden exclusions, re-added totals, leveled prices, award or hold."""
    from .specialists.leveler import level_bids

    _out(level_bids(path, provider=provider), json_out)


@app.command()
def comply(spec: list[str] = typer.Option(..., "--spec", help="Spec file(s)"),
           submittal: list[str] = typer.Option(..., "--submittal", help="Submittal file(s)"),
           vendor: Optional[str] = typer.Option(None), provider: Optional[str] = typer.Option(None),
           json_out: bool = typer.Option(False, "--json")):
    """Spec & Submittal Compliance: complies / deviates / missing / unclear, two receipts each."""
    from .specialists.compliance import check_compliance

    _out(check_compliance(spec, submittal, vendor=vendor, provider=provider), json_out)


@app.command()
def risk(schedule: str = typer.Option(..., help="Schedule CSV/XLSX"), po: str = typer.Option(..., help="PO / commitment log CSV/XLSX"),
         as_of: str = typer.Option(..., help="As-of date, YYYY-MM-DD"),
         transit: str = typer.Option("3-10", help="Transit days range (assumption)"),
         resubmittal: str = typer.Option("14-28", help="Resubmittal cycle days range (assumption)"),
         provider: Optional[str] = typer.Option(None), json_out: bool = typer.Option(False, "--json")):
    """Delivery Risk: buffer ranges per item, ranked, with suggested actions."""
    from .specialists.delivery import assess_delivery_risk

    _out(assess_delivery_risk(schedule, po, as_of, transit=transit, resubmittal=resubmittal, provider=provider), json_out)


@app.command()
def chain(path: str = typer.Argument(..., help="chain.json (or a folder containing one)"),
          provider: Optional[str] = typer.Option(None), json_out: bool = typer.Option(False, "--json")):
    """Leveler -> Compliance on the chosen vendor's submittal -> Delivery Risk -> Award Memo."""
    from .specialists.chain import run_chain

    _out(run_chain(path, provider=provider), json_out)


@app.command()
def holds(run_id: str, all_: bool = typer.Option(False, "--all", help="Include resolved")):
    """List hold points for a run."""
    from .run import load_envelope

    env = load_envelope(run_id)
    for h in env.hold_points:
        if h.status == "open" or all_:
            typer.echo(f"{h.id} [{h.status}] {h.reason_code}: {h.question_for_human}")
            typer.echo("    options: " + " | ".join(h.options) + (f"\n    resolution: {h.resolution}" if h.resolution else ""))


@app.command()
def resolve(run_id: str, hold_point_id: str, choice: str, by: str = typer.Option("human"),
            note: Optional[str] = typer.Option(None), json_out: bool = typer.Option(False, "--json")):
    """Answer a hold point. Downstream results are recomputed (no new model calls) and the answer is logged."""
    from .specialists import resolve_hold

    _out(resolve_hold(run_id, hold_point_id, choice, by, note), json_out)


@app.command()
def resume(run_id: str, json_out: bool = typer.Option(False, "--json")):
    """Continue a crashed or rate-limited run without repeating completed model calls."""
    from .config import runs_dir

    req = json.loads((runs_dir() / run_id / "request.json").read_text(encoding="utf-8"))
    sp, body = req["specialist"], req["request"]
    if sp == "bid_leveler":
        from .models import LevelerRequest
        from .specialists.leveler import level_bids

        env = level_bids(req=LevelerRequest.model_validate(body["request"]), base=Path(body["base"]), run_id=run_id)
    elif sp == "compliance":
        from .specialists.compliance import check_compliance

        env = check_compliance(body["spec_docs"], body["submittal_docs"], vendor=body.get("vendor"), run_id=run_id)
    elif sp == "delivery_risk":
        from .specialists.delivery import assess_delivery_risk

        env = assess_delivery_risk(body["schedule_file"], body["po_file"], body["as_of_date"], run_id=run_id,
                                   request_body=body)
    elif sp == "chain":
        from .specialists.chain import run_chain

        env = run_chain(body["path"], run_id=run_id)
    else:
        raise typer.BadParameter(f"can't resume specialist {sp}")
    _out(env, json_out)


@app.command("verify")
def verify_cmd(envelope: str = typer.Argument(..., help="Envelope JSON file or run_id")):
    """Re-check every receipt in an envelope against its source documents."""
    from .tools import verify_envelope_receipts

    typer.echo(json.dumps(verify_envelope_receipts(envelope), indent=1))


@app.command()
def selftest(cases: Optional[str] = typer.Option(None, help="Case folder(s), comma-separated. Default: every folder under "
                                                           "./samples that has a chain.json or manifest.json"),
             provider: Optional[str] = typer.Option(None, help="Provider(s), comma-separated; default env"),
             seeds: int = typer.Option(1, help="Mutation seeds per trap"),
             out: str = typer.Option("docs/SCORECARD.md"),
             rescore: bool = typer.Option(False, "--rescore", help="Re-match ground truth against the last run's envelopes; no model calls")):
    """Plant known traps in the sample documents, run the specialists, and score what they caught and what they flagged by mistake."""
    from .selftest import run_selftest
    from .selftest import rescore as do_rescore

    if rescore:
        typer.echo(do_rescore(out))
        return

    if cases:
        found = [c.strip() for c in cases.split(",")]
    else:
        root = Path("samples")
        found = sorted(str(d) for d in root.iterdir() if d.is_dir() and ((d / "chain.json").exists() or (d / "manifest.json").exists()))             if root.is_dir() else []
    if not found:
        raise typer.BadParameter("No case folders. Pass --cases or run from a folder with samples/<case>/manifest.json.")
    typer.echo(run_selftest(found,
                            [p.strip() for p in provider.split(",")] if provider else [None], seeds, out))


@app.command()
def serve(mcp: bool = typer.Option(True, "--mcp/--no-mcp", help="Run the MCP server on stdio")):
    """Run as an MCP server (stdio) so Amber or Claude Desktop can call the specialists."""
    from .mcp_server import main

    main()


@app.command()
def desk(host: str = "127.0.0.1", port: int = 8765):
    """Open The Desk: a review UI for findings, receipts and hold points."""
    import uvicorn

    typer.echo(f"The Desk: http://{host}:{port}")
    uvicorn.run("holdpoint.desk.app:app", host=host, port=port, log_level="warning")


@app.command()
def schemas(out: str = typer.Option("schemas")):
    """Export JSON Schemas for every shared model."""
    from .models import ALL_SCHEMA_MODELS

    Path(out).mkdir(exist_ok=True)
    for name, model in ALL_SCHEMA_MODELS.items():
        (Path(out) / f"{name}.schema.json").write_text(json.dumps(model.model_json_schema(), indent=1))
    typer.echo(f"wrote {len(ALL_SCHEMA_MODELS)} schemas to {out}/")


if __name__ == "__main__":
    app()

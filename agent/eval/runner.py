"""Eval suite runner.

Loads every case from `eval/cases/*.yaml`, runs each case against the agent
(in-process — no HTTP needed), grades the result, and writes the report.

Usage:

    PYTHONPATH=. .venv/bin/python -m eval.runner

Optional flags:
    --case <id>           Run only the case with this id
    --output-dir <path>   Where to write results (default eval/results/)
    --no-flush            Skip Langfuse flush between cases (faster, may drop traces)

Each case fires a real Anthropic call and real OpenEMR FHIR calls. Cost is
bounded by case count × ~$0.01 per turn. With 10 cases, expect ~$0.10.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from app.agent import tracing
from app.agent.graph import run_agent
from app.config import get_settings
from eval.graders import GraderResult, grade

CASES_DIR = Path(__file__).parent / "cases"
RESULTS_DIR = Path(__file__).parent / "results"


def _load_cases(only_case: str | None = None) -> list[dict[str, Any]]:
    if not CASES_DIR.exists():
        return []
    cases = []
    for p in sorted(CASES_DIR.glob("*.yaml")):
        with open(p) as f:
            doc = yaml.safe_load(f)
        if not isinstance(doc, dict) or not doc.get("id"):
            print(f"  [skip] {p.name}: missing 'id' field")
            continue
        if only_case and doc["id"] != only_case:
            continue
        doc["_path"] = str(p)
        cases.append(doc)
    return cases


async def _run_case(case: dict[str, Any]) -> dict[str, Any]:
    """Run one case and return a record dict."""
    started = time.monotonic()
    try:
        agent_result = await run_agent(
            message=case["message"],
            session_id=f"eval-{case['id']}",
            patient_pid=case.get("patient_pid") or None,
            eval_case_id=case["id"],
        )
    except Exception as exc:  # noqa: BLE001
        return {
            "id": case["id"],
            "name": case.get("name"),
            "passed": False,
            "error": f"{type(exc).__name__}: {exc}",
            "findings": [],
            "reply": None,
            "tool_calls": [],
            "verification": None,
            "trace_url": None,
            "duration_ms": int((time.monotonic() - started) * 1000),
        }

    duration_ms = int((time.monotonic() - started) * 1000)
    response_for_grading = {
        "reply": agent_result.reply,
        "tool_calls": [
            {
                "name": t.name,
                "ok": t.ok,
                "error": t.error,
                "duration_ms": t.duration_ms,
            }
            for t in agent_result.tool_calls
        ],
        "verification": agent_result.verification.to_dict() if agent_result.verification else {},
        "_observed_total_ms": duration_ms,
    }

    grader = grade(case.get("expectations") or {}, response_for_grading)

    return {
        "id": case["id"],
        "name": case.get("name"),
        "references": case.get("references", []),
        "patient_pid": case.get("patient_pid"),
        "message": case["message"],
        "passed": grader.passed,
        "findings": [f.to_dict() for f in grader.findings],
        "reply": agent_result.reply,
        "tool_calls": response_for_grading["tool_calls"],
        "verification": response_for_grading["verification"],
        "trace_url": agent_result.trace_url,
        "duration_ms": duration_ms,
    }


def _summarize(records: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(records)
    passed = sum(1 for r in records if r.get("passed"))
    failed = total - passed
    pass_rate = (passed / total) if total else 0.0
    durations = [r.get("duration_ms") for r in records if r.get("duration_ms")]
    avg_ms = int(sum(durations) / len(durations)) if durations else 0
    return {
        "total": total,
        "passed": passed,
        "failed": failed,
        "pass_rate": pass_rate,
        "avg_duration_ms": avg_ms,
    }


def _write_report(records: list[dict[str, Any]], output_dir: Path) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    json_path = output_dir / f"eval-{ts}.json"
    md_path = output_dir / f"eval-{ts}.md"

    summary = _summarize(records)
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "summary": summary,
        "records": records,
    }
    json_path.write_text(json.dumps(payload, indent=2))

    md = _render_markdown(records, summary)
    md_path.write_text(md)
    return json_path, md_path


def _render_markdown(records: list[dict[str, Any]], summary: dict[str, Any]) -> str:
    lines = []
    lines.append("# Clinical Co-Pilot Eval Report")
    lines.append("")
    lines.append(f"_Generated {datetime.now(timezone.utc).isoformat(timespec='seconds')}_")
    lines.append("")
    lines.append("## Summary")
    lines.append("")
    lines.append(f"- **Total cases:** {summary['total']}")
    lines.append(f"- **Passed:** {summary['passed']}")
    lines.append(f"- **Failed:** {summary['failed']}")
    lines.append(f"- **Pass rate:** {summary['pass_rate'] * 100:.0f}%")
    lines.append(f"- **Average turn duration:** {summary['avg_duration_ms']} ms")
    lines.append("")

    lines.append("## Cases")
    lines.append("")
    lines.append("| ID | Name | Passed | Tools | Latency | Trace |")
    lines.append("|---|---|---|---|---|---|")
    for r in records:
        tools = ", ".join(t.get("name") or "?" for t in (r.get("tool_calls") or []))
        passed_marker = "✅" if r.get("passed") else "❌"
        trace = f"[link]({r['trace_url']})" if r.get("trace_url") else "-"
        lines.append(
            f"| `{r.get('id')}` | {r.get('name', '')} | {passed_marker} | {tools or '-'} | {r.get('duration_ms', 0)} ms | {trace} |"
        )
    lines.append("")

    failed = [r for r in records if not r.get("passed")]
    if failed:
        lines.append("## Failures")
        lines.append("")
        for r in failed:
            lines.append(f"### `{r['id']}` — {r.get('name', '')}")
            lines.append("")
            lines.append(f"**Query:** {r.get('message')}")
            lines.append("")
            if r.get("error"):
                lines.append(f"**Exception:** `{r['error']}`")
                lines.append("")
                continue
            lines.append("**Findings:**")
            for f in r.get("findings", []):
                lines.append(f"- **{f['severity']}** `{f['code']}` — {f['message']}")
            lines.append("")
            if r.get("reply"):
                lines.append("**Reply:**")
                lines.append("")
                lines.append("> " + (r["reply"] or "").replace("\n", "\n> "))
                lines.append("")

    return "\n".join(lines) + "\n"


async def main_async(args: argparse.Namespace) -> int:
    settings = get_settings()
    if not settings.anthropic_enabled:
        print("ERROR: ANTHROPIC_API_KEY is not set. Aborting.")
        return 2
    if not settings.openemr_enabled:
        print("WARNING: OpenEMR is not configured. Cases that require live FHIR will fail.")

    cases = _load_cases(only_case=args.case)
    if not cases:
        print(f"No cases found under {CASES_DIR}.")
        return 3

    print(f"Loaded {len(cases)} case(s) from {CASES_DIR}")
    print()

    records: list[dict[str, Any]] = []
    for idx, case in enumerate(cases, 1):
        print(f"[{idx}/{len(cases)}] {case['id']}: {case.get('name', '')}")
        record = await _run_case(case)
        records.append(record)
        marker = "PASS" if record.get("passed") else "FAIL"
        print(f"          {marker}  ({record.get('duration_ms', 0)} ms, tools={[t['name'] for t in record.get('tool_calls') or []]})")
        for f in record.get("findings") or []:
            print(f"          - {f['severity']} {f['code']}: {f['message'][:140]}")
        if not args.no_flush:
            tracing.flush()

    print()
    summary = _summarize(records)
    print(f"Summary: {summary['passed']}/{summary['total']} passed ({summary['pass_rate']*100:.0f}%) "
          f"avg {summary['avg_duration_ms']} ms")

    json_path, md_path = _write_report(records, Path(args.output_dir))
    print(f"Wrote {json_path}")
    print(f"Wrote {md_path}")

    return 0 if summary["failed"] == 0 else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Clinical Co-Pilot eval runner")
    parser.add_argument("--case", default=None, help="Run only the case with this id")
    parser.add_argument(
        "--output-dir",
        default=str(RESULTS_DIR),
        help="Where to write results (default eval/results/)",
    )
    parser.add_argument(
        "--no-flush",
        action="store_true",
        help="Skip Langfuse flush between cases",
    )
    args = parser.parse_args()
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    sys.exit(main())

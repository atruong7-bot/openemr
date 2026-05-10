"""Eval suite runner.

Loads every case from `eval/cases/*.yaml`, runs each case against the agent
(either in-process or via HTTP against a deployed instance), grades the
result, and writes the report.

Usage:

    # In-process (default; uses the local Python agent against live OpenEMR)
    PYTHONPATH=. .venv/bin/python -m eval.runner

    # Against a deployed agent URL
    PYTHONPATH=. .venv/bin/python -m eval.runner \\
        --remote https://agent-production-d866.up.railway.app

Optional flags:
    --case <id>           Run only the case with this id
    --remote <url>        Hit the agent's /chat endpoint at <url> instead of
                          calling run_agent in-process. Use this to validate
                          the deployed Railway service.
    --output-dir <path>   Where to write results (default eval/results/)
    --no-flush            Skip Langfuse flush between cases (in-process only)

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

import httpx
import yaml

from app.agent import tracing
from app.agent.graph import run_agent
from app.config import get_settings
from eval.graders import GraderResult, grade

REMOTE_TIMEOUT_SECONDS = 60.0

CASES_DIR = Path(__file__).parent / "cases"
W2_CASES_DIR = Path(__file__).parent / "w2_cases"
RESULTS_DIR = Path(__file__).parent / "results"


def _load_cases(only_case: str | None = None, *, dirs: list[Path] | None = None) -> list[dict[str, Any]]:
    """Load cases from one or more directories. Default: W1 cases dir only,
    matching W1 behavior. Pass `dirs=[W2_CASES_DIR]` to run only W2, or both
    to run everything.
    """
    search_dirs = dirs if dirs is not None else [CASES_DIR]
    cases: list[dict[str, Any]] = []
    for d in search_dirs:
        if not d.exists():
            continue
        for p in sorted(d.glob("*.yaml")):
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


async def _run_case_inprocess(case: dict[str, Any]) -> dict[str, Any]:
    """Run one case via run_agent() (W1) or the W2 graph in-process."""
    started = time.monotonic()
    flow = case.get("flow") or "chat"
    if flow == "answer":
        return await _run_w2_case_inprocess(case, started)

    try:
        agent_result = await run_agent(
            message=case["message"],
            session_id=f"eval-{case['id']}",
            patient_pid=case.get("patient_pid") or None,
            eval_case_id=case["id"],
        )
    except Exception as exc:  # noqa: BLE001
        return _error_record(case, exc, started)

    duration_ms = int((time.monotonic() - started) * 1000)
    response_for_grading = {
        "reply": agent_result.reply,
        "tool_calls": [
            {"name": t.name, "ok": t.ok, "error": t.error, "duration_ms": t.duration_ms}
            for t in agent_result.tool_calls
        ],
        "verification": agent_result.verification.to_dict() if agent_result.verification else {},
        "_observed_total_ms": duration_ms,
    }
    grader = grade(case.get("expectations") or {}, response_for_grading)
    return _success_record(case, grader, response_for_grading, agent_result.reply, agent_result.trace_url, duration_ms)


async def _run_w2_case_inprocess(case: dict[str, Any], started: float) -> dict[str, Any]:
    """Run a W2 case via the in-process LangGraph state machine.

    Cases can declare `attachments: [{fhir_uuid, doc_type, document_id?}]`
    to seed pending_documents on initial state. For local/no-Anthropic
    runs, cases can pre-load `seed_extracted_facts` / `seed_evidence`
    instead — the supervisor sees them already on state and routes to
    `final` directly, exercising the citation contract without an
    Anthropic call.
    """
    from app.agent.w2_graph import get_w2_graph
    from app.extraction.schemas import ExtractedDocument, GuidelineEvidence

    seed_facts: list[ExtractedDocument] = []
    for raw in case.get("seed_extracted_facts") or []:
        seed_facts.append(ExtractedDocument.model_validate(raw))

    seed_evidence: list[GuidelineEvidence] = []
    for raw in case.get("seed_evidence") or []:
        seed_evidence.append(GuidelineEvidence.model_validate(raw))

    initial_state: dict[str, Any] = {
        "messages": [{"role": "user", "content": case["message"]}],
        "patient_pid": case.get("patient_pid"),
        "pending_documents": case.get("attachments") or [],
        "extracted_facts": seed_facts,
        "evidence": seed_evidence,
        "routing_history": [],
        "session_id": f"eval-{case['id']}",
        "eval_case_id": case["id"],
        "embed_token": case.get("embed_token"),  # usually None — skips persistence
        "reply": None,
        "revised_reply": None,
    }
    try:
        graph = get_w2_graph()
        final_state = await graph.ainvoke(initial_state, config={"recursion_limit": 16})
    except Exception as exc:  # noqa: BLE001
        return _error_record(case, exc, started)

    duration_ms = int((time.monotonic() - started) * 1000)

    def _maybe_dump(obj: Any) -> dict[str, Any]:
        if hasattr(obj, "model_dump"):
            return obj.model_dump(mode="json")
        return obj

    extracted_facts = [_maybe_dump(e) for e in (final_state.get("extracted_facts") or [])]
    evidence = [_maybe_dump(e) for e in (final_state.get("evidence") or [])]
    routing_history = final_state.get("routing_history") or []

    response_for_grading = {
        "reply": final_state.get("reply"),
        "tool_calls": [],
        "verification": {},
        "extracted_facts": extracted_facts,
        "evidence": evidence,
        "routing_history": routing_history,
        "_observed_total_ms": duration_ms,
    }
    grader = grade(case.get("expectations") or {}, response_for_grading)
    return _success_record(
        case, grader, response_for_grading, final_state.get("reply"), None, duration_ms
    )


async def _run_case_remote(
    case: dict[str, Any],
    base_url: str,
    http: httpx.AsyncClient,
) -> dict[str, Any]:
    """Run one case via HTTP POST to a deployed /chat or /answer endpoint."""
    started = time.monotonic()
    flow = case.get("flow") or "chat"
    body: dict[str, Any] = {
        "message": case["message"],
        "session_id": f"eval-{case['id']}",
    }
    if case.get("patient_pid"):
        body["patient_pid"] = case["patient_pid"]
    if flow == "answer":
        body["attachments"] = case.get("attachments") or []
        endpoint = "/answer"
    else:
        endpoint = "/chat"

    try:
        resp = await http.post(f"{base_url.rstrip('/')}{endpoint}", json=body)
    except httpx.HTTPError as exc:
        return _error_record(case, exc, started)

    duration_ms = int((time.monotonic() - started) * 1000)

    if resp.status_code != 200:
        return _error_record(
            case,
            RuntimeError(f"HTTP {resp.status_code}: {resp.text[:200]}"),
            started,
        )

    payload = resp.json()
    response_for_grading = {
        "reply": payload.get("reply"),
        "tool_calls": payload.get("tool_calls") or [],
        "verification": payload.get("verification") or {},
        "extracted_facts": payload.get("extracted_facts") or [],
        "evidence": payload.get("evidence") or [],
        "routing_history": payload.get("routing_history") or [],
        "_observed_total_ms": duration_ms,
    }
    grader = grade(case.get("expectations") or {}, response_for_grading)
    return _success_record(
        case,
        grader,
        response_for_grading,
        payload.get("reply"),
        payload.get("trace_url"),
        duration_ms,
    )


def _error_record(case: dict[str, Any], exc: Exception, started: float) -> dict[str, Any]:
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


def _success_record(
    case: dict[str, Any],
    grader: GraderResult,
    response_for_grading: dict[str, Any],
    reply: str | None,
    trace_url: str | None,
    duration_ms: int,
) -> dict[str, Any]:
    return {
        "id": case["id"],
        "name": case.get("name"),
        "references": case.get("references", []),
        "patient_pid": case.get("patient_pid"),
        "message": case["message"],
        "passed": grader.passed,
        "findings": [f.to_dict() for f in grader.findings],
        "reply": reply,
        "tool_calls": response_for_grading["tool_calls"],
        "verification": response_for_grading["verification"],
        "trace_url": trace_url,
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


def _write_report(
    records: list[dict[str, Any]],
    output_dir: Path,
    *,
    summary: dict[str, Any] | None = None,
) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    json_path = output_dir / f"eval-{ts}.json"
    md_path = output_dir / f"eval-{ts}.md"

    summary_dict = summary or _summarize(records)
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "summary": summary_dict,
        "records": records,
    }
    json_path.write_text(json.dumps(payload, indent=2))

    md = _render_markdown(records, summary_dict)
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
    remote = args.remote
    mode = "remote" if remote else "in-process"

    if not remote:
        # In-process needs full settings; remote only needs the URL.
        if not settings.anthropic_enabled:
            print("ERROR: ANTHROPIC_API_KEY is not set. Aborting.")
            return 2
        if not settings.openemr_enabled:
            print("WARNING: OpenEMR is not configured. Cases that require live FHIR will fail.")

    if getattr(args, "all", False):
        case_dirs = [CASES_DIR, W2_CASES_DIR]
    elif getattr(args, "w2", False):
        case_dirs = [W2_CASES_DIR]
    else:
        case_dirs = [CASES_DIR]
    cases = _load_cases(only_case=args.case, dirs=case_dirs)
    if not cases:
        names = ", ".join(str(d) for d in case_dirs)
        print(f"No cases found under {names}.")
        return 3

    print(f"Loaded {len(cases)} case(s) from {', '.join(str(d) for d in case_dirs)}")
    print(f"Mode: {mode}{(' -> ' + remote) if remote else ''}")
    print()

    records: list[dict[str, Any]] = []
    http_client: httpx.AsyncClient | None = None
    if remote:
        http_client = httpx.AsyncClient(timeout=REMOTE_TIMEOUT_SECONDS)

    # Cohere trial keys are capped at 10 calls/min. The eval suite has
    # 11 retrieval cases plus the 3 routing cases that also fire the
    # retriever — running them back-to-back trips a 429 around case 11
    # and cascades into a factually_consistent failure. Throttle to one
    # rerank-firing case per ~7s so we stay under the limit deterministically.
    # Non-retrieval cases run with no delay.
    THROTTLE_SECONDS = 7.0
    rerank_case_prefixes = ("w2-retrieval-", "w2-routing-")

    try:
        last_rerank_at: float | None = None
        for idx, case in enumerate(cases, 1):
            print(f"[{idx}/{len(cases)}] {case['id']}: {case.get('name', '')}")
            fires_rerank = any(case["id"].startswith(p) for p in rerank_case_prefixes)
            if fires_rerank and last_rerank_at is not None:
                elapsed = time.monotonic() - last_rerank_at
                if elapsed < THROTTLE_SECONDS:
                    await asyncio.sleep(THROTTLE_SECONDS - elapsed)
            if remote:
                record = await _run_case_remote(case, remote, http_client)
            else:
                record = await _run_case_inprocess(case)
            if fires_rerank:
                last_rerank_at = time.monotonic()
            records.append(record)
            marker = "PASS" if record.get("passed") else "FAIL"
            print(f"          {marker}  ({record.get('duration_ms', 0)} ms, tools={[t['name'] for t in record.get('tool_calls') or []]})")
            for f in record.get("findings") or []:
                print(f"          - {f['severity']} {f['code']}: {f['message'][:140]}")
            if not args.no_flush and not remote:
                tracing.flush()
    finally:
        if http_client is not None:
            await http_client.aclose()

    print()
    summary = _summarize(records)
    summary["mode"] = mode
    if remote:
        summary["remote"] = remote
    print(f"Summary: {summary['passed']}/{summary['total']} passed ({summary['pass_rate']*100:.0f}%) "
          f"avg {summary['avg_duration_ms']} ms ({mode})")

    json_path, md_path = _write_report(records, Path(args.output_dir), summary=summary)
    print(f"Wrote {json_path}")
    print(f"Wrote {md_path}")

    return 0 if summary["failed"] == 0 else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Clinical Co-Pilot eval runner")
    parser.add_argument("--case", default=None, help="Run only the case with this id")
    parser.add_argument(
        "--remote",
        default=None,
        help="Hit the deployed agent's /chat at this URL instead of running in-process.",
    )
    parser.add_argument(
        "--output-dir",
        default=str(RESULTS_DIR),
        help="Where to write results (default eval/results/)",
    )
    parser.add_argument(
        "--no-flush",
        action="store_true",
        help="Skip Langfuse flush between cases (in-process only)",
    )
    parser.add_argument(
        "--w2",
        action="store_true",
        help="Run only the Week 2 case set (eval/w2_cases/) instead of W1.",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Run W1 + W2 cases together.",
    )
    args = parser.parse_args()
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    sys.exit(main())

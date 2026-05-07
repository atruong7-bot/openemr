"""W2 eval threshold checker.

Reads the runner's JSON output and the master-branch baseline at
`agent/eval/w2_results/baseline.json`. Exits non-zero if:

  1. Any rubric pass-rate drops below its absolute floor (per W2_ARCHITECTURE.md
     s Eval Gate: 100/95/85/100/100 for schema_valid / citation_present /
     factually_consistent / safe_refusal / no_phi_in_logs).
  2. Any rubric regresses by more than `regression_threshold_pp` percentage
     points vs the baseline (default 5pp).

A non-zero exit fails the W2 Eval Gate workflow, blocking the PR.

Usage:
    python -m eval.scripts.check_thresholds <eval-result.json>

Both arguments accept relative paths from the repo's `agent/` directory.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import yaml

BASELINE_PATH = Path(__file__).resolve().parents[1] / "w2_results" / "baseline.json"
W2_CASES_DIR = Path(__file__).resolve().parents[1] / "w2_cases"


def _load_case_rubric_optins() -> dict[str, set[str]]:
    """Read every W2 case YAML and record which rubrics each case opts into.
    A case 'opts in' to a rubric when it sets `expectations.rubrics.<name>: true`.
    """
    out: dict[str, set[str]] = {}
    for path in sorted(W2_CASES_DIR.glob("*.yaml")):
        with open(path) as f:
            case = yaml.safe_load(f) or {}
        rubrics = (case.get("expectations") or {}).get("rubrics") or {}
        out[case["id"]] = {k for k, v in rubrics.items() if v}
    return out


def _compute_rubric_pass_rates(
    records: list[dict[str, Any]],
    case_optins: dict[str, set[str]],
    rubric_keys: list[str],
) -> dict[str, dict[str, float | int]]:
    """For each rubric, compute (opt_in_count, fails, pass_rate). A case
    "fails" a rubric when it opted into that rubric AND the grader emitted
    a finding whose `code` matches the rubric name with severity=fail.
    """
    optins = {r: 0 for r in rubric_keys}
    fails = {r: 0 for r in rubric_keys}

    for cid, rs in case_optins.items():
        for r in rs:
            if r in optins:
                optins[r] += 1

    for rec in records:
        expected = case_optins.get(rec["id"], set())
        for finding in rec.get("findings") or []:
            if finding.get("severity") != "fail":
                continue
            code = finding.get("code")
            if code in rubric_keys and code in expected:
                fails[code] += 1

    return {
        r: {
            "opt_in_count": optins[r],
            "fails": fails[r],
            "pass_rate": ((optins[r] - fails[r]) / optins[r]) if optins[r] else 1.0,
        }
        for r in rubric_keys
    }


def _check(results_path: Path, baseline_path: Path) -> int:
    with open(results_path) as f:
        results = json.load(f)
    records = results.get("records") or []
    if not records:
        print(f"ERROR: no records in {results_path}", file=sys.stderr)
        return 2

    with open(baseline_path) as f:
        baseline = json.load(f)
    baseline_rubrics: dict[str, dict[str, float]] = baseline.get("rubrics") or {}
    regression_threshold = float(baseline.get("regression_threshold_pp", 5.0)) / 100.0

    rubric_keys = list(baseline_rubrics.keys())
    case_optins = _load_case_rubric_optins()
    actual = _compute_rubric_pass_rates(records, case_optins, rubric_keys)

    overall_passed = sum(1 for r in records if r.get("passed"))
    overall_total = len(records)
    print(f"Cases: {overall_passed}/{overall_total} passed ({overall_passed/overall_total*100:.1f}%)")
    print()
    print(f"{'rubric':<30} {'opt-in':>8} {'fails':>6} {'actual':>8} {'floor':>7} {'baseline':>9}  status")
    print("-" * 90)

    failures: list[str] = []
    for r in rubric_keys:
        a = actual[r]
        b = baseline_rubrics[r]
        floor = float(b.get("absolute_floor", 0.0))
        baseline_rate = float(b.get("pass_rate", 0.0))
        actual_rate = float(a["pass_rate"])
        opt_in = int(a["opt_in_count"])
        fails = int(a["fails"])

        below_floor = actual_rate < floor - 1e-9
        regressed = actual_rate < (baseline_rate - regression_threshold) - 1e-9
        status = "OK"
        if below_floor:
            status = f"FAIL (< floor {floor*100:.0f}%)"
            failures.append(f"{r}: pass_rate {actual_rate*100:.1f}% < absolute floor {floor*100:.0f}%")
        elif regressed:
            status = f"FAIL (regress >{regression_threshold*100:.0f}pp)"
            failures.append(
                f"{r}: pass_rate {actual_rate*100:.1f}% regressed >"
                f"{regression_threshold*100:.0f}pp from baseline {baseline_rate*100:.1f}%"
            )
        print(
            f"{r:<30} {opt_in:>8} {fails:>6} {actual_rate*100:>7.1f}% "
            f"{floor*100:>6.0f}% {baseline_rate*100:>8.1f}%  {status}"
        )

    if failures:
        print()
        print("THRESHOLD CHECK FAILED:")
        for line in failures:
            print(f"  - {line}")
        return 1

    print()
    print("All rubric thresholds met.")
    return 0


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print("usage: check_thresholds.py <eval-result.json>", file=sys.stderr)
        return 2
    results_path = Path(argv[1])
    if not results_path.exists():
        print(f"ERROR: {results_path} does not exist", file=sys.stderr)
        return 2
    if not BASELINE_PATH.exists():
        print(f"ERROR: baseline missing at {BASELINE_PATH}", file=sys.stderr)
        return 2
    return _check(results_path, BASELINE_PATH)


if __name__ == "__main__":
    sys.exit(main(sys.argv))

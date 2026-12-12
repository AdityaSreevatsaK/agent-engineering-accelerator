"""Synthetic extraction contracts and a real strict baseline regression gate."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from agent_accelerator.compare import load_results
from agent_accelerator.dataset import load_dataset
from agent_accelerator.scorers import run_checks

ROOT = Path(__file__).resolve().parents[2]
DATASET = ROOT / "examples" / "document_extraction" / "dataset.jsonl"
CONFIG = DATASET.with_name("aea.toml")
FAILURES = {"leading_zero", "missing_supplier", "inconsistent_total", "two_lines"}


def test_reference_extractor_meets_all_independent_contracts(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    from examples.document_extraction.agent import extract

    cases = load_dataset(DATASET)
    assert len(cases) == 20
    assert len({case.metadata["category"] for case in cases}) >= 6
    for case in cases:
        checks = run_checks(case, json.dumps(extract(case.input)), {"tool_calls": []}, False)
        assert checks and all(result is None for result in checks.values()), case.id


@pytest.mark.slow
def test_strict_cli_detects_four_defects_without_mutating_baseline(tmp_path):
    baseline = tmp_path / "baseline"
    base = [
        sys.executable, "-m", "agent_accelerator.cli", "check", str(DATASET),
        "--config", str(CONFIG), "--baseline", str(baseline),
        "--runs-dir", str(tmp_path / "runs"),
    ]
    env = {**os.environ, "PYTHONUTF8": "1", "AWS_EC2_METADATA_DISABLED": "true"}

    def invoke(*flags):
        return subprocess.run(
            [*base, *flags], cwd=ROOT, env=env, capture_output=True,
            text=True, encoding="utf-8", timeout=240, check=False,
        )

    frozen = invoke("--update-baseline")
    assert frozen.returncode == 0, frozen.stderr
    assert "passed=20/20" in frozen.stdout
    before = {p.relative_to(baseline): p.read_bytes() for p in baseline.rglob("*") if p.is_file()}
    assert before
    unchanged = invoke()
    assert unchanged.returncode == 0, unchanged.stderr
    defective = invoke("--agent", "examples.document_extraction.agent:build_defective_agent")
    assert defective.returncode == 1, defective.stderr
    assert "passed=16/20" in defective.stdout
    latest = max((tmp_path / "runs").iterdir(), key=lambda p: p.name)
    result = load_results(latest)
    assert {case_id for case_id, case in result.cases.items() if not case.passed} == FAILURES
    assert {p.relative_to(baseline): p.read_bytes() for p in baseline.rglob("*") if p.is_file()} == before

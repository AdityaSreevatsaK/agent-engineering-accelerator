"""Supervised execution contracts: offline, no providers or credentials."""

import argparse
import json
import subprocess
import sys

import pytest

from agent_accelerator import cli
from agent_accelerator.worker import run_worker, supervise, worker_payload


def test_worker_payload_excludes_baseline_mutation_settings(tmp_path):
    args = argparse.Namespace(
        dataset=tmp_path / "dataset.jsonl", strict=True, run_timeout=5,
        baseline=tmp_path / "approved", update_baseline=True, func=lambda: None,
    )
    payload = json.loads(worker_payload(args, tmp_path / "run"))
    assert payload["args"]["dataset"] == str(args.dataset)
    assert payload["args"]["strict"] is True
    assert payload["args"]["run_timeout"] == 5
    assert "baseline" not in payload["args"]
    assert "update_baseline" not in payload["args"]
    assert "func" not in payload["args"]


def test_worker_rejects_nonpositive_timeout():
    with pytest.raises(ValueError, match="at least 1"):
        run_worker([sys.executable, "-c", "pass"], "", 0)


def test_worker_exit_code_is_preserved():
    assert run_worker([sys.executable, "-c", "raise SystemExit(7)"], "", 10) == 7


def test_worker_zero_exit_without_report_is_an_error(monkeypatch, tmp_path):
    monkeypatch.setattr("agent_accelerator.worker.run_worker", lambda *a: 0)
    assert supervise(argparse.Namespace(), tmp_path, 5) == cli.EXIT_ERROR


def test_supervisor_timeout_prevents_baseline_update(monkeypatch, tmp_path):
    baseline = tmp_path / "baseline"
    args = argparse.Namespace(baseline=baseline, update_baseline=True)
    def timed_out(*args):
        raise subprocess.TimeoutExpired("worker", 1)
    monkeypatch.setattr("agent_accelerator.worker.run_worker", timed_out)
    assert supervise(args, tmp_path, 1) == cli.EXIT_ERROR
    assert not baseline.exists()


@pytest.mark.slow
def test_blocking_subprocess_is_terminated(tmp_path):
    sentinel = tmp_path / "should-not-exist"
    program = "import time, pathlib, sys; time.sleep(20); pathlib.Path(sys.argv[1]).touch()"
    with pytest.raises(subprocess.TimeoutExpired):
        run_worker([sys.executable, "-c", program, str(sentinel)], "", 1)
    assert not sentinel.exists()


@pytest.mark.slow
def test_cli_supervised_success_and_blocking_baseline_update(tmp_path, monkeypatch):
    from pathlib import Path

    repo = Path(__file__).resolve().parents[2]
    monkeypatch.chdir(repo)
    dataset = repo / "examples" / "calculator" / "dataset.jsonl"
    baseline = tmp_path / "baseline"
    code = cli.main([
        "check", str(dataset), "--agent", "examples.calculator.agent:build_agent",
        "--adapter", "strands", "--strict", "--baseline", str(baseline),
        "--update-baseline", "--runs-dir", str(tmp_path / "runs"), "--run-timeout", "120",
    ])
    assert code == cli.EXIT_OK
    before = {p.name: p.read_bytes() for p in baseline.iterdir() if p.is_file()}
    assert before
    monkeypatch.chdir(tmp_path)
    (tmp_path / "blocking_agent.py").write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
    code = cli.main([
        "check", str(dataset), "--agent", "blocking_agent:factory",
        "--strict", "--baseline", str(baseline), "--update-baseline",
        "--runs-dir", str(tmp_path / "timeout-runs"), "--run-timeout", "1",
    ])
    assert code == cli.EXIT_ERROR
    assert {p.name: p.read_bytes() for p in baseline.iterdir() if p.is_file()} == before

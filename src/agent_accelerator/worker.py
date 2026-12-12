"""Opt-in supervised local evaluation worker; not a sandbox or an access-control boundary."""

import argparse
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

# Only evaluation settings cross the worker boundary. Baseline mutation and
# comparison always remain in the parent process.
_PATH_KEYS = ("dataset", "config", "runs_dir", "golden", "judge_rubric", "judge_baseline")
_VALUE_KEYS = (
    "agent", "adapter", "input_map", "output_map", "capture_content", "epochs",
    "max_samples", "scorer", "judge", "input_price", "output_price", "strict",
    "case_timeout", "run_timeout",
)


def worker_payload(args: argparse.Namespace, run_dir: Path) -> str:
    values = {name: getattr(args, name, None) for name in _VALUE_KEYS}
    values["strict"] = bool(values["strict"])
    values.update({
        name: str(value) if (value := getattr(args, name, None)) is not None else None
        for name in _PATH_KEYS
    })
    return json.dumps({"args": values, "run_dir": str(run_dir.resolve())})


def _stop_worker(process: subprocess.Popen[str]) -> None:
    """Best effort process-tree termination; never wait indefinitely on cleanup."""
    if os.name == "nt":
        if process.poll() is None:
            try:
                subprocess.run(
                    ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, check=False,
                )
            except (OSError, subprocess.TimeoutExpired):
                pass
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if process.poll() is None:
        process.kill()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        raise RuntimeError("evaluation worker could not be terminated; inspect local processes") from None


def run_worker(command: list[str], payload: str, timeout: int) -> int:
    """Run a command with a deadline, keeping normal output on the parent's console."""
    if timeout < 1:
        raise ValueError("worker timeout must be at least 1 second")
    process = subprocess.Popen(
        command, stdin=subprocess.PIPE, text=True, encoding="utf-8",
        start_new_session=os.name != "nt",
    )
    try:
        process.communicate(payload, timeout=timeout)
    except (subprocess.TimeoutExpired, KeyboardInterrupt):
        _stop_worker(process)
        raise
    except BaseException:
        _stop_worker(process)
        raise
    return process.returncode


def supervise(args: argparse.Namespace, run_dir: Path, timeout: int) -> int:
    from agent_accelerator.cli import EXIT_ERROR, EXIT_OK
    from agent_accelerator.compare import load_results

    try:
        code = run_worker(
            [sys.executable, "-m", "agent_accelerator.worker"], worker_payload(args, run_dir), timeout,
        )
    except subprocess.TimeoutExpired:
        print("ERROR whole-run deadline reached; baseline not updated", file=sys.stderr)
        return EXIT_ERROR
    if code != EXIT_OK:
        print("ERROR evaluation worker failed; baseline not updated", file=sys.stderr)
        return EXIT_ERROR
    if not (run_dir / "report.md").is_file():
        print("ERROR evaluation worker returned without a complete report", file=sys.stderr)
        return EXIT_ERROR
    # A zero process exit is not sufficient evidence that evaluation finished.
    results = load_results(run_dir)
    if results.status != "success" or not results.cases:
        print("ERROR evaluation worker returned an incomplete run", file=sys.stderr)
        return EXIT_ERROR
    if getattr(args, "strict", False) and (results.integrity_errors or results.strict_manifest is None):
        print("ERROR evaluation worker returned an invalid strict run", file=sys.stderr)
        return EXIT_ERROR
    return EXIT_OK


def main() -> int:
    from agent_accelerator.cli import EXIT_ERROR, _execute_local_run

    try:
        payload = json.load(sys.stdin)
        values = payload["args"]
        if set(values) != set(_PATH_KEYS) | set(_VALUE_KEYS) or values["capture_content"]:
            raise ValueError("invalid worker settings")
        for key in _PATH_KEYS:
            if values[key] is not None:
                values[key] = Path(values[key])
        sys.path.insert(0, str(Path.cwd()))
        code, _ = _execute_local_run(argparse.Namespace(**values), Path(payload["run_dir"]))
        return code
    except Exception as exc:
        # Do not echo a traceback from imported application code.
        print(f"ERROR evaluation worker ({type(exc).__name__})", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())

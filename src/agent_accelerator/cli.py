"""Command line: aea init | run | compare | report | check | export.

Exit codes: 0 success, 1 regression detected, 2 usage or run error.
"""

import argparse
import keyword
import shutil
import sys
from importlib.resources import files
from math import isfinite
from pathlib import Path
from typing import TYPE_CHECKING

from agent_accelerator.config import ADAPTERS, EVALUATION_KEYS, GATE_KEYS, ConfigError, load_config

if TYPE_CHECKING:
    from agent_accelerator.judge import JudgeConfig
    from agent_accelerator.trace_summary import TraceSummary

EXIT_OK, EXIT_REGRESSION, EXIT_ERROR = 0, 1, 2
TEMPLATE_FILES = ("agent.py", "dataset.jsonl")


def _init(args: argparse.Namespace) -> int:
    target: Path = args.dir
    # Do not write through linked directories or templates. In particular,
    # --force must never truncate files outside the requested target directory.
    # Preflight *both* template names before writing either, to avoid partial edits.
    if any(path.is_symlink() for path in (target, *target.parents)):
        raise ValueError(f"{target.as_posix()} traverses a symlink; refusing to initialise")
    if target.is_dir():
        linked = [name for name in TEMPLATE_FILES if (target / name).is_symlink()]
        if linked:
            raise ValueError(
                f"{target.as_posix()} contains linked template file(s): "
                f"{', '.join(linked)}; refusing to overwrite"
            )
    if target.exists() and not target.is_dir():
        raise ValueError(f"{target.as_posix()} exists and is not a directory")
    if target.is_dir() and any(target.iterdir()) and not args.force:
        raise ValueError(f"{target.as_posix()} is not empty; use --force to overwrite agent.py and dataset.jsonl in it")
    template = files("agent_accelerator").joinpath("template")
    contents = {name: template.joinpath(name).read_text(encoding="utf-8") for name in TEMPLATE_FILES}
    target.mkdir(parents=True, exist_ok=True)
    for name, text in contents.items():
        (target / name).write_text(text, encoding="utf-8", newline="\n")

    module = _module_path(target)
    shown = target.as_posix()
    print(f"Created {shown}/agent.py and {shown}/dataset.jsonl. Offline first, no credentials needed:")
    offline = f"{module}:build_offline_agent" if module else "<module>.agent:build_offline_agent"
    print(f"  1. uv run --locked aea doctor {shown}/dataset.jsonl --adapter strands --agent {offline}")
    print(
        f"  2. uv run --locked aea run {shown}/dataset.jsonl "
        f"--adapter strands --agent {offline} --epochs 1 --max-samples 1"
    )
    print(f"  3. Later customise {shown}/agent.py and dataset.jsonl for your own cases.")
    print("     The build_agent factory uses AWS Bedrock and requires separately approved AWS access.")
    if module is None:
        print(
            f"note: {shown} is outside the current directory or not a valid Python module path; "
            "it must be importable from the directory you run aea in"
        )
    return EXIT_OK


def _module_path(target: Path) -> str | None:
    """Dotted import path of target/agent.py relative to the working directory, or None if not importable."""
    try:
        parts = target.resolve().relative_to(Path.cwd().resolve()).parts
    except ValueError:
        return None
    if not all(part.isidentifier() and not keyword.iskeyword(part) for part in parts):
        return None
    return ".".join((*parts, "agent"))


def _prepare_dataset(args: argparse.Namespace) -> int:
    """Review a dataset without executing agents or contacting providers."""
    from agent_accelerator.dataset_prep import import_cases, review_cases, write_draft

    cases = import_cases(args.source)
    review = review_cases(cases)
    print(f"Cases: {review.total}; with deterministic assertions: {review.covered}")
    print(f"Without deterministic assertions: {review.uncovered}; repeated inputs: {review.repeated_inputs}")
    print(f"Empty inputs: {review.empty_inputs}")
    print("Review status: DRAFT; expected answers and coverage require human review.")
    if args.require_assertions and (review.uncovered or review.empty_inputs):
        print("ERROR dataset has uncovered cases or empty inputs", file=sys.stderr)
        return EXIT_ERROR
    if args.output is not None:
        write_draft(args.output, cases)
        print(f"Draft written: {args.output.as_posix()}")
    return EXIT_OK


def _doctor(args: argparse.Namespace) -> int:
    """Check local inputs and importability without executing agent factories or creating run artefacts.

    Importing a user module executes its top-level Python statements, so only
    run this with trusted application code. No agent factory or scorer is called.
    """
    from agent_accelerator.adapters import load_factory
    from agent_accelerator.dataset import load_dataset

    cases = load_dataset(args.dataset)
    references = [("agent", args.agent)]
    references += [(name.replace("_", "-"), getattr(args, name)) for name in ("input_map", "output_map")]
    references += [("scorer", ref) for ref in args.scorer]
    for label, reference in references:
        if reference is not None:
            load_factory(reference)
            print(f"OK {label}: {reference}")
    print(f"OK dataset: {len(cases)} valid case(s); adapter: {args.adapter}")
    if args.adapter == "langgraph":
        if args.input_map is None:
            print(
                "note: graphs without a 'messages' state channel need --input-map module:function",
                file=sys.stderr,
            )
        if args.output_map is None:
            print(
                "note: graphs without an AI message or structured_response need --output-map module:function",
                file=sys.stderr,
            )
    print("PASS: preflight complete; no agent factory, evaluation, or model was executed by AEA")
    return EXIT_OK


def _run(args: argparse.Namespace) -> int:
    return _execute_run(args)[0]


def _execute_run(args: argparse.Namespace) -> tuple[int, Path]:
    """Execute in a fresh supervised process when a whole-run deadline is requested."""
    timeout = getattr(args, "run_timeout", None)
    if timeout is None:
        return _execute_local_run(args)
    if timeout < 1:
        raise ValueError("--run-timeout must be at least 1 second")
    if args.capture_content:
        raise ValueError("--run-timeout requires redacted output (no --capture-content)")
    from agent_accelerator.run import new_run_dir
    from agent_accelerator.worker import supervise

    run_dir = new_run_dir(args.runs_dir)
    try:
        code = supervise(args, run_dir, timeout)
    except BaseException:
        shutil.rmtree(run_dir, ignore_errors=True)
        raise
    if code != EXIT_OK and not (run_dir / "report.md").is_file():
        shutil.rmtree(run_dir, ignore_errors=True)
    return code, run_dir


def _execute_local_run(args: argparse.Namespace, run_dir: Path | None = None) -> tuple[int, Path]:
    """Run only evaluation and reporting, never compare or activate a baseline."""
    # Order matters: tracing must be configured before the adapter imports the framework.
    from agent_accelerator.report import validate_prices
    from agent_accelerator.run import new_run_dir

    validate_prices(args.input_price, args.output_price)  # fail before spending on a run
    judge_config = _judge_config(args)
    strict = getattr(args, "strict", False)
    case_timeout = getattr(args, "case_timeout", None)
    if case_timeout is not None and case_timeout < 1:
        raise ValueError("--case-timeout must be at least 1 second")
    case_ids: list[str] = []
    deterministic_ids: list[str] = []
    if strict:
        from agent_accelerator.dataset import has_effective_assertion, load_dataset

        cases = load_dataset(args.dataset)
        case_ids = sorted(case.id for case in cases)
        deterministic_ids = [case.id for case in cases if has_effective_assertion(case)]
        if len(deterministic_ids) != len(cases) and not (args.scorer or judge_config):
            raise ValueError("strict evaluation requires an effective evaluator for every case")
        if args.capture_content:
            raise ValueError("strict evaluation requires redacted output")
    if run_dir is None:
        run_dir = new_run_dir(args.runs_dir)
    from agent_accelerator.tracing import configure_tracing

    provider = configure_tracing(run_dir / "traces.jsonl", args.capture_content)
    from agent_accelerator.adapters import load_factory
    from agent_accelerator.compare import load_results
    from agent_accelerator.report import render_case_lines, render_run
    from agent_accelerator.run import build_task, run_task

    try:
        scorers = [load_factory(ref)() for ref in args.scorer]
        task = build_task(
            args.dataset,
            args.agent,
            args.adapter,
            args.capture_content,
            extra_scorers=scorers,
            epochs=args.epochs,
            judge_config=judge_config,
            input_map=args.input_map,
            output_map=args.output_map,
            config=args.config.as_posix() if args.config else None,
        )
        if strict:
            assert task.metadata is not None
            provenance = task.metadata.get("judge")
            task.metadata["strict_manifest"] = {
                "version": 1,
                "case_ids": case_ids,
                "deterministic_ids": sorted(deterministic_ids),
                "epochs": args.epochs,
                "case_timeout": case_timeout,
                **({"run_timeout": args.run_timeout} if getattr(args, "run_timeout", None) is not None else {}),
                "scorers": args.scorer,
                "adapter": args.adapter,
                "input_map": args.input_map,
                "output_map": args.output_map,
                "judge": {k: v for k, v in provenance.items() if not k.endswith("_path")}
                if provenance else None,
            }
        log_path = run_task(task, run_dir, args.capture_content, args.max_samples, case_timeout=case_timeout)
    except BaseException:
        # Nothing usable was written, and a log that failed mid-scrub may still hold payloads.
        try:
            provider.shutdown()
        finally:
            shutil.rmtree(run_dir, ignore_errors=True)
        raise
    provider.shutdown()
    results = load_results(log_path)
    report_path = run_dir / "report.md"
    report_path.write_text(render_run(results, _traces(run_dir), args.input_price, args.output_price), encoding="utf-8")
    passed = sum(c.passed for c in results.cases.values())
    print(f"{run_dir.as_posix()}  status={results.status}  passed={passed}/{len(results.cases)}")
    for line in render_case_lines(results):
        print(line)
    if passed < len(results.cases) and not args.capture_content:
        hint = "failure values are redacted; rerun with --capture-content to see them (do not commit that log)"
        print(f"hint: {hint}", file=sys.stderr)
    print(f"report: {report_path.as_posix()}")
    if any(case.error == "sample execution limit" for case in results.cases.values()):
        print("ERROR sample execution limit reached; baseline not updated", file=sys.stderr)
        return EXIT_ERROR, run_dir
    if strict and results.integrity_errors:
        for error in results.integrity_errors:
            print(f"strict evaluation error: {error}", file=sys.stderr)
        return EXIT_ERROR, run_dir
    return (EXIT_OK if results.status == "success" else EXIT_ERROR), run_dir


def _judge_config(args: argparse.Namespace) -> "JudgeConfig | None":
    from agent_accelerator.judge import JudgeConfig

    if args.judge is None:
        if args.golden or args.judge_rubric or args.judge_baseline:
            raise ValueError("--golden, --judge-rubric and --judge-baseline need --judge MODEL")
        return None
    if args.golden and args.judge_baseline:
        raise ValueError("--golden and --judge-baseline cannot be combined: choose a reference or a baseline run")
    if args.judge_baseline:
        _check_judge_baseline(args.judge_baseline, args.dataset)
    _check_judge_files(args.golden, args.judge_rubric, args.dataset)
    return JudgeConfig(args.judge, args.golden, args.judge_rubric, args.judge_baseline)


def _check_judge_files(golden_path: Path | None, rubric_path: Path | None, dataset: Path) -> None:
    """Fails on an unusable golden or rubric file before the run directory exists."""
    from agent_accelerator.dataset import load_dataset
    from agent_accelerator.judge import load_golden, load_rubric

    if golden_path is not None:
        load_golden(golden_path, {c.id for c in load_dataset(dataset)})
    if rubric_path is not None:
        load_rubric(rubric_path)


def _check_judge_baseline(baseline_path: Path, dataset: Path) -> None:
    """Fails on an unusable baseline before the run directory exists; warns when its dataset may differ."""
    from agent_accelerator.dataset import dataset_sha256
    from agent_accelerator.judge import baseline_dataset_warning, load_baseline

    warning = baseline_dataset_warning(load_baseline(baseline_path), dataset_sha256(dataset))
    if warning:
        print(f"warning: {warning}", file=sys.stderr)


def _compare(args: argparse.Namespace) -> int:
    regressed, text = _comparison(args.baseline, args.current, args)
    if args.output:
        args.output.write_text(text, encoding="utf-8")
    print(text)
    return EXIT_REGRESSION if regressed else EXIT_OK


def _comparison(baseline_path: Path, current_path: Path, args: argparse.Namespace) -> tuple[bool, str]:
    """Compares two runs with the threshold flags in args; returns whether it regressed and the Markdown report."""
    from agent_accelerator.compare import Thresholds, compare, load_results
    from agent_accelerator.report import render_comparison

    thresholds = Thresholds(
        args.max_new_failures, args.max_pass_rate_drop, args.max_error_rate_increase, args.max_p_value,
        strict=getattr(args, "strict", False),
    )
    baseline = load_results(baseline_path, args.min_case_pass_rate)
    cmp = compare(baseline, load_results(current_path, args.min_case_pass_rate), thresholds)
    return cmp.regressed, render_comparison(cmp)


def _check(args: argparse.Namespace) -> int:
    """Runs the dataset, then freezes the run as the baseline or compares it against the baseline."""
    baseline: Path = args.baseline
    if args.update_baseline:
        _validate_baseline_target(baseline, args.runs_dir, args.capture_content)
    elif not baseline.exists():
        from agent_accelerator.baseline import activation_backup_path

        if activation_backup_path(baseline) is None:
            raise FileNotFoundError(f"no baseline at {baseline.as_posix()}; run with --update-baseline first")

    code, run_dir = _execute_run(args)
    if code != EXIT_OK:
        print(f"ERROR run did not succeed: {run_dir.as_posix()}")
        return EXIT_ERROR
    if args.update_baseline:
        if getattr(args, "strict", False):
            from agent_accelerator.compare import load_results

            results = load_results(run_dir, args.min_case_pass_rate)
            if any(not case.passed for case in results.cases.values()) and not args.allow_failing_baseline:
                print("ERROR strict baseline has failing cases; use --allow-failing-baseline to acknowledge",
                      file=sys.stderr)
                return EXIT_ERROR
        from agent_accelerator.baseline import freeze_run_as_baseline

        previous = freeze_run_as_baseline(
            run_dir, baseline, args.runs_dir, args.capture_content, _validate_baseline_target
        )
        print(f"BASELINE frozen: {baseline.as_posix()} from {run_dir.as_posix()}")
        if previous is not None:
            print(f"BASELINE previous version retained: {previous.as_posix()}")
        return EXIT_OK

    regressed, text = _comparison(baseline, run_dir, args)
    comparison_path = run_dir / "comparison.md"
    comparison_path.write_text(text, encoding="utf-8")
    verdict = "REGRESSION" if regressed else "OK"
    print(
        f"{verdict}: baseline {baseline.as_posix()}  run {run_dir.as_posix()}  comparison {comparison_path.as_posix()}"
    )
    return EXIT_REGRESSION if regressed else EXIT_OK


def _validate_baseline_target(baseline: Path, runs_dir: Path, capture_content: bool) -> None:
    """Refuses a baseline that would hold unredacted content, or a path that is unsafe to replace."""
    from inspect_ai.log import read_eval_log

    from agent_accelerator.compare import resolve_log

    if capture_content:
        raise ValueError("--update-baseline cannot be combined with --capture-content: a baseline must be redacted")
    if any(part.is_symlink() for part in (baseline, *baseline.parents)):
        raise ValueError(f"--baseline {baseline.as_posix()} traverses a symlink; refusing to replace it")
    if runs_dir.resolve().is_relative_to(baseline.resolve()):
        raise ValueError(f"--baseline {baseline.as_posix()} contains --runs-dir {runs_dir.as_posix()}")
    if not baseline.exists() or (baseline.is_dir() and not any(baseline.iterdir())):
        return
    if not baseline.is_dir():
        raise ValueError(f"--baseline {baseline.as_posix()} exists and is not a run directory")
    # Preserve the published invalid-baseline diagnostic for linked files
    # before the generic log resolver can reject a linked JSON directly.
    linked_files = sorted(entry.name for entry in baseline.iterdir() if entry.is_symlink())
    if linked_files:
        raise ValueError(
            f"--baseline {baseline.as_posix()} has unrelated or linked files "
            f"({', '.join(linked_files)}); refusing to replace it"
        )
    try:
        log_path = resolve_log(baseline)
    except FileNotFoundError:
        raise ValueError(f"--baseline {baseline.as_posix()} is not a run directory; refusing to replace it") from None

    # A directory with one arbitrary .json file must not qualify for recursive
    # deletion. Only a parsed Inspect log and standard run artefacts may be
    # replaced. Reject linked files, subdirectories and user-added documents.
    allowed = {log_path.name, "report.md", "comparison.md", "traces.jsonl"}
    unexpected = sorted(
        entry.name
        for entry in baseline.iterdir()
        if entry.name not in allowed or entry.is_symlink() or not entry.is_file()
    )
    if unexpected:
        raise ValueError(
            f"--baseline {baseline.as_posix()} has unrelated or linked files "
            f"({', '.join(unexpected)}); refusing to replace it"
        )
    try:
        log = read_eval_log(log_path)
    except Exception:
        raise ValueError(
            f"--baseline {baseline.as_posix()} has no valid Inspect eval log; refusing to replace it"
        ) from None
    # A valid Inspect JSON log is not necessarily a privacy-safe AEA baseline.
    # Refuse obvious raw payloads rather than preserving them in hidden backups.
    # Score provenance and user-controlled identifiers still require review.
    from agent_accelerator.run import REDACTED

    metadata = log.eval.metadata or {}
    if metadata.get("capture_content") is True or (log.metadata or {}).get("capture_content") is True:
        raise ValueError(f"--baseline {baseline.as_posix()} records captured content; refusing to replace it")
    for sample in log.samples or []:
        if (
            sample.input != REDACTED
            or sample.target != REDACTED
            or sample.messages
            or sample.events
            or sample.attachments
            or sample.store
            or sample.output.completion
            or sample.output.choices
        ):
            raise ValueError(
                f"--baseline {baseline.as_posix()} contains unredacted sample content; refusing to replace it"
            )


def _report(args: argparse.Namespace) -> int:
    from agent_accelerator.compare import load_results
    from agent_accelerator.report import render_run

    traces = _traces(args.run if args.run.is_dir() else args.run.parent)
    print(render_run(load_results(args.run), traces, args.input_price, args.output_price))
    return EXIT_OK


def _backups(args: argparse.Namespace) -> int:
    """List retained previous AEA baselines without modifying or reading their contents."""
    from agent_accelerator.baseline import retained_backup_paths

    backups = retained_backup_paths(args.baseline)
    if not backups:
        print(f"No retained AEA baseline backups found for {args.baseline.as_posix()}")
    else:
        print(f"Retained AEA baseline backups for {args.baseline.as_posix()}:")
        for previous in backups:
            print(f"  {previous.as_posix()}")
    print("Read-only inventory. Nothing was removed; review retention and access before cleanup.")
    return EXIT_OK


def _export(args: argparse.Namespace) -> int:
    from agent_accelerator.export import BrowserError, export_report

    try:
        path = export_report(args.report, args.format, args.output)
    except BrowserError as exc:
        print(f"error: {exc}; try --format html", file=sys.stderr)
        return EXIT_ERROR
    print(path.as_posix())
    return EXIT_OK


def _traces(run_dir: Path) -> "list[TraceSummary] | None":
    from agent_accelerator.trace_summary import summarise_traces

    path = run_dir / "traces.jsonl"
    return summarise_traces(path) if path.exists() else None


def _add_price_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--input-price", type=float, help="USD per million input tokens, for an estimated cost")
    parser.add_argument("--output-price", type=float, help="USD per million output tokens, for an estimated cost")


def _add_run_args(parser: argparse.ArgumentParser, *, deferred: bool = False) -> None:
    parser.add_argument("dataset", type=Path, help="JSONL dataset file")
    parser.add_argument(
        "--config",
        type=Path,
        metavar="FILE",
        help="legacy or versioned evaluation TOML; flags given on the command line win",
    )
    parser.add_argument("--agent", help="agent factory as module:function (required, here or in --config)")
    parser.add_argument("--adapter", choices=ADAPTERS, help="default: strands")
    parser.add_argument(
        "--input-map",
        metavar="MODULE:FUNCTION",
        help="langgraph only: function turning the question into the graph's input dict (for state with no messages)",
    )
    parser.add_argument(
        "--output-map",
        metavar="MODULE:FUNCTION",
        help="langgraph only: function turning the final graph state into the answer string",
    )
    parser.add_argument("--runs-dir", type=Path, default=Path("runs"))
    parser.add_argument("--capture-content", action="store_true", help="keep prompts, outputs and tool payloads")
    parser.add_argument("--epochs", type=int, default=None if deferred else 1, help="run each case N times")
    parser.add_argument("--case-timeout", type=int, metavar="SECONDS", help="Inspect per-sample clock-time limit")
    parser.add_argument("--run-timeout", type=int, metavar="SECONDS", help="whole-run supervised worker deadline")
    parser.add_argument("--max-samples", type=int, help="run at most N cases at once (default: Inspect's limit)")
    parser.add_argument(
        "--scorer",
        action="append",
        default=None if deferred else [],
        help="extra Inspect scorer as module:function (repeatable); a case passes only if every scorer passes",
    )
    parser.add_argument(
        "--judge",
        metavar="MODEL",
        help="add an LLM judge scorer using this Inspect model, e.g. bedrock/us.anthropic.claude-haiku-5-5 "
        "(mockllm/aea-judge-double: offline double)",
    )
    parser.add_argument(
        "--golden", type=Path, metavar="FILE", help="JSONL reference answers by case id for the judge (needs --judge)"
    )
    parser.add_argument(
        "--judge-rubric",
        type=Path,
        metavar="FILE",
        help="JSON list of judge criteria (default: built-in rubric; none with --judge-baseline)",
    )
    parser.add_argument(
        "--judge-baseline",
        type=Path,
        metavar="RUN",
        help="judge each answer against this run's answer (run directory or log made with --capture-content; "
        "needs --judge, not with --golden)",
    )
    _add_price_args(parser)


def _add_threshold_args(parser: argparse.ArgumentParser, *, deferred: bool = False) -> None:
    parser.add_argument("--max-new-failures", type=_nonnegative_int, default=None if deferred else 0)
    parser.add_argument(
        "--max-pass-rate-drop", type=_rate, default=None if deferred else 0.0, help="fraction, e.g. 0.05"
    )
    parser.add_argument("--max-error-rate-increase", type=_rate, default=None if deferred else 0.0,
                        help="fraction, e.g. 0.05")
    parser.add_argument(
        "--min-case-pass-rate",
        type=_positive_rate,
        default=None if deferred else 1.0,
        help="share of epochs a case must pass to count as passing, e.g. 0.8 (default 1.0: every epoch)",
    )
    parser.add_argument(
        "--max-p-value",
        type=_alpha,
        metavar="ALPHA",
        help="regress when a case's or the pooled pass rate fell with one-sided Fisher p <= ALPHA, e.g. 0.05",
    )


def _nonnegative_int(value: str) -> int:
    """Non-negative case count for regression gates."""
    try:
        count = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"must be a non-negative integer, got {value!r}") from None
    if count < 0:
        raise argparse.ArgumentTypeError(f"must be a non-negative integer, got {value!r}")
    return count


def _rate(value: str) -> float:
    """Finite proportion in [0, 1]; NaN must not silently disable a regression gate."""
    try:
        rate = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"must be a number between 0 and 1, got {value!r}") from None
    if not isfinite(rate) or not 0 <= rate <= 1:
        raise argparse.ArgumentTypeError(f"must be a finite number between 0 and 1, got {value!r}")
    return rate


def _positive_rate(value: str) -> float:
    rate = _rate(value)
    if rate == 0:
        raise argparse.ArgumentTypeError("must be greater than 0 and at most 1")
    return rate


def _alpha(value: str) -> float:
    """A significance level strictly between 0 and 1; argparse turns the error into exit code 2."""
    try:
        alpha = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {value!r}") from None
    if not 0 < alpha < 1:
        raise argparse.ArgumentTypeError(f"must be between 0 and 1 exclusive, got {value}")
    return alpha


def build_parser(*, deferred: bool = False) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="aea", description="Agent evaluation and regression checks.")
    sub = parser.add_subparsers(dest="command", required=True)

    init = sub.add_parser("init", help="create an agent folder from the template")
    init.add_argument("dir", type=Path, help="folder to create (parents allowed)")
    init.add_argument("--force", action="store_true", help="overwrite agent.py and dataset.jsonl in a non-empty folder")
    init.set_defaults(func=_init)

    prepare = sub.add_parser("prepare-dataset", help="review CSV, JSON or JSONL cases and optionally write a draft")
    prepare.add_argument("source", type=Path, help="source file (.csv, .json or .jsonl)")
    prepare.add_argument("--output", type=Path, help="new JSONL draft path; existing files are never replaced")
    prepare.add_argument("--require-assertions", action="store_true", help="reject uncovered cases and empty inputs")
    prepare.set_defaults(func=_prepare_dataset)

    doctor = sub.add_parser("doctor", help="check dataset, config and factory imports without evaluating agents")
    doctor.add_argument("dataset", type=Path, help="JSONL dataset to validate without evaluating")
    doctor.add_argument("--config", type=Path, metavar="FILE", help="TOML adapter/agent/mapping settings")
    doctor.add_argument("--agent", help="agent factory as module:function (or supply via --config)")
    doctor.add_argument("--adapter", choices=ADAPTERS, help="default: strands")
    doctor.add_argument("--input-map", metavar="MODULE:FUNCTION", help="LangGraph input mapper to import-check")
    doctor.add_argument("--output-map", metavar="MODULE:FUNCTION", help="LangGraph output mapper to import-check")
    doctor.add_argument("--scorer", action="append", default=None if deferred else [],
                        help="custom scorer to import-check (repeatable)")
    doctor.set_defaults(func=_doctor)

    run = sub.add_parser("run", help="run an agent against a dataset")
    _add_run_args(run, deferred=deferred)
    run.add_argument("--strict", action=argparse.BooleanOptionalAction, default=None if deferred else False,
                     help="require effective scoring and complete runs")
    run.set_defaults(func=_run)

    cmp = sub.add_parser("compare", help="compare a run against a baseline")
    cmp.add_argument("baseline", type=Path, help="baseline run directory or log file")
    cmp.add_argument("current", type=Path, help="current run directory or log file")
    _add_threshold_args(cmp)
    cmp.add_argument("--output", type=Path, help="also write the Markdown report here")
    cmp.add_argument("--strict", action="store_true", help="require matching complete strict evaluation manifests")
    cmp.set_defaults(func=_compare)

    rep = sub.add_parser("report", help="print the Markdown report for a run")
    rep.add_argument("run", type=Path, help="run directory or log file")
    _add_price_args(rep)
    rep.set_defaults(func=_report)

    backups = sub.add_parser("backups", help="list retained previous baselines without deleting them")
    backups.add_argument("baseline", type=Path, help="active baseline directory whose prior copies to inspect")
    backups.set_defaults(func=_backups)

    chk = sub.add_parser("check", help="run a dataset and compare it against a baseline run directory")
    _add_run_args(chk, deferred=deferred)
    chk.add_argument("--baseline", type=Path, required=True, help="baseline run directory")
    chk.add_argument(
        "--update-baseline", action="store_true", help="replace the baseline with this run instead of comparing"
    )
    _add_threshold_args(chk, deferred=deferred)
    chk.add_argument("--strict", action=argparse.BooleanOptionalAction, default=None if deferred else False,
                     help="require effective scoring and complete matching runs")
    chk.add_argument(
        "--allow-failing-baseline", action="store_true", help="acknowledge failing cases in a strict baseline"
    )
    chk.set_defaults(func=_check)

    exp = sub.add_parser("export", help="export a Markdown report to a self-contained HTML file or PDF")
    exp.add_argument("report", type=Path, help="report Markdown file (report.md or a compare --output file)")
    exp.add_argument("--format", choices=["html", "pdf"], default="pdf", help="output format (default: pdf)")
    exp.add_argument("--output", type=Path, help="output file (default: next to the report, with the new extension)")
    exp.set_defaults(func=_export)
    return parser


def _apply_config(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """Fills run settings left unset on the command line from --config, then the built-in defaults."""
    if args.config is not None:
        config = load_config(args.config)
        for key, value in config.items():
            if not hasattr(args, key):
                # All sections have already been validated. Doctor only checks
                # imports; run has no comparison thresholds.
                if key in (*EVALUATION_KEYS, *GATE_KEYS):
                    continue
                raise ConfigError("unsupported configuration setting")
            if getattr(args, key) is None:
                setattr(args, key, value)
    defaults = {
        "epochs": 1, "scorer": [], "strict": False, "max_new_failures": 0,
        "max_pass_rate_drop": 0.0, "max_error_rate_increase": 0.0, "min_case_pass_rate": 1.0,
    }
    for key, value in defaults.items():
        if hasattr(args, key) and getattr(args, key) is None:
            setattr(args, key, value)
    if args.adapter is None:
        args.adapter = "strands"
    if args.agent is None:
        parser.error("--agent is required (flag or config)")
    # Syntax-check selected references before allocating a run directory,
    # including flags that override a valid TOML value. No user code is imported.
    from agent_accelerator.adapters import validate_factory_reference

    for key in ("agent", "input_map", "output_map", "scorer"):
        references = args.scorer if key == "scorer" else [getattr(args, key)]
        for ref in references:
            if ref is None:
                continue
            try:
                validate_factory_reference(ref)
            except ValueError as exc:
                raise ConfigError(f"--{key.replace('_', '-')}: {exc}") from None


def main(argv: list[str] | None = None) -> int:
    parser = build_parser(deferred=True)
    args = parser.parse_args(argv)
    if hasattr(args, "config"):
        try:
            _apply_config(parser, args)
        except ConfigError as exc:
            # A malformed or unreadable config is a run error (return code 2),
            # not an argparse usage exception. Reject it before any run exists.
            print(f"error: {exc}", file=sys.stderr)
            return EXIT_ERROR
    if (getattr(args, "input_map", None) or getattr(args, "output_map", None)) and args.adapter != "langgraph":
        parser.error("--input-map and --output-map need --adapter langgraph")  # exits with code 2
    if getattr(args, "allow_failing_baseline", False) and not (args.strict and args.update_baseline):
        parser.error("--allow-failing-baseline requires --strict --update-baseline")
    sys.path.insert(0, str(Path.cwd()))  # agent factories are resolved relative to the working directory
    try:
        return args.func(args)
    except (ValueError, FileNotFoundError, ImportError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except OSError as exc:
        print(f"error: filesystem or operating-system failure ({type(exc).__name__})", file=sys.stderr)
        return EXIT_ERROR
    except KeyboardInterrupt:
        print("error: evaluation interrupted", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())

# AEA usage

**Start here for complete copy-and-run procedures:** [step-by-step workflows](STEP_BY_STEP.md). The quickstart focuses on Windows PowerShell, one-command framework examples, an offline starter and output locations. For Linux/macOS initial setup see [onboarding](ONBOARDING.md).


## Agent factories

Provide `module:function` through `--agent`, or in a TOML configuration. The function must construct an independently usable Strands agent or local LangGraph graph for each evaluation. References use a Python-importable dotted module and a single callable attribute, for example `agent:build_agent` when running from the application directory. Invalid reference syntax is rejected before a run directory is created. A missing application module is reported with a working-directory hint; missing dependencies imported by the application are reported separately.

## Datasets

Use one JSON object per line with a unique `id` and an `input`. Optional expectations include `expected_output`, `output_contains`, `output_not_contains`, `expected_json_schema`, `expected_tool_calls`, `expected_tools`, `forbidden_tools`, `tool_order`, `expected_tool_args` and `expect_interrupt`. Invalid `expected_json_schema` definitions fail during dataset validation, before agent execution.

## Commands

`aea init PATH`: create a starter agent and dataset.

`aea run DATASET --agent module:factory --adapter strands`: evaluate an agent.

`aea check DATASET ... --baseline PATH --update-baseline`: create or update a baseline after validating the target path. An update retains the previous baseline at a sibling `.NAME.aea-backup-*/previous` path and rejects unrelated files. Backups are not deleted automatically. On POSIX, newly frozen snapshot folders and files are restricted to owner-only permissions; Windows ACL configuration still needs review. Do not point this command at unrelated user data or run concurrent writers.

`aea check DATASET ... --baseline PATH`: compare the latest evaluation with the saved baseline.

`aea backups BASELINE`: read-only inventory of previously retained baseline folders. It never deletes, edits or restores data. Inspect each listed backup's contents, access permissions, ownership and retention policy before manually removing anything.

`aea compare BASELINE CURRENT`: compare two existing logs or run directories.

`aea report RUN`: render a Markdown summary.

`aea export report.md --format html`: create a self-contained HTML report. PDF requires a local supported Chromium browser.

For evaluations with multiple epochs, the existing estimated cost describes a normalised single pass through the cases. Reports additionally show summed provider-reported tokens across all epochs and an estimated total evaluation cost when every epoch supplies both token counts. Partial usage produces an explicit `n/a` total instead of silently treating missing usage as zero. These are estimates based on user-supplied USD prices, not billing records.

Use `aea --help` and `aea COMMAND --help` for all flags.

## Local smoke checks

```sh
uv run --locked python scripts/check_examples.py
```

All sample models run locally. Never enable a live-agent factory or a paid judge in automated CI without explicit approval.


### Strict regression gates

Use `aea check DATASET --config aea.toml --baseline baseline --strict --update-baseline`
to create a strict baseline, then repeat without `--update-baseline`.
Use `aea compare BASELINE CURRENT --strict` for offline comparison.
Strict mode requires a meaningful deterministic assertion or a configured judge/custom
scorer, complete case/epoch coverage, matching dataset fingerprints and matching
evaluation policy (adapter, mappings, scorer references, judge provenance and epochs).
Skipped or conflicting judges are evaluation errors, except an expected interrupt
with deterministic checks. Failing strict baselines require explicit
`--allow-failing-baseline`. Strict mode requires redacted runs and a newly created
strict baseline; legacy logs remain supported by non-strict comparisons.
Scorer reference identity is recorded, not proof that scorer source code is unchanged.


### Execution limits and input size

Use `--case-timeout SECONDS` on `aea run` or `aea check` to set Inspect's
per-sample clock-time limit. A sample stopped by an execution limit is an
execution error, not a quality pass. Strict gates also reject recorded
agent/execution errors even if an imperfect baseline was acknowledged.
Strict comparisons record the chosen timeout in the evaluation manifest.
This is cooperative execution control, not an OS-level kill guarantee for
blocking synchronous code or external child processes. A full-run worker
deadline and process-tree cancellation remain future work.
JSONL dataset loading is capped at 64 MiB by default; library callers may
supply an explicit `max_bytes` to `load_dataset`. Invalid UTF-8 is rejected
without quoting input bytes.


### Whole-run deadline

`aea run DATASET --config aea.toml --run-timeout 300` or the same flag on
`aea check` starts evaluation and reporting in a fresh supervised Python
worker. Comparison and baseline activation stay in the parent, so a timed-out
worker cannot activate a new baseline via the AEA CLI. This mode disallows
raw content capture. On POSIX the supervisor kills the worker's process
group; on Windows it attempts taskkill /T /F and falls back to killing the
direct worker. Detached processes and arbitrary application side effects are
not contained. This is not a sandbox, network restriction or security
approval. The deadline covers the worker, not subsequent baseline activation.
Strict manifests record the optional whole-run deadline; use the same value
for strict comparison runs.


### Versioned evaluation configuration (schema 1)

Existing flat TOML files remain supported. To share evaluation and gate
settings, declare an integer `schema_version = 1`:

```toml
schema_version = 1
adapter = "strands"
agent = "examples.calculator.agent:build_agent"

[evaluation]
epochs = 1
max_samples = 1
case_timeout = 30
run_timeout = 300

[gate]
strict = true
max_new_failures = 0
max_pass_rate_drop = 0.0
max_error_rate_increase = 0.0
min_case_pass_rate = 1.0
```

Optional evaluation keys: `scorer` (array of factory references), `judge`,
`golden`, `judge_rubric`, `judge_baseline`. Judge paths in TOML are relative
to the configuration file; CLI paths and the positional dataset remain
relative to the current directory. Optional gate key `max_p_value` is in
(0, 1). Explicit flags override the corresponding configured values, including
`--no-strict` and replacement of the entire scorer list by explicit
`--scorer` flags. Unspecified settings use existing defaults.

`doctor` validates the full configuration and checks configured factory
references without invoking factories. `run` applies execution settings and
strict mode but not comparison thresholds; `check` applies both sections.
`compare` still takes explicit threshold flags. A configured judge can make
provider calls during evaluation, so review the chosen model before running.
Credentials, raw content capture and baseline activation are not TOML settings.


### Prepare a draft dataset locally

`aea prepare-dataset cases.csv` previews structural coverage without writing
anything or executing an agent. Use `--output draft.jsonl` to create a new
JSONL file, and `--require-assertions` to reject cases without deterministic
assertions or with empty inputs.

CSV supports exactly the required columns `id,input` and optional
`expected_output,category` (the latter becomes metadata). Blank CSV expected
outputs are treated as missing; use JSON if an explicitly empty expected
answer is intentional. JSON accepts an array of full AEA case objects;
JSONL accepts the existing case format. IDs must be unique and nonblank.
The preview prints counts, not prompts or answer values. Repeated input
counts are informational, because different contracts can share an input.

An output is always a **draft**, never approved ground truth. Review expected
answers, negative and boundary scenarios, tool contracts and coverage before
freezing a baseline. The tool does not call models, invent answers or generate
test cases. Output must be a new .jsonl file in an existing directory; existing
files and symbolic links are rejected. Use a private trusted local directory
and approved synthetic data. POSIX output is owner-only; Windows ACLs and
concurrent hostile filesystem changes are outside this guarantee.


### Document extraction demonstration

See [synthetic invoice extraction](../examples/document_extraction/README.md)
for a 20-case offline structured-output example with exact field contracts,
missing-field handling and a deliberately defective regression run.

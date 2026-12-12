# Synthetic invoice extraction

This offline LangGraph demonstration evaluates text already extracted from
synthetic invoices. It is not a PDF/OCR engine, a live LLM benchmark or a
production invoice processor. The 20 hand-authored case contracts use JSON
Schema to validate exact identifiers, normalised dates and supplier names,
currency codes, ordered line items, nullable fields and arithmetic consistency.
Amounts are integers in minor currency units, so equality is exact without
floating-point rounding. A printed total is never inferred when absent.
Only four synthetic currencies with two decimal places are supported here.

Run from the repository root after the locked development install:

```sh
uv run --locked aea prepare-dataset examples/document_extraction/dataset.jsonl --require-assertions
uv run --locked aea check examples/document_extraction/dataset.jsonl --config examples/document_extraction/aea.toml --baseline runs-invoice-baseline --update-baseline
uv run --locked aea check examples/document_extraction/dataset.jsonl --config examples/document_extraction/aea.toml --baseline runs-invoice-baseline
uv run --locked aea check examples/document_extraction/dataset.jsonl --config examples/document_extraction/aea.toml --baseline runs-invoice-baseline --agent examples.document_extraction.agent:build_defective_agent
```

Use a new baseline path for the demonstration. Expected results: 20/20 cases
pass for the reference and unchanged runs (exit 0); the defective factory
passes 16/20 (exit 1), detecting identifier truncation, invented supplier,
incorrect arithmetic status and a dropped line item. The baseline remains
unchanged. All evidence is synthetic; no provider is invoked. CI exercises
both the direct contract tests and the full strict CLI comparison.

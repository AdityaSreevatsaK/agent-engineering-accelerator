import json
import os

import pytest

from agent_accelerator import cli
from agent_accelerator.dataset import load_dataset
from agent_accelerator.dataset_prep import import_cases, review_cases, write_draft


def test_csv_preview_is_read_only_and_reports_missing_expectations(tmp_path, capsys):
    source = tmp_path / "source.csv"
    source.write_text('id,input,expected_output,category\na,"question, one",answer,happy\nb,other,,edge\n',
                      encoding="utf-8")
    assert cli.main(["prepare-dataset", str(source)]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "Cases: 2; with deterministic assertions: 1" in out
    assert "Without deterministic assertions: 1" in out
    assert "DRAFT" in out
    assert "question, one" not in out
    assert list(tmp_path.iterdir()) == [source]


def test_import_json_preserves_structured_checks_and_metadata(tmp_path):
    source = tmp_path / "source.json"
    source.write_text(json.dumps([
        {"id": "a", "input": "question", "expected_json_schema": {"type": "object"},
         "metadata": {"category": "boundary"}, "expected_tool_calls": []},
    ]), encoding="utf-8")
    cases = import_cases(source)
    output = tmp_path / "draft.jsonl"
    write_draft(output, cases)
    assert load_dataset(output) == cases
    assert review_cases(cases).covered == 1
    if os.name == "posix":
        assert output.stat().st_mode & 0o077 == 0
    original = output.read_bytes()
    with pytest.raises(FileExistsError):
        write_draft(output, cases)
    assert output.read_bytes() == original


def test_require_assertions_fails_before_writing(tmp_path):
    source = tmp_path / "source.jsonl"
    source.write_text('{"id":"a","input":"question"}\n', encoding="utf-8")
    output = tmp_path / "draft.jsonl"
    assert cli.main(["prepare-dataset", str(source), "--output", str(output),
                     "--require-assertions"]) == cli.EXIT_ERROR
    assert not output.exists()


@pytest.mark.parametrize(("suffix", "content"), [
    (".csv", "id,input,unknown\na,b,c\n"),
    (".csv", "id,input,input\na,b,c\n"),
    (".csv", "id,input\na,b,c\n"),
    (".csv", "id,input\na\n"),
    (".json", '{"id":"a","input":"b"}'),
    (".json", '[{"id":"a","id":"b","input":"q"}]'),
    (".json", '[{"id":"a","input":"q","metadata":{"x":NaN}}]'),
    (".json", '[{"id":"a","input":"q"},{"id":"a","input":"r"}]'),
    (".json", '[{"id":" ","input":"q"}]'),
    (".json", "[]"),
])
def test_invalid_source_is_rejected_without_output(tmp_path, suffix, content):
    source = tmp_path / ("source" + suffix)
    source.write_text(content, encoding="utf-8")
    output = tmp_path / "draft.jsonl"
    assert cli.main(["prepare-dataset", str(source), "--output", str(output)]) == cli.EXIT_ERROR
    assert not output.exists()


def test_review_repeated_and_blank_inputs(tmp_path):
    source = tmp_path / "source.json"
    source.write_text('[{"id":"a","input":"q"},{"id":"b","input":"q"},{"id":"c","input":" "}]',
                      encoding="utf-8")
    review = review_cases(import_cases(source))
    assert review.repeated_inputs == 1
    assert review.empty_inputs == 1


def test_reject_linked_output(tmp_path):
    source = tmp_path / "source.json"
    source.write_text('[{"id":"a","input":"q"}]', encoding="utf-8")
    target = tmp_path / "target.jsonl"
    target.write_text("existing", encoding="utf-8")
    link = tmp_path / "draft.jsonl"
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    with pytest.raises(ValueError, match="symbolic"):
        write_draft(link, import_cases(source))
    assert target.read_text(encoding="utf-8") == "existing"

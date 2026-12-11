"""Exercise advisory PR, experiment and CLI documentation entrypoints."""

import csv
import hashlib
import json
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
from test_coverage_sources import commit, put, seed

from general_game_development_rag.cli import build_parser

ROOT = Path(__file__).resolve().parents[1]


def python_tool(script, *args):
    result = subprocess.run(
        [sys.executable, str(ROOT / script), *args], cwd=ROOT, capture_output=True, check=False
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    return result.stdout.decode("utf-8"), result.stderr.decode("utf-8")


def test_pr_retire_checks_exact_edges_warns_and_publishes_json(tmp_path, monkeypatch):
    report = tmp_path / "report.json"
    report.write_text(
        json.dumps(
            {
                "status": "warn",
                "findings": [
                    {"kind": "unbind", "doc": "d", "old": "first path.kt"},
                    {"kind": "unbind", "doc": "d", "old": "second.kt"},
                    {"kind": "unbind", "doc": "other", "old": "third.kt"},
                ],
            }
        ),
        encoding="utf-8",
    )
    body = "- retire d first path.kt: no longer maintained\nreplace d second.kt -> new.d: superseded\nretire d third.kt: wrong doc\nretire other third.kt: \n"
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"pull_request": {"body": body}}), encoding="utf-8")
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    out, err = python_tool("tools/check_pr_retire.py", str(report))
    assert not out
    assert "Unbind other" in err and '"third.kt"' in err
    assert "first path.kt" not in err and "second.kt" not in err
    text = summary.read_text(encoding="utf-8")
    assert "⚠️ Unbound sources" in text and "**missing PR rationale**" in text
    assert "<pre>" in text and "&quot;findings&quot;" in text
    body_file = tmp_path / "body.md"
    body_file.write_text(body + "retire other third.kt: explained\n", encoding="utf-8")
    _, err = python_tool("tools/check_pr_retire.py", str(report), "--body-file", str(body_file))
    assert not err


def test_experiment_sample_is_stable_stratified_and_blind(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    seed(root)
    for name, subject in [
        ("new.kt", "feat: new"),
        ("move.kt", "refactor: move"),
        ("tool.toml", "Use tool"),
        ("guide.md", "Update guide"),
    ]:
        put(root, name, "contents\n")
        commit(root, subject)
    one, two = tmp_path / "1.csv", tmp_path / "2.csv"
    for out in (one, two):
        summary, err = python_tool(
            "tools/pick_experiment_sample.py",
            "--repo",
            str(root),
            "--head",
            "HEAD",
            "--per-category",
            "1",
            "--output",
            str(out),
        )
        assert not err
        assert json.loads(summary)["categories"] == dict.fromkeys(
            ("行为", "重构", "配置", "文档"), 1
        )
    assert one.read_bytes() == two.read_bytes()
    with one.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.reader(stream))[1:]
    assert all(not any(row[4:]) and row[0] and row[1] for row in rows)
    assert rows == sorted(rows, key=lambda row: hashlib.sha256(f"p0:{row[0]}".encode()).digest())


def test_experiment_scores_labeled_tasks_not_blanks_or_indeterminate(tmp_path):
    worksheet, reports = tmp_path / "sample.csv", tmp_path / "reports.json"
    parent = "0" * 40
    inputs = [
        ("a", "[]", ["d"]),
        ("b", "[]", []),
        ("c", '["d"]', []),
        ("d", '["d", "e"]', ["d", "wrong"]),
        ("e", "[]", None),
        ("f", "", None),
    ]
    mapping = {}
    with worksheet.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["sha", "parent", "预期仍需复核的doc集合"])
        for initial, label, predicted in inputs:
            sha = initial * 40
            writer.writerow([sha, parent, label])
            if not label:
                continue
            mapping[sha] = {
                "mode": "sources",
                "target": sha,
                "base": parent,
                "status": "indeterminate"
                if predicted is None
                else "warn"
                if predicted
                else "clear",
                "findings": [{"kind": "review", "doc": doc} for doc in predicted or []],
                "changed": 2,
                "claimed": 1,
            }
    reports.write_text(json.dumps(mapping), encoding="utf-8")
    out, err = python_tool("tools/score_experiment.py", str(worksheet), "--reports", str(reports))
    payload, criterion = out.strip().rsplit("\n", 1)
    summary = json.loads(payload)
    assert not err
    assert "n=59" in criterion and "4.95%" in criterion
    assert summary["FPR"] == summary["FNR"] == "50.00% (1/2)"
    assert summary["doc_miss_rate"] == "66.67% (2/3)"
    assert summary["声明覆盖率"] == "50.00% (4/8)"
    assert (summary["scored_tasks"], summary["unlabeled"], summary["indeterminate"]) == (4, 1, 1)
    worksheet.write_text("sha,parent,预期仍需复核的doc集合\n", encoding="utf-8")
    out, _ = python_tool("tools/score_experiment.py", str(worksheet), "--reports", str(reports))
    summary = json.loads(out.strip().rsplit("\n", 1)[0])
    assert summary["FPR"] == summary["FNR"] == summary["声明覆盖率"] == "NA"


def test_readme_project_commands_match_argparse_help(capsys):
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    invocations = re.findall(r"(?m)(?:^|`)(uv run [^`\n]+)(?:`|$)", text)
    project_commands = 0
    for invocation in invocations:
        argv = shlex.split(invocation.split(" > ", 1)[0])[2:]
        if argv[:2] == ["--directory", "ForAI/rag"]:
            argv = argv[2:]
        if argv[0] == "ggrag" or argv[:2] == ["python", "manage.py"]:
            project_commands += 1
            args = argv[1:] if argv[0] == "ggrag" else argv[2:]
            parser = build_parser(prog="ggrag")
            parsed = parser.parse_args(args)
            subcommands = [parsed.command]
            if parsed.command == "embedding":
                subcommands.append(parsed.embedding_command)
            with pytest.raises(SystemExit) as exc:
                parser.parse_args([*subcommands, "--help"])
            assert exc.value.code == 0
            help_text = capsys.readouterr().out
        elif argv[0] == "python":
            script, *args = argv[1:]
            help_text, _ = python_tool(script, "--help")
        else:  # External uv/Ruff/pytest flags are not defined by this project.
            continue
        for flag in (arg.split("=", 1)[0] for arg in args if arg.startswith("--")):
            assert re.search(rf"(?<![\w-]){re.escape(flag)}(?![\w-])", help_text), invocation
    assert project_commands >= 8

"""Score completed human labels against per-commit sources-coverage JSON reports."""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from pathlib import Path

from pick_experiment_sample import LABEL


def rate(num: int, den: int) -> str:
    return f"{num / den:.2%} ({num}/{den})" if den else "NA"


def score(rows: list[dict], load_report) -> dict:
    fp = fn = neg = pos = missed_docs = wanted_docs = extra_tasks = claimed = changed = 0
    unlabeled = indeterminate = 0
    seen = set()
    for row in rows:
        sha = row["sha"]
        if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha) or sha in seen:
            raise ValueError(f"invalid or duplicate worksheet sha: {sha!r}")
        seen.add(sha)
        label = row[LABEL].strip()
        if not label:
            unlabeled += 1
            continue
        ids = json.loads(label)
        if not isinstance(ids, list) or not all(
            isinstance(x, str) and re.fullmatch(r"[a-zA-Z0-9_.-]+", x) for x in ids
        ):
            raise ValueError(f"{sha}: {LABEL} must be a JSON array of document IDs (or [])")
        expected = set(ids)
        report = load_report(sha)
        status = report.get("status")
        if report.get("mode") != "sources" or report.get("target") != sha:
            raise ValueError(f"{sha}: expected a sources report for this commit")
        if status == "indeterminate":
            indeterminate += 1
            continue
        if status not in {"clear", "warn"} or report.get("base") != row["parent"]:
            raise ValueError(f"{sha}: expected a clear/warn report against its worksheet parent")
        # A review, rename proposal or unbind is a human review signal for that doc.
        predicted = {
            item["doc"]
            for item in report["findings"]
            if item["kind"] in {"review", "rename", "unbind"}
        }
        if expected:
            pos += 1
            fn += not predicted
        else:
            neg += 1
            fp += bool(predicted)
        missed_docs += len(expected - predicted)
        wanted_docs += len(expected)
        extra_tasks += bool(predicted - expected)
        claimed += report["claimed"]
        changed += report["changed"]
    return {
        "worksheet_rows": len(rows),
        "unlabeled": unlabeled,
        "indeterminate": indeterminate,
        "scored_tasks": pos + neg,
        "FPR": rate(fp, neg),
        "FNR": rate(fn, pos),
        "doc_miss_rate": rate(missed_docs, wanted_docs),
        "tasks_with_extra_docs": rate(extra_tasks, pos + neg),
        "声明覆盖率": rate(claimed, changed),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "worksheet", type=Path, help="Completed CSV (blank means unlabeled, [] means no review)"
    )
    parser.add_argument(
        "--reports",
        type=Path,
        required=True,
        help="Directory of <sha>.json or JSON object keyed by sha",
    )
    args = parser.parse_args(argv)
    try:
        with args.worksheet.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            if not {"sha", "parent", LABEL} <= set(reader.fieldnames or []):
                raise ValueError("invalid worksheet columns")
            rows = list(reader)
        if args.reports.is_dir():

            def load_report(sha):
                return json.loads((args.reports / f"{sha}.json").read_text(encoding="utf-8-sig"))
        else:
            reports = json.loads(args.reports.read_text(encoding="utf-8-sig"))
            load_report = reports.__getitem__
        result = score(rows, load_report)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    print("零误报下 n=59 才能声明单侧 95% 上界 4.95%（有效阴性任务；1−0.05^(1/n)）。")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())

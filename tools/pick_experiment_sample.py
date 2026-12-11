"""Select deterministic Git strata for a blind human sources-coverage experiment."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path, PurePosixPath

CATEGORIES = ("行为", "重构", "配置", "文档")
LABEL = "预期仍需复核的doc集合"
FIELDS = ("sha", "parent", "task", "类别", LABEL, "证据", "理由", "标注人", "分钟", "分歧")
PREFIXES = {
    "feat": "行为",
    "fix": "行为",
    "revert": "行为",
    "refactor": "重构",
    "docs": "文档",
    "ci": "配置",
    "build": "配置",
    "config": "配置",
}
DOC_SUFFIXES = {".md", ".rst", ".adoc"}
CONFIG_SUFFIXES = {
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".cfg",
    ".conf",
    ".properties",
    ".lock",
    ".gradle",
}
CONFIG_NAMES = {
    "dockerfile",
    "makefile",
    "androidmanifest.xml",
    "build.gradle.kts",
    "settings.gradle.kts",
    ".gitignore",
    ".gitattributes",
    ".gitmodules",
    "package.json",
    "package-lock.json",
}


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        env={
            **os.environ,
            "GIT_NO_LAZY_FETCH": "1",
            "GIT_ALLOW_PROTOCOL": "",
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_NO_REPLACE_OBJECTS": "1",
        },
        capture_output=True,
        check=False,
    )
    if result.returncode:
        raise ValueError(result.stderr.decode("utf-8", errors="replace").strip())
    return result.stdout.decode("utf-8", errors="replace")


def classify(repo: Path, sha: str, parent: str, task: str) -> str:
    prefix = re.match(r"([a-z]+)(?:\([^)]*\))?!?:", task.lower())
    if prefix and prefix[1] in PREFIXES:
        return PREFIXES[prefix[1]]
    paths = [
        PurePosixPath(path.lower())
        for path in git(
            repo,
            "diff-tree",
            "--no-commit-id",
            "--no-renames",
            "--name-only",
            "-r",
            "-z",
            parent,
            sha,
            "--",
        ).split("\0")
        if path
    ]
    non_docs = [p for p in paths if p.suffix not in DOC_SUFFIXES and p.parts[0] != "docs"]
    if paths and not non_docs:
        return "文档"
    config = [
        p
        for p in non_docs
        if p.suffix in CONFIG_SUFFIXES
        or p.name in CONFIG_NAMES
        or p.parts[0] in {".github", ".gitea"}
    ]
    # Allow accompanying test changes, but require a config/build file and no product code.
    if config and all(
        {"test", "tests", "androidtest"}.intersection(p.parts) or p.stem.startswith("test_")
        for p in set(non_docs) - set(config)
    ):
        return "配置"
    return "行为"


def sample(repo: Path, head: str, per_category: int) -> tuple[str, list[tuple[str, ...]]]:
    tip = git(repo, "rev-parse", "--verify", "--end-of-options", head + "^{commit}").strip()
    log = git(
        repo,
        "log",
        "--no-merges",
        "--no-show-signature",
        "--format=%H%x00%P%x00%s",
        "-z",
        tip,
        "--",
    )
    fields = iter(log.split("\0")[:-1])
    population = sorted(
        zip(fields, fields, fields, strict=True),
        key=lambda row: hashlib.sha256(f"p0:{row[0]}".encode()).digest(),
    )
    counts = Counter()
    rows = []
    for sha, parent, task in population:
        if len(rows) == per_category * len(CATEGORIES):
            break
        if not parent:  # No comparison baseline for a root commit.
            continue
        category = classify(repo, sha, parent, task)
        if counts[category] >= per_category:
            continue
        # Keep commit subjects inert when a CSV is opened in a spreadsheet.
        if task.lstrip().startswith(("=", "+", "-", "@")):
            task = "'" + task
        rows.append((sha, parent, task, category, "", "", "", "", "", ""))
        counts[category] += 1
    return tip, rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--repo", type=Path, required=True, help="Read-only Git repository to sample"
    )
    parser.add_argument("--head", default="HEAD", help="Commit/ref that bounds the population")
    parser.add_argument(
        "--per-category", type=int, default=4, help="Maximum from each stratum (default: 4)"
    )
    parser.add_argument(
        "--output", type=Path, required=True, help="New CSV worksheet; never overwrites labels"
    )
    args = parser.parse_args(argv)
    if args.per_category < 0:
        parser.error("--per-category cannot be negative")
    try:
        tip, rows = sample(args.repo, args.head, args.per_category)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(FIELDS)
            writer.writerows(rows)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    counts = Counter(row[3] for row in rows)
    print(
        json.dumps(
            {
                "head": tip,
                "sample": len(rows),
                "requested_per_category": args.per_category,
                "categories": {key: counts[key] for key in CATEGORIES},
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())

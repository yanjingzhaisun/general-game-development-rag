"""Publish a warning-only sources report and check PR rationale for each dropped edge."""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
from pathlib import Path

ID = r"[a-zA-Z0-9_.-]+"


def has_rationale(body: str, doc: str, path: str) -> bool:
    edge = r"[ \t]+" + re.escape(doc) + r"[ \t]+" + re.escape(path)
    entry = rf"(?:retire{edge}|replace{edge}[ \t]+->[ \t]+{ID})"
    return bool(re.search(rf"^[ \t]*(?:[-*+][ \t]+)?{entry}:[ \t]*\S", body, flags=re.MULTILINE))


def summarize(report: dict, body: str) -> tuple[str, list[str]]:
    status = html.escape(str(report["status"]))
    lines = ["## ForAI sources coverage (advisory)", "", f"Status: **{status}**", ""]
    unbound = [item for item in report["findings"] if item["kind"] == "unbind"]
    warnings = []
    if unbound:
        lines.append("### ⚠️ Unbound sources (`unbind`)")
        lines.append("")
        for item in unbound:
            doc, path = item["doc"], item["old"]
            explained = has_rationale(body, doc, path)
            state = "reason supplied" if explained else "**missing PR rationale**"
            # JSON quoting handles unusual paths while HTML escaping prevents Markdown injection.
            label = html.escape(json.dumps(f"{doc} {path}", ensure_ascii=False))
            lines.append(f"- <code>{label}</code> — {state}")
            if not explained:
                warnings.append(
                    f"Unbind {doc} {json.dumps(path, ensure_ascii=False)}: add a retire or replace reason to the PR body."
                )
        lines.append("")
    lines.append(f"<pre>{html.escape(json.dumps(report, ensure_ascii=False, indent=2))}</pre>")
    return "\n".join(lines) + "\n", warnings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path, help="JSON report from coverage --mode sources")
    parser.add_argument("--body-file", type=Path, help="Local PR body instead of GITHUB_EVENT_PATH")
    parser.add_argument(
        "--summary-file", type=Path, help="Append Markdown (default: GITHUB_STEP_SUMMARY)"
    )
    args = parser.parse_args(argv)
    try:
        report = json.loads(args.report.read_text(encoding="utf-8-sig"))
        if args.body_file:
            body = args.body_file.read_text(encoding="utf-8-sig")
        elif event_path := os.environ.get("GITHUB_EVENT_PATH"):
            event = json.loads(Path(event_path).read_text(encoding="utf-8"))
            body = event["pull_request"].get("body") or ""
        else:
            body = ""
        summary, warnings = summarize(report, body)
        output = args.summary_file or os.environ.get("GITHUB_STEP_SUMMARY")
        if output:
            with Path(output).open("a", encoding="utf-8", newline="\n") as stream:
                stream.write(summary)
        else:
            print(summary, end="")
        for warning in warnings:
            print(f"WARNING: {warning}", file=sys.stderr)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"WARNING: Could not check PR source retirements: {exc}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())

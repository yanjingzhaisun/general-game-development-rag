"""Generate the README command table from the real argparse command tree."""

from __future__ import annotations

import argparse
from pathlib import Path

from general_game_development_rag.cli import build_parser

README = Path(__file__).resolve().parents[1] / "README.md"
BEGIN = "<!-- BEGIN COMMANDS -->"
END = "<!-- END COMMANDS -->"


def command_rows(parser: argparse.ArgumentParser, description: str):
    usage = " ".join(parser.format_usage().removeprefix("usage:").split()).replace("|", r"\|")
    description = description.replace("|", r"\|")
    yield f"| `{usage}` | {description} |"
    # argparse exposes no public iterator for nested subparsers or their help strings.
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for item in action._choices_actions:
                yield from command_rows(action.choices[item.dest], item.help or "")


def update_table(text: str) -> str:
    if text.count(BEGIN) != 1 or text.count(END) != 1 or text.index(BEGIN) > text.index(END):
        raise ValueError(f"README needs one ordered {BEGIN} / {END} pair")
    parser = build_parser(prog="ggrag")
    table = ["| argparse 命令 | 用途 |", "| --- | --- |", *command_rows(parser, parser.description)]
    return (
        text[: text.index(BEGIN)]
        + "\n".join([BEGIN, *table, END])
        + text[text.index(END) + len(END) :]
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check", action="store_true", help="Exit 1 if the README command table is out of date"
    )
    args = parser.parse_args(argv)
    before = README.read_text(encoding="utf-8")
    try:
        after = update_table(before)
    except ValueError as exc:
        print(exc)
        return 1
    if args.check:
        if before != after:
            print("README command table is stale; run python tools/gen_command_table.py")
            return 1
        print("README command table is up to date.")
    elif before != after:
        README.write_text(after, encoding="utf-8", newline="\n")
        print("Updated README command table.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

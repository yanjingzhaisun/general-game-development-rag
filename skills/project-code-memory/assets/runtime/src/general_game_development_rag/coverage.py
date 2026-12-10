"""Check code-change coverage using exactly the staged blobs or a commit range."""

from __future__ import annotations

import re
import subprocess
import tomllib
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .documents import Document, MemoryError, digest, parse_document, validate_memory_schema

CODE_SUFFIXES = {
    ".py",
    ".cs",
    ".cpp",
    ".c",
    ".h",
    ".hpp",
    ".gd",
    ".rs",
    ".js",
    ".ts",
    ".tsx",
    ".jsx",
    ".lua",
    ".shader",
    ".hlsl",
    ".glsl",
    ".go",
    ".java",
    ".swift",
}


def git(root: Path, *args: str, optional: bool = False) -> bytes:
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=False)
    if result.returncode and not optional:
        raise MemoryError(result.stderr.decode("utf-8", errors="replace").strip())
    return result.stdout if result.returncode == 0 else b""


def coverage(root: Path, base: str | None = None) -> dict:
    """Default: index versus HEAD (also works on an unborn branch). Base: HEAD versus base."""
    if base:
        revision = (
            git(root, "rev-parse", "--verify", "--end-of-options", base + "^{commit}")
            .decode()
            .strip()
        )
        changed_raw = git(root, "diff", "--no-renames", "--name-only", "-z", revision, "HEAD", "--")
        files_raw = git(root, "ls-tree", "-r", "--name-only", "-z", "HEAD")
        prefix = "HEAD:"
    else:
        changed_raw = git(root, "diff", "--cached", "--no-renames", "--name-only", "-z", "--")
        files_raw = git(root, "ls-files", "-z")
        prefix = ":"
    changed = {p.decode("utf-8") for p in changed_raw.split(b"\0") if p}
    available = {p.decode("utf-8") for p in files_raw.split(b"\0") if p}
    code_paths = sorted(path for path in changed if Path(path).suffix.lower() in CODE_SUFFIXES)
    records = {}
    for path in sorted(changed & available):
        if not (path.startswith("ForAI/") and path.endswith(".md")):
            continue
        doc = parse_document(path, git(root, "show", prefix + path).decode("utf-8-sig"))
        if doc.memory["kind"] != "change":
            continue
        for item in doc.memory.get("covers", []):
            records.setdefault(item["path"], []).append({**item, "document": path})
    results = []
    for path in code_paths:
        expected = digest(git(root, "show", prefix + path)) if path in available else "deleted"
        matches = [item for item in records.get(path, []) if item["sha256"] == expected]
        results.append(
            {"path": path, "sha256": expected, "covered": bool(matches), "records": matches}
        )
    return {
        "mode": "committed_range" if base else "staged",
        "files": results,
        "ok": all(item["covered"] for item in results),
        "scope": "Known code suffixes; verifies coverage records, not semantic correctness. See coverage.py CODE_SUFFIXES.",
    }


SOURCES_SCOPE = (
    "只查两棵 Git 树的精确 sources、文档同改及解绑；不查未声明依赖、未认领新增、"
    "指纹、正文正确性或复核质量；未检查未暂存内容。"
)
_UNMANAGED = {".cache", ".venv", ".models", "__pycache__"}
_INDEX = "INDEX"


@dataclass
class Tree:
    root: Path
    entries: dict[str, tuple[str, str]]  # path -> (mode, OID)
    documents: dict[str, tuple[Document, str]]  # stable ID -> (document, blob OID)

    def blob(self, oid: str) -> bytes:
        return git(self.root, "cat-file", "blob", oid)

    def resolve(self, path: str) -> str:
        """Follow links within this snapshot; never resolve one against the worktree."""
        pending = path.split("/")
        resolved = []
        links = 0
        while pending:
            part = pending.pop(0)
            if part in {"", "."}:
                continue
            if part == "..":
                if not resolved:
                    raise MemoryError(f"Path escapes project: {path}")
                resolved.pop()
                continue
            resolved.append(part)
            mode, oid = self.entries.get("/".join(resolved), ("", ""))
            if mode == "120000":
                links += 1
                if links > 40:
                    raise MemoryError(f"Too many symbolic links: {path}")
                target = self.blob(oid).decode("utf-8")
                if not target or target.startswith("/") or any(c in target for c in "\\:\0"):
                    raise MemoryError(f"Invalid symbolic link target: {path}")
                resolved.pop()
                pending = target.split("/") + pending
        return "/".join(resolved)


@dataclass(frozen=True)
class Event:
    status: str
    old: str | None
    new: str | None


def _nul_tokens(data: bytes) -> list[str]:
    return data.decode("utf-8").split("\0")[:-1]


def read_tree(root: Path, rev: str | None) -> Tree:
    """Read managed documents and path identities from an immutable commit or the index."""
    tree = Tree(root, {}, {})
    if rev is None:
        return tree
    if rev == _INDEX:
        for token in _nul_tokens(git(root, "ls-files", "--stage", "-z")):
            metadata, path = token.split("\t", 1)
            mode, oid, stage = metadata.split()
            if stage != "0":
                raise MemoryError(f"Unmerged index path: {path}")
            tree.entries[path] = mode, oid
        # An intent-to-add index entry is not a staged blob. Exclude Git's placeholders.
        diff_args = ("diff", "--cached", "--no-renames", "--diff-filter=A", "--name-only", "-z")
        visible = git(root, *diff_args, "--ita-visible-in-index", "--")
        invisible = git(root, *diff_args, "--ita-invisible-in-index", "--")
        for path in set(_nul_tokens(visible)) - set(_nul_tokens(invisible)):
            del tree.entries[path]
    else:
        for token in _nul_tokens(git(root, "ls-tree", "-r", "-z", rev)):
            metadata, path = token.split("\t", 1)
            mode, _, oid = metadata.split()
            tree.entries[path] = mode, oid

    seen = set()
    for path in sorted(tree.entries):
        if not (path.startswith("ForAI/") and path.endswith(".md")):
            continue
        if _UNMANAGED.intersection(PurePosixPath(path).parts):
            continue
        _, oid = tree.entries.get(tree.resolve(path), ("", ""))
        if not oid:
            raise MemoryError(f"Missing document blob: {path}")
        try:
            doc = parse_document(path, tree.blob(oid).decode("utf-8-sig"))
        except (TypeError, RecursionError) as exc:
            raise MemoryError(f"{path}: invalid document: {exc}") from exc
        validate_memory_schema(doc.meta, path)
        if doc.id in seen:
            raise MemoryError(f"Duplicate document id: {doc.id}")
        seen.add(doc.id)
        if doc.memory["kind"] != "report":
            tree.documents[doc.id] = doc, oid
    return tree


def bindings(tree: Tree) -> set[tuple[str, str]]:
    """Return explicit document-to-source edges, not probe or change-record relationships."""
    edges = set()
    for doc_id, (doc, _) in tree.documents.items():
        for source in doc.memory.get("sources", []):
            raw = source["path"]
            path = PurePosixPath(raw)
            if (
                not path.parts
                or path.is_absolute()
                or ".." in path.parts
                or any(c in raw for c in "\\:\0")
            ):
                raise MemoryError(f"{doc.path}: invalid source path: {raw!r}")
            tree.resolve(path.as_posix())  # Check historical symlinks without changing the edge.
            edges.add((doc_id, path.as_posix()))
    return edges


def diff_events(root: Path, left: str | None, right: str, *paths: str) -> list[Event]:
    args = ["diff", "--name-status", "-z", "-M50%", "-l0", "--ignore-submodules=none"]
    if right == _INDEX:
        args.extend(["--cached", "--ita-invisible-in-index"])
        if left is not None:
            args.append(left)
    else:
        args.extend([left, right])
    tokens = iter(_nul_tokens(git(root, *args, "--", *(f":(literal){p}" for p in paths))))
    events = []
    for status in tokens:
        path = next(tokens)
        if status.startswith("R"):
            events.append(Event(status, path, next(tokens)))
        elif status == "A":
            events.append(Event(status, None, path))
        elif status == "D":
            events.append(Event(status, path, None))
        else:
            events.append(Event(status, path, path))
    return events


def configured_suffixes(tree: Tree) -> frozenset[str]:
    default = frozenset(CODE_SUFFIXES | {".kt", ".kts"})
    entry = tree.entries.get("pyproject.toml")
    if entry is None:
        return default
    path = tree.resolve("pyproject.toml")
    if path not in tree.entries:
        raise MemoryError("Missing pyproject.toml blob")
    try:
        data = tomllib.loads(tree.blob(tree.entries[path][1]).decode("utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise MemoryError(f"pyproject.toml: {exc}") from exc
    forai = (
        data.get("tool", {}).get("forai", {}) if isinstance(data.get("tool", {}), dict) else None
    )
    if not isinstance(forai, dict):
        raise MemoryError("pyproject.toml: expected a [tool.forai] table")
    suffixes = forai.get("code_suffixes")
    if suffixes is None:
        return default
    if not isinstance(suffixes, list) or not all(
        isinstance(suffix, str) and re.fullmatch(r"\.[a-z0-9]+", suffix) for suffix in suffixes
    ):
        raise MemoryError("pyproject.toml: code_suffixes must be a list of lowercase suffixes")
    return frozenset(suffixes)


def _resolve_commit(root: Path, ref: str, *, optional: bool = False) -> str | None:
    return (
        git(root, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}", optional=optional)
        .decode("ascii")
        .strip()
        or None
    )


def _head(root: Path, *, allow_unborn: bool) -> str | None:
    oid = _resolve_commit(root, "HEAD", optional=allow_unborn)
    if oid is not None or not allow_unborn:
        return oid
    ref = git(root, "symbolic-ref", "--quiet", "HEAD").decode("utf-8").strip()
    result = subprocess.run(
        ["git", "-C", str(root), "show-ref", "--verify", "--quiet", ref], check=False
    )
    if result.returncode == 1:
        return None
    return _resolve_commit(root, "HEAD")


def _shallow_boundary(root: Path, ref: str) -> bool:
    if git(root, "rev-parse", "--is-shallow-repository").strip() != b"true":
        return False
    # A missing named ref is not evidence of a boundary. Resolve the anchor, then
    # require a parent promised by a commit that Git explicitly marked shallow.
    step_pattern = r"(?:\^\{commit\}|[~^][0-9]*)"
    expression = re.fullmatch(rf"([^~^]+)((?:{step_pattern})+)", ref)
    if expression is None:
        return False
    oid = _resolve_commit(root, expression[1], optional=True)
    if oid is None:
        return False
    shallow_path = git(root, "rev-parse", "--path-format=absolute", "--git-path", "shallow")
    shallow = set(Path(shallow_path.decode("utf-8").rstrip("\r\n")).read_bytes().splitlines())
    for step in re.findall(step_pattern, expression[2]):
        if step == "^{commit}":
            continue
        # Git encodes these counts as integers; an oversized expression is not a shallow boundary.
        if len(step) > 10:
            return False
        count = int(step[1:] or "1")
        hops, parent = (count, 1) if step[0] == "~" else (int(count > 0), count)
        for _ in range(hops):
            ancestor = _resolve_commit(root, f"{oid}^{parent}", optional=True)
            if ancestor is None:
                headers = git(root, "cat-file", "commit", oid).split(b"\n\n", 1)[0].splitlines()
                return oid.encode("ascii") in shallow and parent <= sum(
                    line.startswith(b"parent ") for line in headers
                )
            oid = ancestor
    return False


def _rename_proposal(
    event: Event, events: list[Event], left: Tree, right: Tree, base: str | None, target: str
) -> tuple[str | None, set[str]]:
    candidates = {event.new}
    old_oid = left.entries[event.old][1]
    competing_old = False
    for other in events:
        if other.old == other.new or other == event:
            continue
        if other.old is not None and left.entries[other.old][1] == old_oid:
            competing_old = True
        if other.new is None:
            continue
        if right.entries[other.new][1] == old_oid or any(
            pair.status.startswith("R") and pair.old == event.old and pair.new == other.new
            for pair in diff_events(left.root, base, target, event.old, other.new)
        ):
            candidates.add(other.new)
    confirmed = event.status == "R100" and len(candidates) == 1 and not competing_old
    return event.new if confirmed else None, candidates


def sources_coverage(root: Path, base: str | None = None) -> dict:
    """Warn about retained source bindings needing review, dropped edges and renames."""
    staged = base is None
    head = _head(root, allow_unborn=staged)
    target = _INDEX if staged else head
    base_oid = head if staged else _resolve_commit(root, base, optional=True)
    shallow = not staged and base_oid is None and _shallow_boundary(root, base)
    if not staged and base_oid is None and not shallow:
        _resolve_commit(root, base)  # Report Git's input error instead of inventing a boundary.
    report = {
        "mode": "sources",
        "comparison": "staged" if staged else "committed_range",
        "base": base_oid,
        "target": target,
        "status": "indeterminate",
        "ok": None,
        "scope": SOURCES_SCOPE,
        "reason": "shallow_boundary" if shallow else None,
        "changed": None,
        "claimed": None,
        "findings": [],
    }
    if shallow:
        return report

    left, right = read_tree(root, base_oid), read_tree(root, target)
    configured_suffixes(right)  # Validate configuration; suffixes never filter explicit sources.
    before, after = bindings(left), bindings(right)
    old_owners, new_owners = defaultdict(set), defaultdict(set)
    for doc, path in before:
        old_owners[path].add(doc)
    for doc, path in after:
        new_owners[path].add(doc)
    events = diff_events(root, base_oid, target)
    dropped = before - after
    findings = defaultdict(set)
    claimed = 0
    for event in events:
        old, new = event.old, event.new
        owners = old_owners[old] | new_owners[new]
        claimed += bool(owners)
        rename = event.status.startswith("R") and bool(old_owners[old])
        if rename:
            confirmed, candidates = _rename_proposal(event, events, left, right, base_oid, target)
        for doc in owners:
            if rename and doc in old_owners[old]:
                if confirmed is not None and (doc, confirmed) in after and (doc, old) not in after:
                    dropped.discard((doc, old))
                elif (doc, old) in after:
                    findings["rename", doc, old, confirmed].update(candidates)
                continue
            if (
                doc in left.documents
                and doc in right.documents
                and left.documents[doc][1] == right.documents[doc][1]
                and ((doc, old) in after or (doc, new) in after)
            ):
                findings["review", doc, old, new]
    for doc, path in dropped:
        findings["unbind", doc, path, None]
    report["findings"] = [
        {"kind": kind, "doc": doc, "old": old, "new": new, "candidates": sorted(candidates)}
        for (kind, doc, old, new), candidates in sorted(
            findings.items(), key=lambda item: tuple(part or "" for part in item[0])
        )
    ]
    report.update(
        status="warn" if findings else "clear",
        ok=not findings,
        changed=len(events),
        claimed=claimed,
    )
    return report

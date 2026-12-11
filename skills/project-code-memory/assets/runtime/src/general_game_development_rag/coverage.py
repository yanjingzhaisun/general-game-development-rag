"""Check code-change coverage using exactly the staged blobs or a commit range."""

from __future__ import annotations

import os
import re
import subprocess
import tomllib
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from contextlib import ExitStack
from dataclasses import dataclass
from functools import cache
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


class SnapshotGit:
    """Local-only plumbing. A single cat-file process serves all OID reads in a report."""

    def __init__(self, root: Path, stack: ExitStack | None = None):
        self.root = root
        self.stack = stack
        self.batch = None
        self.blobs: dict[str, bytes] = {}
        self.env = {
            **os.environ,
            "GIT_NO_LAZY_FETCH": "1",
            "GIT_ALLOW_PROTOCOL": "",  # Defense in depth; disallow all transports.
            "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_OPTIONAL_LOCKS": "0",
        }

    def command(self, *args: str) -> list[str]:
        return ["git", "-C", str(self.root), "-c", "core.fsmonitor=false", *args]

    def run(self, *args: str, missing_ok: bool = False, data: bytes | None = None) -> bytes:
        result = subprocess.run(
            self.command(*args), env=self.env, input=data, capture_output=True, check=False
        )
        if result.returncode and not missing_ok:
            raise MemoryError(result.stderr.decode("utf-8", errors="replace").strip())
        return result.stdout if result.returncode == 0 else b""

    def require_local(self) -> None:
        # Probe the option rather than guessing from a vendor's Git version string.
        if self.run("--no-lazy-fetch", "version", missing_ok=True):
            return
        config = subprocess.run(
            self.command(
                "config",
                "--get-regexp",
                r"^(extensions\.partialclone|remote\..*\.(promisor|partialclonefilter))$",
            ),
            env=self.env,
            capture_output=True,
            check=False,
        )
        if config.returncode == 0:
            raise MemoryError(
                "Partial clone requires Git with --no-lazy-fetch support (Git 2.45+); "
                "cannot guarantee no lazy fetch with this Git."
            )
        if config.returncode != 1:
            raise MemoryError(config.stderr.decode("utf-8", errors="replace").strip())

    def object(self, oid: str, kind: str, *, info: bool = False) -> bytes | int:
        if self.batch is None:
            # --batch-command arrived in Git 2.36; the single-object fallback also
            # supports older complete repositories and standalone tree reads.
            if self.stack is not None:
                help_text = subprocess.run(
                    self.command("cat-file", "-h"), env=self.env, capture_output=True, check=False
                )
                if b"--batch-command" in help_text.stdout + help_text.stderr:
                    self.batch = self.stack.enter_context(
                        subprocess.Popen(
                            self.command("cat-file", "--batch-command"),
                            env=self.env,
                            stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL,
                        )
                    )
            if self.batch is None:
                self.stack = None
                args = ("-s", oid) if info else (kind, oid)
                try:
                    data = self.run("cat-file", *args)
                except MemoryError as exc:
                    raise MemoryError(
                        f"Cannot read Git object {oid} (lazy fetch disabled): {exc}"
                    ) from exc
                return int(data) if info else data
        request = "info" if info else "contents"
        self.batch.stdin.write(f"{request} {oid}\n".encode("ascii"))
        self.batch.stdin.flush()
        header = self.batch.stdout.readline().split()
        if len(header) != 3 or header[0] != oid.encode() or header[1] != kind.encode():
            raise MemoryError(f"Cannot read local Git {kind} {oid} (lazy fetch disabled)")
        size = int(header[2])
        if info:
            return size
        data = self.batch.stdout.read(size)
        if len(data) != size or self.batch.stdout.read(1) != b"\n":
            raise MemoryError(f"Truncated Git object {oid}")
        return data

    def blob(self, oid: str) -> bytes:
        if oid not in self.blobs:
            self.blobs[oid] = self.object(oid, "blob")
        return self.blobs[oid]


@dataclass
class Tree:
    git: SnapshotGit
    entries: dict[str, tuple[str, str]]  # path -> (mode, OID)
    documents: dict[str, tuple[Document, str]]  # stable ID -> (document, blob OID)

    def blob(self, oid: str) -> bytes:
        return self.git.blob(oid)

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


def _tree_entries(read: SnapshotGit, rev: str | None) -> dict[str, tuple[str, str]]:
    entries = {}
    if rev is not None:
        for token in _nul_tokens(read.run("ls-tree", "-r", "-z", rev)):
            metadata, path = token.split("\t", 1)
            mode, _, oid = metadata.split()
            entries[path] = mode, oid
    return entries


def _index_entries(
    read: SnapshotGit, base_oid: str | None, base_entries: dict[str, tuple[str, str]]
) -> dict[str, tuple[str, str]]:
    entries = base_entries.copy()
    # This hash is computed, not written (-w). Git knows the empty tree for either
    # object format, so this also works on an unborn branch.
    base = base_oid or read.run("hash-object", "-t", "tree", "--stdin", data=b"").decode().strip()
    # Raw cached plumbing only reports path/mode/OID changes; it does not compute
    # similarity, invoke filters or inspect worktree attributes. ITA is not staged.
    tokens = iter(
        _nul_tokens(
            read.run(
                "diff-index",
                "--cached",
                "--raw",
                "--no-abbrev",
                "--no-renames",
                "--no-ext-diff",
                "--no-textconv",
                "--ita-invisible-in-index",
                "--ignore-submodules=none",
                "-z",
                base,
                "--",
            )
        )
    )
    for metadata, path in zip(tokens, tokens, strict=True):
        _, mode, _, oid, status = metadata.split()
        if status == "U":
            raise MemoryError(f"Unmerged index path: {path}")
        if mode == "000000":
            entries.pop(path, None)
        else:
            entries[path] = mode, oid
    return entries


def read_tree(
    root: Path,
    rev: str | None,
    *,
    read: SnapshotGit | None = None,
    index_base: tuple[str | None, Tree] | None = None,
) -> Tree:
    """Read path identities and managed documents from an immutable commit or index."""
    if read is None:
        read = SnapshotGit(root)
        read.require_local()
    if rev == _INDEX:
        if index_base is None:
            base = _head(read, allow_unborn=True)
            base_entries = _tree_entries(read, base)
        else:
            base, left = index_base
            base_entries = left.entries
        entries = _index_entries(read, base, base_entries)
    else:
        entries = _tree_entries(read, rev)
    tree = Tree(read, entries, {})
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


def _identity(entry: tuple[str, str]) -> tuple[str, str]:
    mode, oid = entry
    return mode[:3], oid  # Executable-bit changes do not change the object type.


def _spans(blob: bytes) -> Counter[bytes]:
    # Like diffcore, match bytes in newline-delimited spans of up to 64 bytes.
    # Text detection is based solely on blob bytes, never Git attributes.
    if b"\0" not in blob[:8000]:
        blob = blob.replace(b"\r\n", b"\n")
    spans = Counter()
    start = 0
    while start < len(blob):
        limit = min(start + 64, len(blob))
        end = blob.find(b"\n", start, limit)
        end = limit if end == -1 else end + 1
        spans[blob[start:end]] += 1
        start = end
    return spans


def _diff_events(left: Tree, right: Tree) -> tuple[list[Event], dict[str, set[str]]]:
    """Compare path identities and find deterministic exact and similar rename candidates."""
    deleted = left.entries.keys() - right.entries.keys()
    added = right.entries.keys() - left.entries.keys()
    events = [
        Event("M", path, path)
        for path in left.entries.keys() & right.entries.keys()
        if left.entries[path] != right.entries[path]
    ]
    candidates = defaultdict(set)
    if deleted and added:
        read = left.git

        @cache
        def size(oid: str) -> int:
            return read.object(oid, "blob", info=True)

        @cache
        def spans(oid: str) -> Counter[bytes]:
            return _spans(read.object(oid, "blob"))

        @cache
        def similarity(old_oid: str, new_oid: str) -> float:
            shared = spans(old_oid) & spans(new_oid)
            common_bytes = sum(len(span) * count for span, count in shared.items())
            return common_bytes / max(size(old_oid), size(new_oid), 1)

        exact = defaultdict(list)
        fuzzy = []
        compare_regular = any(_identity(left.entries[path])[0] == "100" for path in deleted)
        for path in added:
            kind, oid = _identity(right.entries[path])
            exact[kind, oid].append(path)
            if compare_regular and kind == "100":
                fuzzy.append((size(oid), path, oid))
        fuzzy.sort()
        sizes = [item[0] for item in fuzzy]
        matches = []

        def propose(old: str, new: str, identical: bool, score: float) -> None:
            candidates[old].add(new)
            same_name = old.rsplit("/", 1)[-1] == new.rsplit("/", 1)[-1]
            matches.append((not identical, -score, not same_name, old, new))

        for old in deleted:
            kind, oid = _identity(left.entries[old])
            for new in exact[kind, oid]:
                propose(old, new, True, 1.0)
            if kind != "100" or not fuzzy:
                continue
            n = size(oid)
            start, end = bisect_left(sizes, (n + 1) // 2), bisect_right(sizes, 2 * n)
            for _, new, new_oid in fuzzy[start:end]:
                if oid != new_oid and (score := similarity(oid, new_oid)) >= 0.5:
                    propose(old, new, False, score)
        # Exact OIDs win before content similarity, then prefer matching basenames.
        # Pairing counts a move once, but confidence still considers all candidates.
        for _, _, _, old, new in sorted(matches):
            if old in deleted and new in added:
                events.append(Event("R", old, new))
                deleted.remove(old)
                added.remove(new)
    events.extend(Event("D", path, None) for path in deleted)
    events.extend(Event("A", None, path) for path in added)
    return events, candidates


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


def _resolve_commit(read: SnapshotGit, ref: str, *, optional: bool = False) -> str | None:
    return (
        read.run(
            "rev-parse", "--verify", "--end-of-options", ref + "^{commit}", missing_ok=optional
        )
        .decode("ascii")
        .strip()
        or None
    )


def _head(read: SnapshotGit, *, allow_unborn: bool) -> str | None:
    oid = _resolve_commit(read, "HEAD", optional=allow_unborn)
    if oid is not None or not allow_unborn:
        return oid
    ref = read.run("symbolic-ref", "--quiet", "HEAD").decode("utf-8").strip()
    result = subprocess.run(
        read.command("show-ref", "--verify", "--quiet", ref), env=read.env, check=False
    )
    if result.returncode == 1:
        return None
    return _resolve_commit(read, "HEAD")


def _shallow_boundary(read: SnapshotGit, ref: str) -> bool:
    if read.run("rev-parse", "--is-shallow-repository").strip() != b"true":
        return False
    shallow_path = read.run("rev-parse", "--path-format=absolute", "--git-path", "shallow")
    shallow = set(
        Path(os.fsdecode(shallow_path.rstrip(b"\r\n"))).read_text(encoding="ascii").splitlines()
    )

    def parents(oid: str) -> list[bytes]:
        commit = read.object(oid, "commit")
        headers = commit.split(b"\n\n", 1)[0].splitlines()
        return [line[7:] for line in headers if line.startswith(b"parent ")]

    # A full object ID is evidence only when a shallow header names it as a parent.
    if re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", ref):
        return any(ref.lower().encode("ascii") in parents(oid) for oid in sorted(shallow))

    # A missing named ref is not evidence of a boundary. Resolve the anchor, then
    # require a parent promised by a commit that Git explicitly marked shallow.
    step_pattern = r"(?:\^\{commit\}|[~^][0-9]*)"
    expression = re.fullmatch(rf"([^~^]+)((?:{step_pattern})+)", ref)
    if expression is None:
        return False
    oid = _resolve_commit(read, expression[1], optional=True)
    if oid is None:
        return False
    for step in re.findall(step_pattern, expression[2]):
        if step == "^{commit}":
            continue
        # Git encodes these counts as integers; an oversized expression is not a shallow boundary.
        if len(step) > 10:
            return False
        count = int(step[1:] or "1")
        hops, parent = (count, 1) if step[0] == "~" else (int(count > 0), count)
        for _ in range(hops):
            ancestor = _resolve_commit(read, f"{oid}^{parent}", optional=True)
            if ancestor is None:
                return oid in shallow and parent <= len(parents(oid))
            oid = ancestor
    return False


def sources_coverage(root: Path, base: str | None = None) -> dict:
    """Warn about retained source bindings needing review, dropped edges and renames."""
    with ExitStack() as stack:
        read = SnapshotGit(root, stack)
        top = read.run("rev-parse", "--show-toplevel").rstrip(b"\r\n")
        read.root = Path(os.fsdecode(top))
        read.require_local()
        return _sources_coverage(read, base)


def _sources_coverage(read: SnapshotGit, base: str | None) -> dict:
    staged = base is None
    head = _head(read, allow_unborn=staged)
    target = _INDEX if staged else head
    base_oid = head if staged else _resolve_commit(read, base, optional=True)
    shallow = not staged and base_oid is None and _shallow_boundary(read, base)
    if not staged and base_oid is None and not shallow:
        _resolve_commit(read, base)  # Report Git's input error instead of inventing a boundary.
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

    left = read_tree(read.root, base_oid, read=read)
    right = read_tree(read.root, target, read=read, index_base=(base_oid, left))
    configured_suffixes(right)  # Validate configuration; suffixes never filter explicit sources.
    if not left.documents and not right.documents:
        return {**report, "reason": "no_documents"}
    before, after = bindings(left), bindings(right)
    old_owners, new_owners = defaultdict(set), defaultdict(set)
    for doc, path in before:
        old_owners[path].add(doc)
    for doc, path in after:
        new_owners[path].add(doc)
    events, proposals = _diff_events(left, right)
    deleted = Counter(
        _identity(left.entries[path]) for path in left.entries.keys() - right.entries.keys()
    )
    dropped = before - after
    findings = defaultdict(set)
    claimed = 0
    for event in events:
        old, new = event.old, event.new
        owners = old_owners[old] | new_owners[new]
        claimed += bool(owners)
        rename = event.status == "R" and bool(old_owners[old])
        if rename:
            identity = _identity(left.entries[old])
            identical = identity == _identity(right.entries[new])
            candidates = proposals[old]
            confirmed = new if identical and len(candidates) == deleted[identity] == 1 else None
        for doc in owners:
            unchanged_doc = (
                doc in left.documents
                and doc in right.documents
                and (left.documents[doc][1] == right.documents[doc][1])
            )
            if rename and doc in old_owners[old]:
                if confirmed is not None and (doc, confirmed) in after and (doc, old) not in after:
                    dropped.discard((doc, old))
                elif (doc, old) in after:
                    findings["rename", doc, old, confirmed].update(candidates)
                    if not identical and unchanged_doc:
                        findings["review", doc, old, None]
                continue
            if unchanged_doc and ((doc, old) in after or (doc, new) in after):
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

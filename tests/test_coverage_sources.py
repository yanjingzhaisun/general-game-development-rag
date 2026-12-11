"""Coverage contract exercised with the real CLI and disposable Git repositories."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from general_game_development_rag.coverage import configured_suffixes, read_tree

FIXTURES = Path(__file__).with_name("fixtures")
DOC = "ForAI/owner.md"
SCOPE = (
    "只查两棵 Git 树的精确 sources、文档同改及解绑；不查未声明依赖、未认领新增、"
    "指纹、正文正确性或复核质量；未检查未暂存内容。"
)


def git(root, *args):
    return (
        subprocess.run(
            ["git", "-C", str(root), *args],
            check=True,
            capture_output=True,
            env={
                **os.environ,
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_AUTHOR_DATE": "2000-01-01T00:00:00Z",
                "GIT_COMMITTER_DATE": "2000-01-01T00:00:00Z",
            },
        )
        .stdout.decode("utf-8")
        .strip()
    )


def run(root, *args, exit_code=0):
    result = subprocess.run(
        [sys.executable, "-m", "general_game_development_rag.cli", "--root", str(root), *args],
        capture_output=True,
        check=False,
    )
    assert result.returncode == exit_code, (result.stdout, result.stderr)
    return result


def put(root, path, content):
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8", newline="\n")


def document(source="A.kt", *, body="Owner description.", schema=None):
    schema_line = "" if schema is None else f"memory_schema: {schema}\n"
    source_line = (
        "" if source is None else f"sources:\n - path: {json.dumps(source, ensure_ascii=False)}\n"
    )
    return (
        "---\nid: d\nkeywords_en: [owner]\nkeywords_zh: [认领]\nsummary: Fixture owner.\n"
        f"{schema_line}---\n\n{body}\n\n```rag\nkind: functional\n{source_line}```\n"
    )


def seed(root, source="A.kt", fixture="android-kt"):
    git(root, "init", "--initial-branch=main", "--object-format=sha1", "--template=")
    git(root, "config", "user.name", "ForAI Fixture")
    git(root, "config", "user.email", "fixture@example.test")
    git(root, "config", "core.autocrlf", "false")
    git(root, "config", "core.filemode", "false")
    put(root, source, (FIXTURES / fixture / "source.txt").read_text(encoding="utf-8"))
    put(root, DOC, document(source))
    git(root, "add", ".")
    git(root, "commit", "-m", "fixture baseline")
    return root


@pytest.fixture
def repo(tmp_path):
    return seed(tmp_path)


def sources(root, *args):
    return json.loads(run(root, "coverage", "--mode", "sources", *args).stdout)


def finding(kind, old, new=None, candidates=()):
    return {"kind": kind, "doc": "d", "old": old, "new": new, "candidates": list(candidates)}


def test_tree_input_default_suffixes_and_schema(repo):
    suffixes = configured_suffixes(read_tree(repo, "HEAD"))
    assert len(suffixes) == 21 and {".kt", ".kts", ".py"} <= suffixes
    put(repo, DOC, document(schema=1))
    git(repo, "add", DOC)
    assert sources(repo)["ok"] is True


@pytest.mark.parametrize("schema", ["2", '"1"', "1.0", "true", "null"])
def test_tree_input_unknown_schema_is_rejected(repo, schema):
    put(repo, DOC, document(schema=schema))
    git(repo, "add", DOC)
    result = run(repo, "coverage", "--mode", "sources", exit_code=2)
    assert not result.stdout
    assert "memory_schema must be the integer 1" in json.loads(result.stderr)["error"]


def test_tree_input_config_replacement_never_filters_explicit_sources(repo):
    put(repo, "pyproject.toml", '[tool.forai]\ncode_suffixes = [".xyz"]\n')
    git(repo, "add", "pyproject.toml")
    put(repo, "pyproject.toml", '[tool.forai]\ncode_suffixes = ["INVALID"]\n')
    assert configured_suffixes(read_tree(repo, "INDEX")) == frozenset({".xyz"})
    put(repo, "A.kt", "val versionCode = 37\n")
    git(repo, "add", "A.kt")
    assert sources(repo)["findings"] == [finding("review", "A.kt", "A.kt")]
    git(repo, "add", "pyproject.toml")
    assert (
        "code_suffixes"
        in json.loads(run(repo, "coverage", "--mode", "sources", exit_code=2).stderr)["error"]
    )


def test_tree_input_illegal_paths_and_duplicate_ids(repo):
    put(repo, DOC, document("../outside"))
    git(repo, "add", DOC)
    assert (
        "invalid source path"
        in json.loads(run(repo, "coverage", "--mode", "sources", exit_code=2).stderr)["error"]
    )
    put(repo, DOC, document())
    put(repo, "ForAI/other.md", document())
    git(repo, "add", "ForAI")
    assert (
        "Duplicate document id: d"
        in json.loads(run(repo, "coverage", "--mode", "sources", exit_code=2).stderr)["error"]
    )


def test_sources_join_unclaimed_addition_is_clear(repo):
    put(repo, "X.kt", "val enabled = true\n")
    git(repo, "add", "X.kt")
    assert sources(repo, "--staged") == {
        "mode": "sources",
        "comparison": "staged",
        "base": git(repo, "rev-parse", "HEAD"),
        "target": "INDEX",
        "status": "clear",
        "ok": True,
        "scope": SCOPE,
        "reason": None,
        "changed": 1,
        "claimed": 0,
        "findings": [],
    }


def test_tree_input_sources_join_requires_staged_document_change(repo):
    put(repo, "A.kt", "val versionCode = 37\n")
    git(repo, "add", "A.kt")
    warning = sources(repo)
    assert (warning["changed"], warning["claimed"], warning["status"], warning["ok"]) == (
        1,
        1,
        "warn",
        False,
    )
    assert warning["findings"] == [finding("review", "A.kt", "A.kt")]
    put(repo, DOC, document(body="Any changed text, not necessarily a correct review."))
    assert sources(repo, "--warn-only") == warning
    git(repo, "add", DOC)
    result = sources(repo)
    assert (result["changed"], result["claimed"], result["status"], result["ok"]) == (
        2,
        1,
        "clear",
        True,
    )
    assert result["findings"] == []


@pytest.mark.parametrize("delete_doc", [False, True])
def test_unbind_detects_removed_sources_or_document(repo, delete_doc):
    if delete_doc:
        put(repo, "A.kt", "val versionCode = 37\n")
        git(repo, "add", "A.kt")
        git(repo, "rm", DOC)
    else:
        put(repo, DOC, document(None))
        git(repo, "add", DOC)
    result = sources(repo)
    assert result["ok"] is False
    assert result["claimed"] == int(delete_doc)
    assert result["findings"] == [finding("unbind", "A.kt")]


def test_rename_unique_and_confirmed_follow(repo):
    git(repo, "mv", "A.kt", "B.kt")
    result = sources(repo)
    assert result["changed"] == result["claimed"] == 1
    assert result["findings"] == [finding("rename", "A.kt", "B.kt", ["B.kt"])]
    put(repo, DOC, document("B.kt"))
    git(repo, "add", DOC)
    assert sources(repo)["findings"] == []


def test_rename_multiple_candidates_never_guesses_or_writes(repo):
    git(repo, "mv", "A.kt", "B.kt")
    (repo / "C.kt").write_bytes((repo / "B.kt").read_bytes())
    git(repo, "add", "C.kt")
    index = repo / ".git/index"
    paths = [repo / DOC, repo / "B.kt", repo / "C.kt", index]
    before = [path.read_bytes() for path in paths]
    result = sources(repo)
    after = [path.read_bytes() for path in paths]
    assert before == after
    assert not (repo / "ForAI/rag").exists()
    assert result["changed"] == 2
    assert result["ok"] is False
    assert result["findings"] == [finding("rename", "A.kt", None, ["B.kt", "C.kt"])]


def test_rename_of_document_with_same_blob_is_not_review(tmp_path):
    path = "有 空格.ts"
    repo = seed(tmp_path, path, "mixed-ts")
    git(repo, "mv", DOC, "ForAI/renamed.md")
    put(repo, path, "export const enabled = false;\n")
    git(repo, "add", path)
    assert sources(repo)["findings"] == [finding("review", path, path)]
    text = run(repo, "coverage", "--mode", "sources", "--format", "text").stdout.decode("utf-8")
    status, detail, scope = text.splitlines()
    assert status == f"warn {git(repo, 'rev-parse', 'HEAD')} -> INDEX changed=2 claimed=1"
    assert detail == f'review d: "{path}" -> "{path}"; candidates=[]'
    assert scope == SCOPE


def test_shallow_boundary_and_bad_ref(tmp_path):
    repo = tmp_path / "full"
    repo.mkdir()
    seed(repo)
    put(repo, "A.kt", "val versionCode = 37\n")
    git(repo, "add", "A.kt")
    git(repo, "commit", "-m", "fixture update")
    clone = tmp_path / "shallow"
    git(repo, "clone", "--depth", "1", repo.as_uri(), str(clone))
    assert sources(clone, "--base", "HEAD^") == {
        "mode": "sources",
        "comparison": "committed_range",
        "base": None,
        "target": git(repo, "rev-parse", "HEAD"),
        "status": "indeterminate",
        "ok": None,
        "scope": SCOPE,
        "reason": "shallow_boundary",
        "changed": None,
        "claimed": None,
        "findings": [],
    }
    for root, ref in [(repo, "HEAD^^"), (clone, "TYPO"), (clone, "HEAD^2")]:
        result = run(root, "coverage", "--mode", "sources", "--base", ref, exit_code=2)
        assert not result.stdout and json.loads(result.stderr)["error"]


@pytest.fixture
def golden_repo(tmp_path):
    repo = seed(tmp_path, "a.py", "minimal-py")
    put(repo, "a.py", "VALUE = 2\n")
    git(repo, "add", "a.py")
    git(repo, "commit", "-m", "fixture update")
    return repo


@pytest.mark.parametrize(
    ("kind", "args", "exit_code"),
    [
        ("scan", ["scan"], 0),
        ("records", ["coverage", "--base", "HEAD^"], 1),
        ("sources", ["coverage", "--mode", "sources", "--base", "HEAD^"], 0),
    ],
)
def test_golden(golden_repo, kind, args, exit_code):
    expected = (FIXTURES / "minimal-py" / f"{kind}.json").read_bytes()
    result = run(golden_repo, *args, exit_code=exit_code)
    assert not result.stderr
    assert json.loads(result.stdout) == json.loads(expected)
    if kind == "records":
        assert result.stdout.replace(b"\r\n", b"\n") == expected.replace(b"\r\n", b"\n")
        assert run(golden_repo, *args, "--mode", "records", exit_code=1).stdout == result.stdout
        assert run(golden_repo, *args, "--warn-only").stdout == result.stdout


def commit(root, message):
    git(root, "add", "-A")
    git(root, "commit", "-m", message)


def trace_starts(trace):
    return [
        event["argv"]
        for line in trace.read_text(encoding="utf-8").splitlines()
        if (event := json.loads(line))["event"] == "start"
    ]


def test_staged_ignores_intent_to_add_even_on_unborn_branch(tmp_path):
    git(tmp_path, "init", "--template=")
    put(tmp_path, DOC, document())
    put(tmp_path, "A.kt", "not staged\n")
    git(tmp_path, "add", DOC)
    git(tmp_path, "add", "-N", "A.kt")
    objects = tmp_path / ".git/objects"
    before = sorted(objects.rglob("*"))
    report = sources(tmp_path)
    assert sorted(objects.rglob("*")) == before
    assert (report["status"], report["changed"], report["claimed"]) == ("clear", 1, 0)


def test_hardening_worktree_attributes_cannot_flip_report(tmp_path):
    repo = seed(tmp_path, "A.txt", "minimal-py")
    old = b"alpha statement\nbeta statement\ngamma statement\ndelta statement\n"
    (repo / "A.txt").write_bytes(old)
    put(repo, ".gitattributes", "*.txt -text diff\n")
    commit(repo, "baseline with text comparison")
    git(repo, "mv", "A.txt", "B.txt")
    (repo / "C.txt").write_bytes(old.replace(b"\n", b"\r\n"))
    put(repo, DOC, document("B.txt"))
    commit(repo, "follow exact rename, with a second similar destination")
    before = sources(repo, "--base", "HEAD^")
    assert before["status"] == "warn"
    put(repo, ".gitattributes", "*.txt -text -diff\n")
    assert git(repo, "status", "--porcelain") == "M .gitattributes"
    after = sources(repo, "--base", "HEAD^")
    assert before == after, (before["status"], after["status"])


def test_hardening_promisor_never_fetches_missing_blob(tmp_path, monkeypatch):
    full = tmp_path / "full"
    full.mkdir()
    seed(full)
    put(full, "A.kt", "val versionCode = 37\n")
    commit(full, "fixture update")
    git(full, "config", "uploadpack.allowFilter", "true")
    git(full, "config", "uploadpack.allowAnySHA1InWant", "true")
    clone = tmp_path / "partial"
    git(full, "clone", "--filter=blob:none", "--no-checkout", full.as_uri(), str(clone))
    trace = tmp_path / "promisor-trace.jsonl"
    monkeypatch.setenv("GIT_TRACE2_EVENT", str(trace))
    objects = clone / ".git/objects"

    def snapshot():
        return {
            path.relative_to(objects): path.read_bytes()
            for path in objects.rglob("*")
            if path.is_file()
        }

    before = snapshot()
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "general_game_development_rag.cli",
            "--root",
            str(clone),
            "coverage",
            "--mode",
            "sources",
            "--base",
            "HEAD^",
        ],
        capture_output=True,
        check=False,
    )
    assert snapshot() == before, "sources wrote to the partial clone object database"
    assert not any("fetch" in argv for argv in trace_starts(trace))
    assert result.returncode == 2
    assert "lazy fetch" in json.loads(result.stderr)["error"]


def test_hardening_rename_git_call_budget(repo, tmp_path, monkeypatch):
    names = [f"old-{i}.txt" for i in range(10)]
    edges = "sources:\n" + "".join(f" - path: {name}\n" for name in names)
    put(repo, DOC, document(None).replace("kind: functional\n", "kind: functional\n" + edges))
    for i, path in enumerate(names):
        put(repo, path, f"owned {i}\n" * 10)
    commit(repo, "ten declared sources")
    for i, path in enumerate(names):
        git(repo, "mv", path, f"moved-{i}.txt")
        put(repo, f"unrelated-{i}.txt", f"unrelated {i}\n" * 100)
    git(repo, "add", "-A")
    trace = tmp_path / "budget-trace.jsonl"
    monkeypatch.setenv("GIT_TRACE2_EVENT", str(trace))
    report = sources(repo, "--staged")
    assert (report["changed"], report["claimed"]) == (20, 10)
    assert len(report["findings"]) == 10
    assert all(item["kind"] == "rename" and item["new"] for item in report["findings"])
    calls = trace_starts(trace)
    pairwise = sum(
        "-M50%" in argv and sum(arg.startswith(":(literal)") for arg in argv) == 2 for argv in calls
    )
    print(f"Git invocations: total={len(calls)}, pairwise={pairwise}")
    assert len(calls) <= 3 * len(names)


def test_hardening_subdirectory_and_missing_documents(repo, tmp_path):
    put(repo, "A.kt", "val versionCode = 37\n")
    git(repo, "add", "A.kt")
    nested = repo / "nested"
    nested.mkdir()
    result = subprocess.run(
        [sys.executable, "-m", "general_game_development_rag.cli", "coverage", "--mode", "sources"],
        cwd=nested,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0
    assert json.loads(result.stdout) == sources(repo)
    empty = tmp_path / "no-docs"
    empty.mkdir()
    git(empty, "init", "--template=")
    put(empty, "unclaimed.txt", "A real staged change, but no documents.\n")
    git(empty, "add", "-A")
    report = sources(empty)
    assert (report["status"], report["reason"], report["ok"]) == (
        "indeterminate",
        "no_documents",
        None,
    )


def test_hardening_shallow_missing_parent_by_sha(tmp_path):
    repo = tmp_path / "full"
    repo.mkdir()
    seed(repo)
    parent = git(repo, "rev-parse", "HEAD")
    put(repo, "A.kt", "val versionCode = 37\n")
    commit(repo, "fixture update")
    clone = tmp_path / "shallow"
    git(repo, "clone", "--depth", "1", repo.as_uri(), str(clone))
    assert sources(clone, "--base", parent) == sources(clone, "--base", "HEAD^")
    run(clone, "coverage", "--mode", "sources", "--base", "1" * len(parent), exit_code=2)


def test_hardening_r100_different_oids_is_candidate_and_review(tmp_path):
    repo = seed(tmp_path, "A.txt", "minimal-py")
    put(repo, "A.txt", "alpha\nbeta\ngamma\ndelta\n")
    commit(repo, "fixture baseline with four lines")
    git(repo, "mv", "A.txt", "B.txt")
    put(repo, "B.txt", "delta\ngamma\nbeta\nalpha\n")
    git(repo, "add", "B.txt")
    assert git(repo, "diff", "--cached", "--name-status", "-M50%") == "R100\tA.txt\tB.txt"
    assert git(repo, "rev-parse", "HEAD:A.txt") != git(repo, "rev-parse", ":B.txt")
    assert sources(repo)["findings"] == [
        finding("rename", "A.txt", candidates=["B.txt"]),
        finding("review", "A.txt"),
    ]

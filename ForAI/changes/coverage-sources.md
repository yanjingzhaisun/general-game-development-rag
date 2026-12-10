---
id: coverage-sources
keywords_en: [coverage, sources, review, unbind, rename, shallow, git tree, read-only]
keywords_zh: [覆盖, 复核, 解绑, 改名, 浅克隆, 两棵树, 只读]
summary: 记录 coverage --mode sources 的两树只读复核、解绑与改名提案实现。
---

# coverage sources 复核

新增 `coverage --mode sources`：对两棵 Git 树做只读比对，只回答"某份文档显式声明的来源被改动、而文档本身没同改"。默认 `--mode records` 的既有行为、输出与退出码保持不变；新模式**始终只警**，退出码 0，`--warn-only` 对它等效，只有显式传参时 `records` 才改为退 0。

判定三件事：`review`（来源在差异中、文档内容 blob 未变且认领仍在）、`unbind`（同一次改动里删掉文档或删掉它的 `sources` 条目，源代码是否改动都查）、`rename`（`git diff -M50%` 认定的改名只提案，唯一且确认 R100 才给 `new`，其余保留 `candidates` 交人判断）。改名**不写文件**，不碰正文、索引与哈希；判定歧义时检查全部新增候选，不只看 Git 选中的那个。

浅克隆区分：基线不可达时输出 `status: indeterminate`、`ok: null`、`reason: shallow_boundary` 并退 0，不静默通过；ref 拼错仍退 2。JSON 契约闭合（所有键必有），`scope` 固定写明未检查项，`--format text` 输出同序人读版本。

实现新增 `read_tree`（从 Git 树读文档，不读工作树）、`bindings`（只取显式 `sources`，不取 probe/covers）、`diff_events`（NUL 分隔解析，`:(literal)` 路径防护）、`configured_suffixes`（读目标树 `[tool.forai].code_suffixes`，默认加入 `.kt/.kts`）与 `sources_coverage`。后缀集合只用于新增代码分类与统计，**不筛选 sources**；`records` 仍用原有 19 项后缀，避免悄悄扩大既有阻断面。`documents.py` 新增 `validate_memory_schema`，只在读树路径生效，未知版本拒读；`graph.py` 未改。

验证（Linux、Python 3.12、本机 uv 0.11.16；CI 固定 0.12.23）：`pytest -q tests/test_coverage_sources.py` 19 passed；全量 pytest 预期 128 passed；`ruff check .` 与 `ruff format --check .` 通过；项目 runtime 严格 scan 为 `issues: []`；真实仓库 `coverage --mode sources --base HEAD^` 退 0，报告 17 个变更、10 个认领、1 条复核提醒。已运行 `tools/build_skill_runtime.py` 重生成 bundle 并同步 `ForAI/rag`，三份源码逐字节一致。Windows 未实跑，待 CI 双平台确认。本记录只覆盖机械复核，不声称正文正确性或语义一致性。

```rag
kind: change
covers:
- path: src/general_game_development_rag/coverage.py
  sha256: 89e12b1e95e2a8808f81d6e7f1755bb6aa496bc8fea0f73e3b64bd323dd6bb91
  reason: 新增 read_tree/bindings/diff_events/configured_suffixes/sources_coverage；旧 coverage() 与 records 输出不变。
- path: src/general_game_development_rag/cli.py
  sha256: 87ea45ddea937a0ffadf692547fe0a9fa8f92e32c2fbc3640045d8f2b7db399e
  reason: 新增 --mode/--warn-only/--format 与 render_coverage；records 默认行为与退出码保持原样。
- path: src/general_game_development_rag/documents.py
  sha256: 7a4d9650b9a12c2bee3a94585c315fe4ac85ce764b13d2955e5b2c0dea69d23d
  reason: 新增 validate_memory_schema，缺省按现有格式，未知版本拒读；解析行为不变。
- path: ForAI/rag/src/general_game_development_rag/coverage.py
  sha256: 89e12b1e95e2a8808f81d6e7f1755bb6aa496bc8fea0f73e3b64bd323dd6bb91
  reason: 由构建脚本同步的项目自用副本，与核心源码逐字节一致。
- path: ForAI/rag/src/general_game_development_rag/cli.py
  sha256: 87ea45ddea937a0ffadf692547fe0a9fa8f92e32c2fbc3640045d8f2b7db399e
  reason: 同上，保持自用副本与分发副本一致。
- path: ForAI/rag/src/general_game_development_rag/documents.py
  sha256: 7a4d9650b9a12c2bee3a94585c315fe4ac85ce764b13d2955e5b2c0dea69d23d
  reason: 同上，保持自用副本与分发副本一致。
- path: skills/project-code-memory/assets/runtime/src/general_game_development_rag/coverage.py
  sha256: 89e12b1e95e2a8808f81d6e7f1755bb6aa496bc8fea0f73e3b64bd323dd6bb91
  reason: 由 tools/build_skill_runtime.py 生成的分发快照，供 bootstrap 安装到目标项目。
- path: skills/project-code-memory/assets/runtime/src/general_game_development_rag/cli.py
  sha256: 87ea45ddea937a0ffadf692547fe0a9fa8f92e32c2fbc3640045d8f2b7db399e
  reason: 同上，分发快照与核心源码一致。
- path: skills/project-code-memory/assets/runtime/src/general_game_development_rag/documents.py
  sha256: 7a4d9650b9a12c2bee3a94585c315fe4ac85ce764b13d2955e5b2c0dea69d23d
  reason: 同上，分发快照与核心源码一致。
- path: tests/test_coverage_sources.py
  sha256: 2bc41d76ba2fa28968069700720359fccb380d2b9fe3582cbb76a5f34bba52eb
  reason: 19 项新测试覆盖两树语义、解绑、改名唯一/多候选、浅边界、非法路径与三份黄金快照。
```

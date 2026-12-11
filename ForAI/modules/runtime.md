---
id: runtime-behavior
keywords_en:
- runtime
- CLI
- graph
- coverage
- probe
keywords_zh:
- 运行器
- 命令行
- 图索引
- 覆盖
- 探针
summary: 描述当前 CLI、文档解析、图构建、确定性扫描与 Git 覆盖检查行为。
---

# 当前运行器

`tools/install_project.py` 为 agent 安装项目级 skill 与运行时，预检冲突后复制，保留并追加 AGENTS.md，写入 install.json 来源记录。完整步骤见根目录 install.md。

每个项目复用 skill 初始化独立运行时；运行代码、uv 依赖锁、环境和 SQLite 均位于自己的 ForAI/rag。项目维护使用 `uv run --directory ForAI/rag python manage.py ...`，不依赖分发仓库。

`tools/build_skill_runtime.py` 生成 skill 携带的源码快照；bootstrap 先预检所有目标文件，再复制缺失文件，拒绝覆盖不同的本地版本。JSON 输出固定 UTF-8，避免 Windows 管道乱码。

- `documents.py` 校验紧凑 frontmatter 和一个 rag YAML 正文块，拒绝重复文档 ID、无效字段与越界来源路径。
- `graph.py` 将文档、代码引用、断言、实体与问题投影至 SQLite；原始代码不入库。
- `sync`、`query`、`scan` 每次完整重建当前工作树图；输入无效时保留已有投影。连接显式关闭，支持 Windows 删除缓存后重建。
- `query` 对关键词按子串计分，与配置的 embedding 余弦召回做 RRF 融合，再进行双向有界图扩展；返回来源路径、关系、语义命中和相关问题。没有中文自动分词或自动答案生成。
- `embedding configure/status/doctor` 管理项目本地配置和连接检查。安装与 init 提示用户选择 API 或本地 Ollama；密钥只通过环境变量读取。未配置时明确标记关键词模式，已配置服务失败则报错，`--keyword-only` 显式跳过。
- `sync` 和 `query` 复用未变化的文档向量，按内容和模型配置隔离缓存。`scan` 不请求 embedding。详见 [embedding 实现](embeddings.md)。
- 功能文档无来源产生 unverified_description；无核验哈希或指纹变化产生 needs_review；不存在的文件产生 missing_source。
- 相同类型、主体、属性与 scope 的 active 断言值不一致时产生候选冲突。proposed/superseded 不参与扫描；没有自动单位转换。
- Probe 只接受 capability、language、reader 统一写法；出现 type 字段明确报错并提示 capability: literal with language: python。reader 注册项声明 kind、模块/入口、precision、能力和语言。builtin-python 的 Python AST、可选 tree-sitter TS/JS 与 Kotlin reader、标准库 XML reader 均仅静态读取，不导入执行项目。未安装、未启用、不兼容、冲突或无法判定均产生带 action 的 probe_unresolved；所有成功探针都记录 reader、版本、precision、language、capability 和 dependencies。
- 探针与 functional 声明不同产生 description_drift；与 design 要求不同产生 design_deviation。不会自动改写任何代码、功能说明或设计。
- `coverage --staged` 仅读取暂存区；`--base REF` 读取 REF 到 HEAD 的聚合差异。变更记录必须在相应差异中，覆盖哈希必须匹配代码 blob；删除使用 deleted。这是 `--mode records`（默认）的既有行为。
- `coverage --mode sources` 从 Git 顶层做只读两树复核。来源改动且声明它的文档没同改，报 `review`；删文档或删 `sources` 条目报 `unbind`。`ls-tree` 及 `diff-index --cached --raw --no-renames` 只取路径、模式与 OID（不把 intent-to-add 算作暂存），`cat-file --batch-command` 复用本地对象读取，不读取工作树属性。改名先按类型/OID 查一致项；普通文件再按大小剪枝并缓存 OID 对的字节相似度（文本 CRLF 按内容判定，不依赖 Git 属性）。只有无歧义的相同 OID 才给 `new`；相似但 OID 不同保留 `candidates` 和通常的 `review` 判定。`GIT_NO_LAZY_FETCH=1` 禁止补取对象；部分克隆遇不支持的 Git 或缺少必要本地对象明确报错。
- `sources` 没有受管文档时返回 `indeterminate/no_documents`；浅边界确认不可达的基线（含已知父 SHA）返回 `indeterminate/shallow_boundary`。这两种结果与 `warn` 均退 0，错误 ref 或运行错误仍退 2。`--format text` 输出同序人读版。
- TS/JS literal reader 依赖可选 `readers` extra；无该依赖时不会静默跳过探针。
- Android literal reader：`ts-kotlin` 通过可选 tree-sitter-kotlin grammar 读取 `.kt`/`.kts`，与 TS/JS 共用声明遍历；支持 const val、类型注解及 Gradle KTS DSL 块内的 versionCode/compileSdk 等简单赋值。跳过函数/类声明体，动态值或多重写入仍 unresolved，不执行 Kotlin/Gradle、不推断构建变体。缺失 grammar 依赖使用 install_reader。
- `builtin-xml` 仅用标准库 ElementTree 读取 `.xml` 属性，name 可用局部属性名或文档声明的命名空间前缀。按文档序返回第一个字符串值；evidence 总是记录 matches，多个匹配且值不同才记录 ambiguous: true。找不到属性使用 inspect_code；畸形 XML 使用 inspect_reader，不解析资源引用。Python reader 可通过 reports_evidence 选择接收额外的 evidence 字典，不改变原有返回值契约或其它 reader 的证据形状。
- 未注册的 reader 名使用 inspect_reader，只有已注册但未启用的 reader 使用 enable_reader。所有成功 probe_evidence 的 dependencies 按 reader 声明的依赖包名读取已安装版本元数据；缺失的版本留空，不编造。未预期的 reader 异常统一使用 inspect_reader；静态代码读取错误仍使用 inspect_code。
- CI 的 Ubuntu/Windows 矩阵**钉住 runner 镜像**（`ubuntu-24.04` / `windows-2025`，刻意不用 `-latest`，免得镜像在脚下换代）与 uv 0.12.23；sync 与 run 显式选择 readers extra 并校验锁文件，再运行 Ruff、pytest、项目 runtime 扫描与构建。push 到任意分支与 pull_request 都触发（自有仓库，每次推送都要 CI 反馈）。**dev 分支上 validate 两个矩阵全绿后，promote job 自动把 main 快进到 dev**（ff-only；main 若存在 dev 没有的提交则报错停下，绝不覆盖）。测试通过模拟 tree_sitter 导入失败验证 install_reader，失败 claim 不产生 observed 或成功证据。
- README 命令表由 CLI 的 `build_parser` 生成，CI 验证区块，测试走 README 示例的真实帮助路径。PR 另有非阻塞工作流，以基线 SHA 对合并预览运行 `sources`，在步骤摘要中发布 JSON 并醒目标出 `unbind`；逐边核对 PR 正文中的 `retire`/`replace` 理由格式。
- 实验工具按提交 SHA 的确定性哈希排序，以提交前缀或变更路径分层，产出不含标签的 CSV 工作纸；评分只纳入明确标注且引擎可判的提交，统计任务 FPR/FNR、文档漏报与多报，以及按变更事件加权的声明覆盖率。
- `records` 覆盖检查使用内置代码后缀集合（19 项），不覆盖配置/资源和任意其他语言；`sources` 复核不按后缀过滤，只看文档显式声明的精确路径。两者都不验证正文与变更原因的语义真实性。
- `scan --write-report` 写 ForAI/conflicts/scan.md；report 文档不回流检索。问题 ID 稳定，但处理历史需另存文档。
- CLI 退出码 0 表示成功执行，1 表示变更记录覆盖失败、严格扫描有发现或 doctor 尚无可用配置，2 表示输入/运行错误。

测试覆盖代码权威与设计偏差分离、指纹变化、范围隔离、幂等重建、删除重命名、查询刷新、暂存区隔离、删除提交和解析失败时保留索引。

v0.2 适用于本地单写入者；并行扫描和原子多文件快照尚未协调。文档 SHA-256 是本轮阅读实现和通过测试后的证据记录，不是自动语义证明。

```rag
kind: functional
sources:
- path: skills/project-code-memory/references/document-contract.md
  sha256: 62c4d0cf6072f7ab154a3fc18aa95ad9edd037fb2e232866b1545a1029262c9c
- path: .github/workflows/ci.yml
  sha256: f37f0ddc8e7772e85258111a5b73e864159128fa11c645245110e300227724a4
- path: ForAI/rag/pyproject.toml
  sha256: c929a65ec0f69cd14516073d5be661de0fb7ebf3b6b78dc53666f4885360bc5b
- path: ForAI/rag/uv.lock
  sha256: fd9e7896f95d297b5dab31240ca0893781ca567eac0371bcbd1685d1aef4aebe
- path: ForAI/rag/manage.py
  sha256: b790a235e2feade1e8c2c41a227a5bb6e14241f3cc820359813b16c2d67381bc
- path: ForAI/rag/src/general_game_development_rag/__init__.py
  sha256: c412a5214ed61ea9ef8576d96f532d0b9497050946cb1461b2d9a6baf5048166
- path: ForAI/rag/src/general_game_development_rag/cli.py
  sha256: cf9f8d2af9cc331e02c862574a696f3b716c653c08668ec88af6702e09bafe94
- path: ForAI/rag/src/general_game_development_rag/coverage.py
  sha256: 89245c6ab7de56508971ea1240745f4e6f8c2c1a7fcc0eb0c11984792b578731
- path: ForAI/rag/src/general_game_development_rag/documents.py
  sha256: 7a4d9650b9a12c2bee3a94585c315fe4ac85ce764b13d2955e5b2c0dea69d23d
- path: ForAI/rag/src/general_game_development_rag/embeddings.py
  sha256: 6e168e898536b8d092595e45acc71e11febdce6383c81843bdb1a9413c52bc94
- path: ForAI/rag/src/general_game_development_rag/graph.py
  sha256: 482b45b6696bc72ad08c8008b9eabba9556ca9ab0eaa673bdd7dc15eb5c16b41
- path: ForAI/rag/src/general_game_development_rag/readers.py
  sha256: 3837ecb01aaf766ee9e008c7a824fe26637f5d75127487fb1b5868b0bf768ae3
- path: skills/project-code-memory/assets/runtime/manage.py
  sha256: b790a235e2feade1e8c2c41a227a5bb6e14241f3cc820359813b16c2d67381bc
- path: skills/project-code-memory/assets/runtime/src/general_game_development_rag/__init__.py
  sha256: c412a5214ed61ea9ef8576d96f532d0b9497050946cb1461b2d9a6baf5048166
- path: skills/project-code-memory/assets/runtime/src/general_game_development_rag/cli.py
  sha256: cf9f8d2af9cc331e02c862574a696f3b716c653c08668ec88af6702e09bafe94
- path: skills/project-code-memory/assets/runtime/src/general_game_development_rag/coverage.py
  sha256: 89245c6ab7de56508971ea1240745f4e6f8c2c1a7fcc0eb0c11984792b578731
- path: skills/project-code-memory/assets/runtime/src/general_game_development_rag/documents.py
  sha256: 7a4d9650b9a12c2bee3a94585c315fe4ac85ce764b13d2955e5b2c0dea69d23d
- path: skills/project-code-memory/assets/runtime/src/general_game_development_rag/embeddings.py
  sha256: 6e168e898536b8d092595e45acc71e11febdce6383c81843bdb1a9413c52bc94
- path: skills/project-code-memory/assets/runtime/src/general_game_development_rag/graph.py
  sha256: 482b45b6696bc72ad08c8008b9eabba9556ca9ab0eaa673bdd7dc15eb5c16b41
- path: skills/project-code-memory/assets/runtime/src/general_game_development_rag/readers.py
  sha256: 3837ecb01aaf766ee9e008c7a824fe26637f5d75127487fb1b5868b0bf768ae3
- path: skills/project-code-memory/scripts/bootstrap.py
  sha256: 4fd49e5ff0a052e6bec0fc742794f89e35797e311c37f657e9c5dda3873d3c6a
- path: src/general_game_development_rag/__init__.py
  sha256: c412a5214ed61ea9ef8576d96f532d0b9497050946cb1461b2d9a6baf5048166
- path: src/general_game_development_rag/cli.py
  sha256: cf9f8d2af9cc331e02c862574a696f3b716c653c08668ec88af6702e09bafe94
- path: src/general_game_development_rag/coverage.py
  sha256: 89245c6ab7de56508971ea1240745f4e6f8c2c1a7fcc0eb0c11984792b578731
- path: src/general_game_development_rag/documents.py
  sha256: 7a4d9650b9a12c2bee3a94585c315fe4ac85ce764b13d2955e5b2c0dea69d23d
- path: src/general_game_development_rag/embeddings.py
  sha256: 6e168e898536b8d092595e45acc71e11febdce6383c81843bdb1a9413c52bc94
- path: src/general_game_development_rag/graph.py
  sha256: 482b45b6696bc72ad08c8008b9eabba9556ca9ab0eaa673bdd7dc15eb5c16b41
- path: src/general_game_development_rag/readers.py
  sha256: 3837ecb01aaf766ee9e008c7a824fe26637f5d75127487fb1b5868b0bf768ae3
- path: tests/test_distribution.py
  sha256: 1567e3f9051208fdf69ab11c906b1b94a553a35a3ee6fd90f8868077f89a118c
- path: tests/test_embeddings.py
  sha256: 97838b82938d3b0b27acdea1ee377d008795484b51b998e84cd56f8157211ec6
- path: tests/test_memory.py
  sha256: 657f1e79be60cfffbe0e726b58573ec9f226d49902a40d58999e9b79c787a453
- path: tests/test_coverage_sources.py
  sha256: 5b5a7f988b4919351a95ebf8c4393203edd7bc9a27959835adc04293b43694ec
- path: tools/build_skill_runtime.py
  sha256: 5423ec5e8aa81a3b64e782228d59814539394bd50b9ea1cc2d70110393cb4c05
- path: pyproject.toml
  sha256: 6d74611ea3bc99308bc3fa2e8fbe6cebe41c813ac3e3491d77764ae8d44d0304
- path: uv.lock
  sha256: 3a4119e71bbde93a0fe498be75ac9365231fd3304c73f5c68406b92fdc724aa5
- path: skills/project-code-memory/assets/runtime/pyproject.toml
  sha256: c929a65ec0f69cd14516073d5be661de0fb7ebf3b6b78dc53666f4885360bc5b
- path: tools/install_project.py
  sha256: 5e94a7850f9be964b5ffebc508abc0f289dd3b4f6c3e7f816be477931b38327d
- path: .github/workflows/pr-sources.yml
  sha256: 0dd584a696f1a63a5ae233a4fe563052a63e7f8cb870f4b84b84ded39f56d91d
- path: tools/check_pr_retire.py
  sha256: d095b9a82fe9c543976ff021a03ed8fc6b4fda18c1c3ac02f67fa3ad8a067861
- path: tools/gen_command_table.py
  sha256: 493c9729fac355930244dd40418159d3d4b407c9182dd30fde194dad082c85b8
- path: tools/pick_experiment_sample.py
  sha256: f2b51d2675abed9aa859be37b7d785d52997963422fe4c12e44884c7bfc75958
- path: tools/score_experiment.py
  sha256: e684c1a885b5247ed29fb67607d818269cba2d46b797bfb1605a2a82646572df
- path: tests/test_dev_tools.py
  sha256: f586fcd2cab4b9f4d62573f47fb52170388fbf0f12a5a89e9678d59dcf3054e2
```

脚本与共享工具
==============

本地以 python -m pip install . 安装。统一入口为 qatlib-metadata，
通过 --help 查看参数。其他消费者应复用 MetadataStore，不重复编写 JSON 读写实现。

.. list-table::
   :header-rows: 1
   :widths: 40 60

   * - 入口
     - 职责
   * - qatlib-metadata validate
     - 验证 schema、关联与范围。
   * - qatlib-metadata indexes
     - 从已核验 registry 生成 Paper、Unit 和定理索引。
   * - qatlib-metadata query
     - 查询特定 Paper、Unit 或定理。
   * - qatlib-metadata propose / apply
     - 验证并执行结构化数据提案。
   * - python -m qatlib_metadata.web_reader
     - 生成按归属分组的浏览器阅读索引；--check 拒绝陈旧数据。
   * - scripts/v4/build_theorem_index.py
     - 根据已核验 Lean registry 构建声明索引。
   * - scripts/export_public.py
     - 构造、校验精确的源码与 Metadata 版本配对。
   * - scripts/v4/package_reader_release.py
     - 打包经过验证的阅读发行产物。

scripts/v4 还包括库存、原文、初始数据、收集及最终装配等维护工具。
它们通过显式输入输出路径操作，不隐式发布或修改远端仓库。
公开数据不得包含任务状态、原文下载件或私有来源记录。

.. code-block:: bash

   qatlib-metadata validate --root .
   python -m qatlib_metadata.web_reader --root . --check
   python -m unittest discover -s tests/v4 -p 'test_*.py'
   python -m pip install -r docs/requirements.txt
   sphinx-build -W -b html docs _site

编译声明库存的增量复用
~~~~~~~~~~~~~~~~~~~~~~

Staging 可在实际编译 runner 中直接导出定理库存。首次完整导出；后续可同时提供
`--previous-registry`、`--previous-snapshot` 和 `--previous-manifest-sha256`。
摘要必须来自独立验证的历史 CI 证据，不能取下载文件自己的摘要作为信任依据。
仅源码、三个编译伴随文件、传递 Lake depHash、依赖锁、工具链、导出器代码完全一致时
才复用。历史版本身份字段缺失或输入变化则重新导出；历史 manifest 或 registry 损坏则拒绝。
删除模块不保留。manifest 记录复用、重导模块数和逐模块声明数，
零声明模块也明确计入库存。此过程不替代 Build、Lint 或 Axiom Audit。

增量发版转换
~~~~~~~~~~~~~~

新正式版本须通过增量转换门禁。固定上一个正式 Metadata tag、旧编译
registry 与对应源码检出、候选 registry 与源码检出、完整策展记录提案及共享
模块影响判断。每个新增或变化的共享模块须在 impact JSON 中以模块名为键，
填入 papers（受影响 Paper ID 数组，确无影响可为空）及非空 reason。

授权的 Metadata 工作树中运行以下命令。changes JSON 按稳定 ID 保存完整
Paper、Unit 提案，并可提供 manifest、domains、theorem_notes、references
的完整替换值。先更新新增/变化的真实定理关联再审阅。普通 propose 允许准备
草案；普通 apply 只允许非语义编辑，不能换库 pin。

.. code-block:: bash

   qatlib-metadata transition plan --root . --base-tag v4.0.0 \
     --old-registry old.jsonl --old-code OLD_CODE \
     --candidate-registry candidate.jsonl --candidate-code STAGE_CODE \
     --changes changes.json --shared-impact impact.json --out plan.json

计划明确 affected 和确定性 reused Paper。独立评估者必须核对已固定原件、
实际声明及四维全部等级；等级不变也写明本次判断依据。复审 JSON 按 Paper ID
为键，包含 plan_sha256、source_sha256、dimensions。每个维度含 reason、
source_location 及完整拟定评价记录的规范 JSON SHA-256 assessment_sha256。
本地原件映射以受影响 Paper ID 为键，含 source 实际原件路径和 supplements
路径数组，校验实际字节摘要但不把路径写入回执。语义正确性由独立审阅及
Collector 核定，摘要不代替数学核验。

转换 v2 将全局 manifest 的数学库配对与每篇 Paper 的实际最近审核版本拆开。
仅 affected 论文的 coverage_review.library_commit 绑定本次已审核正式版本；
reused 论文原记录尽量字节不变，审核版本原样保留。manifest 的
coverage_review_bases 由本次可验证复用记录自动导出，不允许手填任意 SHA。
若真实源、依赖和编译工件身份完全相同，仅定理显示/记号有差别，则计划将其
列为 declaration_delta.rendered_only，更新定理索引但不重复做论文语义评级；
任何实际声明库存、源码或编译身份变化仍进入适用审查。旧 v1 回执仍可验证与重算。

.. code-block:: bash

   qatlib-metadata transition check --root . --base-tag v4.0.0 \
     --old-registry old.jsonl --old-code OLD_CODE \
     --candidate-registry candidate.jsonl --candidate-code STAGE_CODE \
     --changes changes.json --shared-impact impact.json \
     --plan plan.json --reviews reviews.json --sources sources.json \
     --out checked.json

正式 transition apply 必须使用新回执路径，并提供实际 Public main 的
--final-registry 与 --final-code；写入前回读官方 Public Git 远端确认 SHA。
Public 实际落地前只允许 transition check。候选完整树、编译
registry、工具链及模块依赖身份必须严格一致。写入器校验独立暂存树并生成
定理与阅读索引，将回执摘要绑定至新 manifest，并保留前一树本地备份。

新正式版导出必须提供 scripts/export_public.py --help 所列全部
--transition-* 证据。导出器从旧正式记录、实际原件以及旧、候选、实际
Public 三份固定 registry 独立重算计划与回执。初版 v4 的唯一历史精确配对
可以回放；历史队列 finalize 仅用于迁移回放，不能作为新正式发版门禁。

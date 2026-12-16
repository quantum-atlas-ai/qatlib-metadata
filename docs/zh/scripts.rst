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
   * - qatlib-metadata transition
     - 确定受影响论文，核验独立复审和发布配对，写入经验证的数据。
   * - python -m qatlib_metadata.web_reader
     - 生成按归属分组的浏览器阅读索引；--check 拒绝陈旧数据。
   * - scripts/v4/build_theorem_index.py
     - 根据已核验 Lean registry 构建声明索引。
   * - scripts/export_public.py
     - 构造、校验精确的源码与 Metadata 版本配对。
   * - scripts/v4/package_reader_release.py
     - 打包经过验证的阅读发行产物。

用 ``MetadataStore`` 的 ``papers_index()`` 和 ``paper(id)`` 读取固定版本的论文及四维记录。
``scripts/v4`` 中的原文、任务和收集工具按指定路径处理材料。填写任务只补指定缺项，
保留锁定字段。公开数据不得包含任务状态、原文下载件或私有来源记录。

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
才复用。身份字段缺失或输入变化则重新导出。前次 manifest 或 registry 损坏则拒绝。
删除模块不保留。manifest 记录复用、重导模块数和逐模块声明数，
零声明模块也明确计入库存。此过程不替代 Build、Lint 或 Axiom Audit。

增量发版转换
~~~~~~~~~~~~~~

新正式版本须通过增量转换门禁。将 ``BASE_TAG`` 设为上一正式 Metadata tag，固定该版本的编译
registry 与对应源码检出、候选 registry 与源码检出、完整策展记录提案及共享
模块影响判断。每个新增或变化的共享模块须在 impact JSON 中以模块名为键，
填入 papers（受影响 Paper ID 数组，确无影响可为空）及非空 reason。

授权的 Metadata 工作树中运行以下命令。changes JSON 按稳定 ID 保存完整
Paper、Unit 提案，并可提供 manifest、domains、theorem_notes、references
的完整替换值。先更新新增或变化的真实定理关联再审阅。用 ``propose`` 准备草案。
普通 ``apply`` 不能更改库版本、评分或审核记录。对已绑定转换回执的发行数据，
任何编辑都必须经过新的转换核验。

.. code-block:: bash

   qatlib-metadata transition plan --root . --base-tag "$BASE_TAG" \
     --old-registry old.jsonl --old-code OLD_CODE \
     --candidate-registry candidate.jsonl --candidate-code STAGE_CODE \
     --changes changes.json --shared-impact impact.json --out plan.json

计划列出受影响的 ``affected`` 和可复用的 ``reused`` 论文。只改 ``coverage_claims``
也会触发 ``coverage_change``，包括等级不变而只改边界或证据。
独立评估者按 :doc:`design` 的四维判据，逐篇核对固定原件及实际声明，四维都要给出依据。
复审和本地原件映射中的 Paper ID 集合都必须恰好等于 ``affected``。

* ``reviews.json`` 每篇含 ``plan_sha256``、``source_sha256`` 和 ``dimensions``。
  每维含 ``reason``、``source_location`` 及该维完整拟定记录的规范 JSON 摘要
  ``assessment_sha256``。
* ``sources.json`` 每篇含原件路径 ``source`` 和补充材料路径数组 ``supplements``。
  工具核对实际文件的字节摘要，回执不记录本地路径。数学对应关系由审阅者判断。

受影响论文的 ``coverage_review.library_commit`` 在核验时指向受测候选，正式写入时
绑定通过配对核验的正式提交。复用论文必须保留原评分和审核记录。转换工具从这些记录
推导 ``manifest.coverage_review_bases``，不能手填任意 SHA。
若源码、依赖和编译工件身份完全相同，仅定理显示或记号有差别，计划将其列为
``declaration_delta.rendered_only``，只更新索引。实际声明库存、源码或编译身份变化
仍进入适用审查。

.. code-block:: bash

   qatlib-metadata transition check --root . --base-tag "$BASE_TAG" \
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

新正式版导出必须提供 ``scripts/export_public.py --help`` 所列全部
``--transition-*`` 证据。导出器根据前一正式版本、实际原件以及前一版、候选版、
最终 Public 版的三份固定 registry 独立重算计划与回执。
``finalize`` 仅用于复现队列结果，不能授权发布。

复现模块迁移
------------

使用包含新 Lean 源码和导入对照表的检出。输出应为两个仓库之外的新目录。

.. code-block:: bash

   python -m qatlib_metadata.relocation --root . --checkout "$LEAN_TREE" --output "$OUT"

程序核对所有共享模块、Unit 归属和导入对照表，在独立目录重建论文证据、
Unit、定理分片及阅读索引。生成的 ``changes.json`` 可供转换规划使用。
默认根据已配对库存计算预期绑定。增加 ``--registry "$COMPILED_JSONL"``
可用新源码的已核验编译导出逐条比对。候选中没有发行清单，不能用它改锁、
发布或替代正式转换检查。

移动模块后复核记号
------------------

Lean 在每批模块组成的环境里打印类型。同批中其他模块的导入可能引入复酉群的简写。
目录顺序改变后，即使编译命题相同，打印出来的陈述也可能变化。

迁移时先用配对目录和候选源码清单生成分批表。输出路径应当尚不存在。

.. code-block:: bash

   python -m qatlib_metadata.render_plan --root . --modules "$MODULES" --out "$BATCHES" --batch-size 64

在完整声明导出命令上增加 ``--render-batches "$BATCHES" --batch-size 64``。
工具按原目录中酉群记号的写法分组。表里只允许文件路径，必须恰好覆盖全部准入源码，
不得重复，也不能传入额外模块或陈述文本。导出器从迁移后的实际编译产物重新读取每条声明，
在清单中记录分批摘要和批数。使用此选项时不能复用上一版登记表，分批表应与导出回执一起保存。

此方法无法保证所有记号都得到相同的打印结果。尚有陈述差异时，迁移检查仍会失败。
判断命题是否改变时应另行比较编译后的类型。

仅调整共享模块路径的版本转换
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

在 v2 的 ``transition plan``、``transition check`` 和 ``transition apply``
中可增加 ``--relocation 文件``。正式导出用 ``--transition-relocation 文件``。
该文件仅在本机使用。首轮核验需提供两个指向完整编译库目录的绝对路径。

.. code-block:: json

   {
     "old_artifacts": "/build/old/lib/lean",
     "candidate_artifacts": "/build/new/lib/lean"
   }

每个目录中都要有与声明清单摘要吻合的三个 ``.olean`` 层。工具从两份受检清单和
源码树重新核对路径双射、导入次序与修饰符、聚合入口、依赖锁、编译选项、
声明归属和类型。每个叶模块的导入名以外的字节必须一致。此模式只允许额外登记软件包
版本和一个独立的缓存客户端。模块拆分或证明修改须按普通流程分析。

工具使用当前工具链执行包内的 Lean 比较器，逐个核验模块。比较失败时不生成迁移回执。
请在可以运行固定版本 Lean 的环境中执行。计划保留全部实际变动、编译检查摘要与
每个共享模块的影响判断。每条纯路径变化的 Paper 单列在 ``relocated`` 中并记录
新旧摘要。映射证据必须仍属于同一声明。原样保留的记录列在 ``reused`` 中。两类记录
沿用最近一次真实复审的版本。改变引用关系、勘误内容、评分、结论或证据的 Paper 以及
明确列为受影响的 Paper，仍须提供原件及逐维复审。未提供此选项时继续使用常规影响分析。

重放仅适用于已完整核销且已在受审工具源码中固定 SHA-256 的运行记录。
本地选项文件写为 ``{"comparison": "/build/evidence/comparison.json"}``。
工具对照两份受检清单逐项复核源码摘要、三层编译产物摘要、工具链版本、依赖身份、
聚合入口、比较器摘要、移位表、分批参数及所有原始输出行。未登记、改动或缺失的
记录均会被拒绝。提议方不能通过参数授信。可随时用前述两个目录重新运行完整比较。

比较器核对三层的编译导入、常量类别、类型与定义体。定理检查签名及属性，
证明有效性仍须通过正常内核检查。语义扩展按种类核对条目数，单列生成代码的差异。
这一判据仅适用于保留正文的模块迁移。

``--root`` 使用配对标签的干净检出。检查器逐个绑定该版本和受检工具所带的 v4
模式文件。写入器只在隔离候选中安装新版模式，随后运行完整校验。正式导出还会重核
候选中每份模式文件的摘要。旧标签、原始数据和未改变的历史评审均可按原样复现。

核验领域仓移交
--------------------------

先在本机检出每个接收仓的发行标签。把以下本地文件同时传给
``transition plan``、``check`` 和 ``apply`` 的 ``--relocation`` 参数，
导出时传给 ``--transition-relocation``。各仓目录使用仓名。

.. code-block:: json

   {"kind": "domain_transfer", "root": "/path/to/domain/checkouts"}

转换要求主库只移除已移交的模块，逐个比对保留模块的源码、依赖与编译身份。
保留论文只可更新指向接收仓的文献链接，原文、覆盖评价、勘误均不得变更。
核验先在副本中进行，正式写入时保留上一个版本的备份。

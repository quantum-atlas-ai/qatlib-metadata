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

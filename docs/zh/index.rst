概览
====

Qatlib Metadata 是 Qatlib（https://github.com/quantum-atlas-ai/qatlib）
独立的结构化研究索引。它记录形式化成果对应的数学含义及来源，不引入额外公理或证明产物。

可复现读取应使用仓库的发行 tag，而不是移动的分支。发行配对回执将 Metadata tag
与精确 Qatlib 源码版本关联。候选版本以预发行标识区分，不冒充已经部署的正式配对。

.. code-block:: bash

   git clone https://github.com/quantum-atlas-ai/qatlib-metadata.git
   cd qatlib-metadata
   git tag --list
   python -m pip install .
   qatlib-metadata --help

详见中文导航的数据设计及共享工具。

浏览主库与领域研究
----------------------------

`模块树 <https://quantum-atlas-ai.github.io/qatlib/units.html>`_ 按层级、主题与单元展示主库。
`论文库 <https://quantum-atlas-ai.github.io/qatlib/papers.html>`_ 读取各领域仓独立发布的标签。
每条成果由仓库、版本及论文编号共同定位。打开论文可以查看原文主张、证明边界和勘误。
主库与 Metadata 同号发布，各领域仓保留自己的 Qatlib 依赖锁。

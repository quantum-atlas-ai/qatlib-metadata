Metadata 设计
=============

数据权威与版本
--------------

Metadata 是描述性研究记录的唯一权威。Qatlib 的 Lean 内核及构建、审计门禁仍是形式化
证明正确性的权威。每个正式数据 tag 对应精确的 Qatlib 版本；manifest 固定库版本及
工具链，发行配对回执记录 Metadata 版本、源码版本和文件摘要。
消费者应解析并固定 tag、验证配对，不以移动分支上的数据替代。

仓库布局
--------

.. code-block:: text

   metadata/
     manifest.json
     papers.json
     papers/<PaperID>.json
     units.json
     units/<Level>/<UnitID>.json
     domains.json
     theorems.json
     theorems/<shard>.json
     theorem_notes.json
     references.bib
     reader/
       catalog.json
       papers/<PaperID>.json
       units/<UnitID>.json
     schemas/v4/

每篇 Paper 为一个独立 JSON；自动生成的论文索引不嵌入 Unit 或定理声明。Unit 记录
可复用模块的归属，并可关联论文。定理索引以实际可公开 import 的 Lean 全限定名称
（FQN）为键，保留精确声明和文件路径。书目文件存放 Metadata 侧增量书目；
已公开书目也随 Qatlib 源码发版。

Paper 与定理语义
----------------

Paper 记录包含书目信息、固定原文及 SHA-256、摘要、claim、supplemental result、
定理绑定、覆盖评价、关联和勘误。Claim 使用 c001 等稳定键；补充成果使用 s001
等键，表示不能归于原文 claim 的形式化成果。一条定理可以回应多个 claim，
一个 claim 也可以由多条定理支持。不能为了填补缺口虚构声明。

定理条目保存实际编译出的 Lean statement、自然语言 Note 及其来源（源码 docstring
或策展描述）、模块和源文件，以及 Paper/Claim 或 Supplemental Result 的直接关系。
未关联论文的可公开定理仍纳入索引。评级仅针对整篇论文，在数学、渐近、线路与资源
四维按 A/B/C/D（含适用修饰等级或 N/A）评价覆盖，不是证明验证评分。

勘误传播边必须指向当前有效的 Paper ID 或 Claim：推荐 Paper:c001，兼容既有
Paper.c001；裸 c001 仅指当前论文。校验器拒绝悬空传播边及并非实际定理的
Lean evidence。旧版校准、Zoo 与内部审计记录不属于 v4 活跃数据。

.. code-block:: json

   {
     "fqn": "Qatlib.Example.result",
     "claims": ["c001"]
   }

示例仅展示关联结构，并非实际公开声明；规范以 metadata/schemas/v4 中的 JSON schema 为准。

阅读与发版
----------

浏览器从已解析 tag 的固定 GitHub Raw Content 读取 Paper/Unit JSON，以及
reader/ 下按归属划分的定理阅读索引。阅读索引为根据真实 FQN 索引确定性生成并
校验的投影，不是另一套数据权威。Qatlib 静态站点不嵌入全量数据，也不生成 DocGen API。
定理源码链接指向精确的 Lean 源码版本。

发布前重新生成索引，验证原文和引用完整性，核对编译声明库存，重验所有阅读投影并
生成发行回执。无原件的明确排除项不计入完成。历史任务、归档和规划数据不进入公开仓。

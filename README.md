<div align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="./.github/assets/qatlib-metadata-wordmark-dark.svg" />
  <img src="./.github/assets/qatlib-metadata-wordmark.svg" alt="Qatlib Metadata" width="480" />
</picture>

**Qatlib 的结构化数学研究索引**

[English](README.en.md) · [设计与工具文档](https://quantum-atlas-ai.github.io/qatlib-metadata/) · [Qatlib](https://github.com/quantum-atlas-ai/qatlib)

[![License](https://img.shields.io/badge/license-Apache--2.0-08796b.svg)](LICENSE)
[![Metadata](https://img.shields.io/badge/metadata-v4-08796b.svg)](metadata/schemas/v4)
</div>

## 项目

独立的数据权威，连接论文原文数学声明、可复用 Lean 定理及整篇论文的覆盖情况。证明正确性由 Qatlib 的 Lean 内核及审计验证；Metadata 记录数学含义、声明对应与研究范围。

- **Paper**：一篇论文一个 JSON，包含 Claim、Supplemental Result、勘误、定理绑定和论文级四维评价。
- **Unit**：可复用数学模块的语义归属与关系。
- **Definition** 覆盖定义、类型与表示。见[编译声明索引](OBJECTS.md)，可按对象查询真实模块、类型和引用关系。
- **Theorem**：真实公开 FQN、精确 Lean statement、自然语言 Note 及原文关联。

## 检索与领域论文

在[模块树](https://quantum-atlas-ai.github.io/qatlib/units.html)展开基础层或概念层，经主题、单元和模块查找 Lean 声明。也可以直接输入完整定理名。主库 Metadata 的每次正式发行都与一个数学提交配对。

[论文库](https://quantum-atlas-ai.github.io/qatlib/papers.html)同时索引领域定理库各自发布的 Metadata v4。每个领域独立计数，核对记录时请同时保存仓名、版本标签、提交和 Paper ID。理论错误和反例写入论文所属仓的 `metadata/papers/<PaperId>.json` 中的 `errata`，以原文定位、受影响的主张和核查依据为准。可从[勘误页](https://quantum-atlas-ai.github.io/qatlib/papers.html?tab=errata)查看。

### 查找已移交的论文

打开 [论文库](https://quantum-atlas-ai.github.io/qatlib/papers.html) 搜索旧编号或题名。也可以从 [manifest.json](metadata/manifest.json) 的 `domain_transfers` 读取接收仓、固定标签、精确提交和现用编号。接收仓的 `workflow/qatlib-transfer/manifest.json` 提供逐项映射。已有证明需要的兼容导入仍在主库。文献互引通过 Metadata 表达，领域仓无需互相导入。

在本仓看不到证明时，可以按证据链接查看持有仓的声明和原始评级。一个维度在当前仓没有绑定证明，只能说明本地覆盖有限。判断原文是否有误，应查阅带定位和核查依据的勘误记录。

## 配对版本

新的数学快照和 Metadata 使用相同的 `vYYYY.M.N` 标签。`N` 是 UTC 当月从 1 开始的发布序号，Python 包版本去掉开头的 `v`。数据格式继续使用 schema v4。历史配对保留原标签，例如 Qatlib `v2026.12.9` 对应 Metadata `v4.0.6`。

每次主库正式数学发布后，以实际公开提交执行一次 Metadata 迁移，重新导出绑定、校验覆盖范围并生成索引。开发候选不改写历史配对。受测的公开提交应与 `metadata/manifest.json` 对应，`qatlib-<完整公开提交 SHA>` 与同号 Metadata 发行标签必须解析到相同提交。

在两份本地检出都包含相应标签时，核对新版本的发行号、工具链、清单和标签。

```sh
python3 scripts/v4/check_version_pair.py --library ../qatlib --phase published
```

`candidate` 阶段仅比较版本号，`paired` 还核对已提交的清单，`published` 最后核对本地标签。这个检查独立于完整登记库、发布回执和缓存签名的验证。

## 使用

以 [Releases](https://github.com/quantum-atlas-ai/qatlib-metadata/releases) 中的 tag 固定数据版本。正式配对由 manifest 与发行回执确认，不依赖移动分支。

    git clone https://github.com/quantum-atlas-ai/qatlib-metadata.git
    cd qatlib-metadata
    git tag --list
    python -m pip install .
    qatlib-metadata --help

- [数据设计](docs/zh/design.rst)
- [脚本与共享工具](docs/zh/scripts.rst)
- [规范 Schema](metadata/schemas/v4)

## 许可

原创工具与 Metadata 使用 Apache-2.0。引用文献保留各自许可；本仓不分发原文 PDF 或内部任务数据。

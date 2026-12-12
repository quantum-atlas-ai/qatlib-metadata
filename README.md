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
- **Theorem**：真实公开 FQN、精确 Lean statement、自然语言 Note 及原文关联。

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

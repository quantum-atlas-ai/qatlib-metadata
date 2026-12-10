<div align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="./.github/assets/qatlib-metadata-wordmark-dark.svg" />
  <img src="./.github/assets/qatlib-metadata-wordmark.svg" alt="Qatlib Metadata" width="480" />
</picture>

**The structured research index of Qatlib**

[中文](README.md) · [Design & tooling](https://quantum-atlas-ai.github.io/qatlib-metadata/) · [Qatlib](https://github.com/quantum-atlas-ai/qatlib)

[![License](https://img.shields.io/badge/license-Apache--2.0-08796b.svg)](LICENSE)
[![Metadata](https://img.shields.io/badge/metadata-v4-08796b.svg)](metadata/schemas/v4)
</div>

## Project

An independent data authority connecting source mathematical claims, reusable Lean theorems, and paper-level coverage. Proof correctness is checked by Qatlib's Lean kernel and audit; Metadata describes meaning, relationships, and scope.

- **Paper**: one JSON record per paper, with claims, supplemental results, errata, theorem bindings and four-dimensional coverage.
- **Unit**: semantic ownership and relationships of reusable modules.
- **Theorem**: public FQN, exact Lean statement, natural-language Note and source relationships.

## Use

Choose a tag from [Releases](https://github.com/quantum-atlas-ai/qatlib-metadata/releases). Formal pairings are identified by the manifest and release receipt, not by a moving branch.

    git clone https://github.com/quantum-atlas-ai/qatlib-metadata.git
    cd qatlib-metadata
    git tag --list
    python -m pip install .
    qatlib-metadata --help

- [Data design](docs/en/design.rst)
- [Scripts and shared package](docs/en/scripts.rst)
- [Normative schemas](metadata/schemas/v4)

## License

Original tooling and Metadata are released under Apache-2.0. Referenced publications retain their own rights; this repository does not redistribute source PDFs or internal task data.

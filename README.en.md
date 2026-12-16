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
- **Definition** covers public definitions and types. The [compiled object index](OBJECTS.md) lists their modules, types and direct references.
- **Theorem**: public FQN, exact Lean statement, natural-language Note and source relationships.

## Browsing modules and papers

Open the [module tree](https://quantum-atlas-ai.github.io/qatlib/en/units.html) and expand a layer, topic, unit and module to locate a Lean declaration. You can also search by its fully qualified name. Each release of the core catalogue pairs with one mathematical revision.

The [paper library](https://quantum-atlas-ai.github.io/qatlib/en/papers.html) also indexes Metadata v4 from independently versioned domain libraries. Identify a record by repository, release tag, commit and Paper ID. Record source errors and counterexamples under `errata` in the owning repository’s `metadata/papers/<PaperId>.json`. Include the source location, affected claims and evidence. The [findings page](https://quantum-atlas-ai.github.io/qatlib/en/papers.html?tab=errata) links back to each record.

### Finding a transferred paper

Search the [paper library](https://quantum-atlas-ai.github.io/qatlib/en/papers.html) by title or previous ID. The `domain_transfers` section of [manifest.json](metadata/manifest.json) pins the receiving repository, tag, commit and current ID. The receiving library publishes the item maps in `workflow/qatlib-transfer/manifest.json`. Existing proofs can still use the retained compatibility imports. Bibliographic links do not create package dependencies.

If evidence lives in another repository, follow its declaration links and the original coverage review. Local coverage describes what the current library proves. A claim of error in the paper requires a separate finding with a source location and supporting evidence.

## Paired versions

New Qatlib mathematical snapshots and Metadata releases use matching `vYYYY.M.N` tags. The monthly counter starts at one and follows UTC. The Python package version drops the leading `v`. The data schema remains v4. Earlier pairs keep their original tags, including Qatlib `v2026.12.9` with Metadata `v4.0.6`.

For each mathematical release, migrate Metadata once against the actual public commit. Rebuild the declaration bindings, verify coverage and regenerate indexes. Development candidates leave historical pairs intact. The commit in `metadata/manifest.json` must match the public source. The Metadata tags `qatlib-<full public commit SHA>` and `vYYYY.M.N` must point to the same Metadata commit.

Check a new pair in local checkouts with both sets of tags.

```sh
python3 scripts/v4/check_version_pair.py --library ../qatlib --phase published
```

The `candidate` phase compares version numbers. The `paired` phase also checks the committed manifest and toolchain. The default `published` phase additionally checks local tags. Run the full registry, publication receipt and cache signature checks separately.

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

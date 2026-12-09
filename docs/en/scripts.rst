Scripts and shared package
==========================

Install the package locally with python -m pip install .
The unified CLI is qatlib-metadata; --help exposes exact command options.
Shared consumers should use MetadataStore rather than introducing their own JSON writers.

.. list-table::
   :header-rows: 1
   :widths: 40 60

   * - Entry point
     - Purpose
   * - qatlib-metadata validate
     - Validate schemas, links and scope.
   * - qatlib-metadata indexes
     - Regenerate Paper, Unit and theorem indexes from a verified registry.
   * - qatlib-metadata query
     - Inspect an exact Paper, Unit or theorem.
   * - qatlib-metadata propose / apply
     - Validate and apply structured data proposals.
   * - python -m qatlib_metadata.web_reader
     - Generate owner-scoped browser projections; --check rejects stale files.
   * - scripts/v4/build_theorem_index.py
     - Build a declaration index from the verified Lean registry.
   * - scripts/export_public.py
     - Construct and verify an exact public code/Metadata pairing.
   * - scripts/v4/package_reader_release.py
     - Package a verified reader release for reproducible consumption.

Additional inventory, sources, seed, collection and finalization tools in
scripts/v4 support maintainers. They operate on explicit input/output
paths and do not publish or modify remote repositories implicitly.
The generated public data must not include task state, raw paper downloads,
or private provenance.

.. code-block:: bash

   qatlib-metadata validate --root .
   python -m qatlib_metadata.web_reader --root . --check
   python -m unittest discover -s tests/v4 -p 'test_*.py'
   python -m pip install -r docs/requirements.txt
   sphinx-build -W -b html docs _site

Compiled registry reuse
~~~~~~~~~~~~~~~~~~~~~~~

Staging can export the current compiled declaration inventory directly on its
build runner. The first export is complete. Subsequent exports may provide
`--previous-registry`, `--previous-snapshot` and
`--previous-manifest-sha256` together. The digest must originate from
independently verified prior CI evidence, not the downloaded manifest itself.
Reuse is restricted to exactly matching source bytes, all three compiled
companions, transitive Lake depHash, dependency lock, toolchain and exporter
drivers. Missing legacy identity or changed inputs cause re-export; a damaged
prior manifest or registry is rejected. Removed modules are never retained.
The manifest records separate reused and exported module counts and per-module
declaration counts. An unchanged module with zero declarations is still
accounted for. This does not replace Build, Lint or Axiom Audit.

Incremental release transitions
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A formal new version must pass the transition gate. The previous released
Metadata tag, old verified compiled registry and checkout, candidate verified
registry and checkout, proposed curated changes, and shared-module impact
decisions are fixed inputs. For every changed shared module, the impact JSON
contains an entry keyed by module name with a papers array of affected stable
Paper IDs (possibly empty if justified) and a nonempty reason.

Use the following commands in an authorized Metadata worktree. The changes
JSON maps Paper and Unit IDs to complete proposed records; optional manifest,
domains, theorem_notes and references replace those curated inputs. Include
new and changed bindings before review. Ordinary propose prepares drafts;
ordinary apply permits only non-semantic editorial changes, not a library
pin change.

.. code-block:: bash

   qatlib-metadata transition plan --root . --base-tag v4.0.0 \
     --old-registry old.jsonl --old-code OLD_CODE \
     --candidate-registry candidate.jsonl --candidate-code STAGE_CODE \
     --changes changes.json --shared-impact impact.json --out plan.json

The plan identifies affected and deterministically reusable papers. An independent
reviewer evaluates all four dimensions for each affected Paper against the
fixed source, with a rationale even when a grade remains unchanged. The review
JSON is keyed by Paper ID, with plan_sha256, source_sha256 and dimensions.
Each dimension contains reason, source_location and assessment_sha256 (the
canonical JSON digest of the complete proposed assessment). A private
source-artifact map is keyed by affected Paper ID, with source (actual local
file) and supplements (array of actual local files). The paths are never
included in the receipt. The collector checks the actual review's semantic
validity; a digest is not a proof of mathematical fidelity.

Transition v2 separates the release-wide library pairing from each Paper's
last actual semantic review. Only affected papers are pinned to the newly
reviewed final commit. Reused papers retain their existing record and
review revision; unchanged files remain byte-identical. The checked transition
derives manifest.coverage_review_bases, rather than accepting manually supplied
historical SHAs. With identical source, locked dependencies and compiled
artifact identity, a presentation-only statement change is listed under
declaration_delta.rendered_only: the index can change without regrading papers.
Actual declaration inventory, source or compiled identity changes still trigger
review. Existing v1 receipts remain verifiable and recomputable.

.. code-block:: bash

   qatlib-metadata transition check --root . --base-tag v4.0.0 \
     --old-registry old.jsonl --old-code OLD_CODE \
     --candidate-registry candidate.jsonl --candidate-code STAGE_CODE \
     --changes changes.json --shared-impact impact.json \
     --plan plan.json --reviews reviews.json --sources sources.json \
     --out checked.json

Production transition apply requires a new receipt path plus both
--final-registry and --final-code for the actual Public main, verified
against the canonical public Git remote immediately before writing.
Before the Public commit exists, use transition check only.
The candidate tree, compiled registry, toolchain and module dependency
identity must match exactly. The writer validates the staged tree, produces
the theorem and reader indexes, and binds the receipt digest to the manifest.
The previous tree is retained as a local backup.

Formal export requires every --transition-* option listed by
scripts/export_public.py --help. The exporter recomputes the discovery and
receipt using the previous release, source artifacts and verified old,
candidate and final registries. The first published v4 pair alone may be
replayed without a transition. Legacy queue finalization is explicitly
migration-only and cannot confer publication authorization.

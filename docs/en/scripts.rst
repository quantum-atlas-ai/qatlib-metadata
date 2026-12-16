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
   * - qatlib-metadata transition
     - Identify affected papers, verify independent reviews and release pairing, and write checked data.
   * - python -m qatlib_metadata.web_reader
     - Generate owner-scoped browser projections; --check rejects stale files.
   * - scripts/v4/build_theorem_index.py
     - Build a declaration index from the verified Lean registry.
   * - scripts/export_public.py
     - Construct and verify an exact public code/Metadata pairing.
   * - scripts/v4/package_reader_release.py
     - Package a verified reader release for reproducible consumption.

Use ``papers_index()`` and ``paper(id)`` on a pinned ``MetadataStore`` to
read papers and their four assessments. Source, task and collection tools
in ``scripts/v4`` operate on explicit paths. Completion tasks fill only the
requested gaps and preserve locked fields.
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
drivers. Missing identity fields or changed inputs cause re-export. A damaged
prior manifest or registry is rejected. Removed modules are never retained.
The manifest records separate reused and exported module counts and per-module
declaration counts. An unchanged module with zero declarations is still
accounted for. This does not replace Build, Lint or Axiom Audit.

Incremental release transitions
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A formal new version must pass the transition gate. Set ``BASE_TAG`` to the
previous Metadata release tag. Pin the registry and checkout for both that
release and the candidate, the proposed changes and the shared-module
impact decisions. For every changed shared module, the impact JSON
contains an entry keyed by module name with a papers array of affected stable
Paper IDs (possibly empty if justified) and a nonempty reason.

Use the following commands in an authorized Metadata worktree. The changes
JSON maps Paper and Unit IDs to complete proposed records; optional manifest,
domains, theorem_notes and references replace those curated inputs. Include
new and changed bindings before review. Use ``propose`` to prepare a draft.
Ordinary ``apply`` cannot change the library pin, grades or review records.
Any edit to release data bound to a transition receipt requires a new
checked transition.

.. code-block:: bash

   qatlib-metadata transition plan --root . --base-tag "$BASE_TAG" \
     --old-registry old.jsonl --old-code OLD_CODE \
     --candidate-registry candidate.jsonl --candidate-code STAGE_CODE \
     --changes changes.json --shared-impact impact.json --out plan.json

The plan lists ``affected`` and ``reused`` papers. A change to
``coverage_claims`` alone triggers ``coverage_change``, even if only a boundary
or evidence changes and the grade stays the same. An independent reviewer
checks the pinned source and actual declarations against the criteria in
:doc:`design` and justifies all four grades. The Paper IDs in each of the
following files must match ``affected`` exactly.

* Each entry in ``reviews.json`` contains ``plan_sha256``, ``source_sha256``
  and ``dimensions``. Each dimension has a ``reason``, a ``source_location``
  and the ``assessment_sha256`` digest of the canonical JSON for the complete
  proposed assessment of that dimension.
* Each entry in ``sources.json`` contains a local ``source`` file path and an
  array of ``supplements`` paths. The tool checks the file bytes and keeps
  paths out of the receipt. Reviewers judge mathematical correspondence.

For affected papers, ``coverage_review.library_commit`` identifies the tested
candidate at review time and the verified final commit at publication.
Reused papers retain their grades and review records. The transition derives
``manifest.coverage_review_bases`` from those records and rejects arbitrary
SHAs. With identical source, locked dependencies and compiled artifact
identity, a change in notation or rendering alone appears under
``declaration_delta.rendered_only`` and only the index changes. Actual changes
in the declaration inventory, source or compiled identity still trigger review.

.. code-block:: bash

   qatlib-metadata transition check --root . --base-tag "$BASE_TAG" \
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

Exporting a new release requires every ``--transition-*`` option listed by
``scripts/export_public.py --help``. The exporter independently recomputes
the plan and receipt using the previous release, source artifacts and
verified registries for the previous, candidate and final Public revisions.
``finalize`` only reproduces queue results and cannot authorize publication.

Rehearsing module relocation
----------------------------

Use a checkout with the proposed Lean sources and the matching import
table. The output directory must be new and outside both repositories.

.. code-block:: bash

   python -m qatlib_metadata.relocation --root . --checkout "$LEAN_TREE" --output "$OUT"

This reads the Unit targets and checks the import table against every
shared source. It rebuilds the Paper evidence, Units, theorem shards and
reader in a detached directory. The generated ``changes.json`` supplies
records for transition planning. The expected bindings come from the
paired inventory. Pass ``--registry "$COMPILED_JSONL"`` with a verified
export of the new checkout to compare the actual declarations. The output
has no release manifest. It cannot establish a new library pin, authorize
publication, or replace the normal transition checks.

Reproducing notation across a module move
-----------------------------------------

The Lean exporter prints each elaborated type in the environment of the
modules in its batch. An unrelated import can introduce a notation for
the complex unitary group. Reordering paths can therefore change the
printed statement even when the compiled proposition is unchanged.

For a relocation, generate a file partition from the paired catalogue
and the complete list of candidate source paths. Use a fresh output file.

.. code-block:: bash

   python -m qatlib_metadata.render_plan --root . --modules "$MODULES" --out "$BATCHES" --batch-size 64

Pass ``--render-batches "$BATCHES" --batch-size 64`` to the full declaration
export together with the usual source, toolchain and artifact inputs.
The plan separates modules by the previous notation for the unitary group.
It contains only file paths. Every included source must occur once, with
no other paths or supplied statements. The exporter imports the indicated
modules and extracts every declaration from the new compiled artifacts.
The manifest records the partition digest and number of batches.
This option requires a fresh export. It cannot be combined with reuse of
a previous registry. Keep the plan with the export receipt.

The partition does not guarantee identical output for every notation.
Any remaining statement difference still fails the relocation check.
Inspect the compiled types independently before drawing conclusions
about an apparent mathematical change.

Moving shared modules without changing their contents
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

For a v2 transition, pass ``--relocation FILE`` to each of ``transition plan``,
``transition check`` and ``transition apply``. Use ``--transition-relocation FILE``
for the corresponding formal export. For a fresh run the local file holds two absolute paths.

.. code-block:: json

   {
     "old_artifacts": "/build/old/lib/lean",
     "candidate_artifacts": "/build/new/lib/lean"
   }

Both directories must contain all three ``.olean`` layers for each registered
module. The verifier checks their digests against the compiled inventories.
It checks the module bijection, order and modifiers of imports, aggregate
entry point, dependency pins, compilation options, declaration ownership and
types. Each leaf must be byte-identical except for the names in its import
header. The package may also acquire a version and one standalone cache client.
Use ordinary impact analysis for module splits and changes to proofs.

The verifier runs the bundled Lean comparator with the pinned toolchain.
A failed comparison stops verification. The plan preserves physical changes,
a digest of the compiled comparisons and the impact decision for each changed
shared module. A Paper requiring only path substitutions appears in
``relocated`` with its old and new digests. Evidence must still point to
the same declaration. A byte-preserved record appears in ``reused``.
Both retain the last actual review revision. Changes to relations, errata,
grades, conclusions or evidence still require the original sources and a
new review in each dimension. So does every explicit shared impact. Omit
the option to use ordinary impact analysis.

Replay is available for a complete run whose exact transcript SHA-256 has
been pinned in the reviewed verifier. Set the local file to
``{"comparison": "/build/evidence/comparison.json"}``. Every source and all
three compiled hashes per leaf must match the two verified inventories.
The tool also checks the compiler version, dependency identity, aggregate
imports, program digest, move table, batch settings, and every original
output row. Empty, unknown, modified and incomplete records are rejected.
The proposer cannot supply a trusted digest. Repeat the two-directory
command to rerun the comparison independently.

The comparison checks constant kinds and types, definition bodies and
compiled imports across three layers. For theorems it checks signatures
and properties and relies on normal kernel checks for proof validity.
It compares semantic extension counts. Differences confined to generated
IR are recorded separately. This is scoped evidence for a source-preserving
module migration and does not certify arbitrary Lean rewrites.

Use a clean checkout of the paired tag for ``--root``. The plan binds the
digests of all v4 schemas in the base and tool packages. The writer installs
the checked tool schemas in the isolated candidate before full validation.
Export verifies the schema digests again. The old tag and its records remain
reproducible with their original schemas.

Verify a transfer to domain libraries
--------------------------------------

Check out each tagged domain release into a directory named after the
repository. Supply this local file to the ``--relocation`` option of
``transition plan``, ``check`` and ``apply`` and to ``--transition-relocation``
during export.

.. code-block:: json

   {"kind": "domain_transfer", "root": "/path/to/domain/checkouts"}

The verifier checks the original release and the tagged archives and
requires a strict reduction of the core module set. The retained modules
must have identical sources, dependencies and compiled artifacts. Only
bibliographic links to transferred records may change on a retained paper.
The writer validates an isolated copy and preserves the previous catalogue
when applying a release.

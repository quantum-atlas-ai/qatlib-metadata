Metadata design
===============

Authority and versioning
------------------------

Metadata is the sole authority for descriptive research records. Qatlib's
Lean kernel and its build/audit gates remain the authority for correctness of
formal proofs. Each released data tag corresponds to one exact Qatlib
revision; the manifest contains the library pin and toolchain. A release
pairing records the Metadata revision, code revision, and file digests.
Consumers must resolve the tag once, verify the pair, and never substitute
data from a moving branch.

Repository layout
-----------------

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

A Paper is one JSON record; the generated Paper index does not embed Units
or individual theorem statements. A Unit describes reusable module ownership
and can relate to papers. The theorem registry uses the actual publicly
importable fully qualified Lean names (FQNs), exact statements and file
locations. The bibliography file stores the Metadata-side bibliography
increment; the Qatlib source release contains its own published bibliography.

Paper and theorem semantics
---------------------------

Each Paper record contains bibliographic identity, fixed source identity and
SHA-256, a summary, claims, supplemental results, theorem bindings, coverage,
relations and errata. Claims use stable keys such as c001. Supplemental
results use s001 and represent formal results not attributed to an
original-source claim. One theorem can cover several claims; several
theorems can support one claim. A result must not be invented to fill a gap.

A theorem entry has the exact compiled Lean statement, a natural-language
Note, provenance of that Note (source docstring or curated description),
module and source file, and direct Paper/Claim or Supplemental references.
An unlinked public declaration remains indexed.

An erratum propagation edge must resolve to a Paper or Claim ID. Use
``Paper:c001`` for a claim in another paper. The validator also accepts
``Paper.c001`` and treats a bare ``c001`` as local to the containing paper.
It rejects dangling references and checks that cited Lean declarations exist.

.. code-block:: json

   {
     "fqn": "Qatlib.Example.result",
     "claims": ["c001"]
   }

The example illustrates a binding shape, not an actual published declaration.
The normative constraints are the JSON schemas in metadata/schemas/v4.

Paper coverage in four dimensions
---------------------------------

Grades describe how much of a paper the public Lean declarations cover.
The Lean kernel checks proof correctness. Identify the paper's own targets
in the pinned edition, excluding heuristics, open questions and results
merely cited from prior work. For a source error, retain the original claim,
location and erratum evidence, then assess the remaining valid results.

.. list-table::
   :header-rows: 1
   :widths: 26 74

   * - Dimension
     - What to check against the source
   * - ``math``
     - Theorems, correctness, success probabilities, errors, models and
       general limits or convergence. Check assumptions, quantifiers and conclusions.
   * - ``asymptotic``
     - Upper, lower or tight complexity bounds as size or precision varies
       in the stated model. Preserve the direction and parameter range.
   * - ``circuit``
     - Interfaces, order of composition and semantics or error guarantees
       for actual gate sequences, oracles, register operations or compilation schemes.
   * - ``resource``
     - Queries, gates, samples, space, communication or other costs in the
       paper's units. Distinguish expected costs from worst-case costs.

One result can support several dimensions. Assess each independently.
For example, an error bound for continuous evolution supports ``math``.
To establish circuit implementation error, also identify the operations
and prove how they implement the evolution. A query complexity lower bound
can support ``asymptotic`` while ``resource`` can be N/A if the paper makes
no claim about an algorithm's resource use.

A **core target** is one whose removal would change the main guarantee in
that dimension. Consider all such targets together. For a **key prerequisite**,
identify the core target, the step it proves and the missing link.
A generic identity, a bare definition, a copied budget or a conclusion taken
as an assumption cannot by itself raise the grade. Claim ``aspects``, the
``coverage`` of a single piece of evidence and theorem counts do not determine grades.

Use ``not_applicable`` (N/A) for ``rank`` only if the source has no target in
that dimension. Explain why in ``reason`` and list no evidence. If source
material is missing or evidence cannot be verified, report the blocker
and leave the official record unchanged. For an applicable dimension with
verifiable inputs, choose the first grade that fits, starting at A.

.. list-table::
   :header-rows: 1
   :widths: 12 88

   * - Grade
     - Criterion
   * - A
     - Proofs cover every applicable target with the original meaning,
       assumptions and scope or a rigorously equivalent formulation.
       All necessary model and interface connections are in place.
   * - B
     - All core guarantees follow under the source assumptions. Only specific
       secondary results or connections remain open. A missing direction,
       parameter range, operation semantics or cost model essential to a core
       guarantee rules out B.
   * - C
     - At least one core guarantee remains open. Identify the partial result,
       restricted case or key prerequisite already proved.
   * - D
     - The dimension applies but there is no verifiable direct result or key
       prerequisite. Describe any supporting work if useful.

For each applicable dimension in ``coverage_claims``, state the source goal
in ``target``. In ``boundary``, describe the proved scope followed by any gaps.
A, B and C, including modified grades, require at least one actual
``covered_by[].fqn``. Evidence is optional for D.
Prefer the base grade. Use ``+`` only to explain what is missing for the next
higher grade, and ``-`` only to name the evidence that just clears the lower
grade. Use the base grade if there is no such neighbor. Modifiers preserve
the base criteria and never express uncertainty.

Reader and release
------------------

The browser fetches immutable GitHub raw content at the resolved Metadata
tag. It reads Paper/Unit JSON directly and owner-scoped theorem indexes
under reader/. Those indexes are deterministic generated projections,
checked against the canonical FQN registry; they are not a second source
of truth. No complete dataset or DocGen API is embedded in the Qatlib
static site. The source link points at the exact Lean revision.

Before publication, regenerate indexes, validate source and reference
integrity, compare compiled declaration inventory, check all generated
reader projections, and create a release receipt. Explicit excluded paper
IDs identify unavailable original sources and are never silently marked
complete.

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

Grades describe which of a paper's results the public Lean declarations cover.
The Lean kernel checks proof correctness. Identify the paper's own claims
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

Identify the **main results** in each dimension from the paper's principal
theorems and algorithmic guarantees. Include every claim whose omission would
change those results. For a **key prerequisite**, say which main result it
supports, which step it establishes and what remains to be proved.
A generic identity, a bare definition, a copied budget or a conclusion taken
as an assumption cannot by itself raise the grade. Claim ``aspects``, the
``coverage`` of a single piece of evidence and theorem counts do not determine grades.

If source material is missing or evidence cannot be verified, report the
blocker and leave the official record unchanged. Otherwise, first decide
whether the dimension applies. If it does, choose the first grade that
fits, starting at A and working down to D.

.. list-table::
   :header-rows: 1
   :widths: 12 88

   * - Grade
     - Criterion
   * - N/A
     - A review of the paper confirms that it makes no relevant claim in
       this dimension. Set ``rank`` to ``not_applicable``, explain why in
       ``reason`` and list no evidence.
   * - A
     - The proofs faithfully establish every valid result in this dimension
       under the paper's assumptions and across its full scope, either as
       stated or in a rigorously equivalent form. All necessary connections
       between models and interfaces are in place.
   * - B
     - All main results in this dimension follow under the paper's assumptions.
       Only specific secondary results or local connections remain open.
       A missing direction, parameter range, operation semantics or cost
       model essential to a main result rules out B.
   * - C
     - At least one main result remains open, but the proofs establish a
       directly relevant partial result, restricted case or key prerequisite.
       Specify which step has been proved.
   * - D
     - The paper makes a relevant claim, but no direct result or key
       prerequisite has a verifiable proof. Mention any supporting models
       or definitions already in place if useful.

For each applicable dimension in ``coverage_claims``, state the paper's claims
in ``target``. In ``boundary``, describe the proved scope followed by any gaps.
A, B and C, including modified grades, require at least one actual
``covered_by[].fqn``. Evidence is optional for D.
Prefer the base grade. Use ``+`` only to explain what is missing for the next
higher grade, and ``-`` only to name the evidence that just clears the lower
grade. Use the base grade if there is no such neighbor. Modifiers preserve
the base criteria and never express uncertainty.

Trust by reuse
~~~~~~~~~~~~~~

Keep the fidelity check brief when reviewing and grading a paper. Compare
the mathematical objects, input assumptions and promised results with the
Lean statements. Describe what the proofs cover and where gaps remain.
There is no need for a separate fidelity score for each statement.

In a shared formal library, we build confidence in definitions and statements
primarily through their use in other papers and downstream projects. An
overly strong assumption may exclude an input that another proof needs,
or a weak conclusion may leave the next construction without a required
guarantee. Such uses help reveal and correct discrepancies that affect the
mathematical meaning. For this idea of *trust by reuse*, see
*The Future of AI-assisted Physics*
(`arXiv:2610.14059v1, p. 9, §II.B.a <https://arxiv.org/pdf/2610.14059v1#page=9>`_).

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

Mathematical navigation and module moves
----------------------------------------

The nine research domains keep their existing IDs. The separate vocabulary
in ``domains.json`` maps ``topics`` to an area, inclusion rule, neighbor and
boundary. Each Unit records its primary ``topic``. Its semantic level can
differ from its physical source layer. Empty Units retain their history and
are excluded from the list of importable Units.

Look up a declaration by its FQN. The shared entry's ``unit_id`` identifies
the logical owner and ``object_path`` locates its area, topic and source
object. Explicit ``math_paths`` describe individual operations or properties.
For instance, ``Circuit.Gates.Cnot.BasisAction`` includes several register
representations. A shared address implies no theorem equivalence.

Use ``module`` and ``file`` for the pinned release. During relocation,
``next_module`` and ``next_file`` record proposed imports and evidence paths.
The transition moves these destinations into the current fields and removes
the temporary fields together. The reviewed versions and grades retain their
original meaning.

Paper transfers and stable links
---------------------------------

Look up the previous paper ID in ``domain_transfers`` in ``metadata/manifest.json``.
Each entry pins the receiving repository, release tag, commit and destination ID.
``source_sha256`` and ``target_sha256`` identify the exact record bytes at the
time of transfer. The paper browser follows later releases for corrections.

The receiving library publishes ``workflow/qatlib-transfer/manifest.json`` with
the claim, supplement, erratum, declaration and module maps. The original source
record remains in its versioned archive. An outgoing bibliography entry can use
``external:quantum-atlas-ai/<repository>/<paper>`` without a Lake dependency.

Some proofs still import the previous module paths. Each entry in
``retained_modules`` binds a complete map of declaration names to statement
digests for one such module. Validation rejects additional statements,
unregistered modules and competing owners.

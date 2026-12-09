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
An unlinked public declaration remains indexed. Only the paper-level
coverage is graded A/B/C/D (with applicable modifiers or N/A), across
mathematical, asymptotic, circuit and resource dimensions. These are
coverage assessments, not proof-validation scores.

An erratum propagation edge must resolve to an active Paper or Claim ID:
Paper:c001 is preferred, Paper.c001 is supported for existing records, and
a bare c001 is local to its paper. The validator rejects dangling propagation
targets and non-existent Lean evidence. Historical calibration, Zoo and
internal review records are not active v4 data.

.. code-block:: json

   {
     "fqn": "Qatlib.Example.result",
     "claims": ["c001"]
   }

The example illustrates a binding shape, not an actual published declaration.
The normative constraints are the JSON schemas in metadata/schemas/v4.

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
complete. Historical/internal task, archive and planning records are not
part of the public repository.

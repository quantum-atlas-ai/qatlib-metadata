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

Overview
========

Qatlib Metadata is the independent structured research index of Qatlib
(https://github.com/quantum-atlas-ai/qatlib). It records the mathematical
meaning and provenance of formal results, not additional axioms or proof artifacts.

Use the repository's release tags, not a moving branch, for reproduction.
A release receipt binds a Metadata tag to an exact Qatlib code revision.
Release candidates are explicitly labelled and are not a deployed Qatlib pair.

.. code-block:: bash

   git clone https://github.com/quantum-atlas-ai/qatlib-metadata.git
   cd qatlib-metadata
   git tag --list
   python -m pip install .
   qatlib-metadata --help

See Metadata design and Scripts and shared package in the English navigation.

Explore the catalogue
---------------------

The `module tree <https://quantum-atlas-ai.github.io/qatlib/en/units.html>`_ groups core results by layer, topic and unit.
The `paper library <https://quantum-atlas-ai.github.io/qatlib/en/papers.html>`_ follows the stable tags of individual domain libraries.
A repository, release and paper ID identify the source claims, coverage and findings.
Core Metadata shares the Qatlib calendar release number. Domain libraries retain their own dependency pins.

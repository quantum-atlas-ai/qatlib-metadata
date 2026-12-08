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

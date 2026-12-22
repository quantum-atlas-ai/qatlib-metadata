# Compiled object companion

The optional [object index](object-index/index.json) accompanies the immutable Qatlib v2026.12.14 mathematical snapshot and its Metadata v4 records. Check the full code and Metadata revisions in the index before use. The index is an additional publication. Existing theorem addresses, the paired release tag, paper ratings and the v4 readers stay unchanged.

There are 52,325 named definitions, abbreviations and declared types across this snapshot, including specialized paper definitions. The count is per declaration. Aliases, projections and overlaps in mathematical meaning can affect it. The original proof inventory has 90,409 entries. The companion classifies 63 of those as instances with proofs. It also records 1,370 other instances. Instance rows are hidden by default. A definition, a proof reference and evidence of a paper claim have different meanings.

## Reading

- Read `index.json` at a fixed Git revision. Each `unit/ID.json.gz` or `paper/ID.json.gz` contains only its owner's declarations. `retained/ID.json.gz` covers compatibility modules kept in core. Resolve the actual module from the row, independently of the spelling of the Lean name.
- Check SHA-256 of the decompressed JSON against the corresponding entry in `index.json`. Verify the revision pair and owner. The optional `names.json.gz` supports offline name search. `routes.json.gz` locates referenced declarations, including theorems, without loading all owner files.
- `type_refs`, `value_refs`, and `proof_refs` record distinct direct references in the compiled type, definition body and proof, respectively. `used_by` gives their reverses. Only references with both endpoints in this snapshot are exposed. A null field means that the corresponding body was unavailable or intentionally omitted. An empty array means no matching direct references. No claim of transitive closure, definitional equality or applicability follows from these links.
- Structures and inductive types include field and constructor names. The source URL is derived from the exact library revision, module and one-based declaration line. The source is authoritative for reduction rules, conventions, hypotheses and attributes.
- The companion records public ranged constants, omits local and private instances and checks the selection of author names. Automatically generated helpers and macros that do not name mathematical objects are excluded. Opaque values and private bodies are never serialized.

## Rebuilding

Use a clean checkout of the paired Metadata commit as input. Install the companion tooling separately. Verify the upstream signature and receipt provenance with Qatlib's release tools first. Use the digest from that verified record. A digest supplied by the same untrusted source as the artifacts does not authenticate them.

```sh
python -m qatlib_metadata.objects \
  --repo "$QATLIB_CHECKOUT" --metadata "$METADATA_CHECKOUT" \
  --artifacts "$ARTIFACTS" --receipt "$VERIFIED_RECEIPT" \
  --receipt-sha256 "$VERIFIED_DIGEST" --cache "$LOCAL_CACHE" \
  --lean-path "$MATHLIB_BUILD" --output "$NEW_DIRECTORY"
```

Repeat `--lean-path` for each pinned dependency's Lean library directory. Use an empty output directory per publication and a private local cache. The program reads existing Lean artifacts, verifies hashes and renders only cache misses. It never invokes a Lake build. Module caches bind the exporter, toolchain, source and compiled inputs. Editing a shared import requires updated build evidence for the affected modules. A warm run still checks artifacts and recomputes owner boundaries and reverse links.

Run `python -m unittest discover -s tests/v4 -p 'test_object*.py'` to test rejection of stale inputs and inconsistent records. The snapshot test reconciles all shards and the old theorem inventory for the same code revision.

"""Evidence-bound incremental Metadata v4 release transitions.

A transition separates discovery, semantic review, and publication. The
reviewer decides mathematical correspondence and grades; this module only
checks the scope, provenance, consistency and completeness of the review.
"""
from __future__ import annotations

import argparse
import copy
from dataclasses import dataclass
from pathlib import Path
import re
import subprocess
from typing import Any

from .common import DIMENSIONS, atomic_write, canonical_json, digest_bytes, digest_json, read_json
from .declarations import load_verified_registry
from .indexes import read_records
from .schema import validate_paper
from .store import MetadataStore

LEGACY_VERSION = "qatlib-metadata.transition.v1"
VERSION = "qatlib-metadata.transition.v2"
HEX64 = re.compile(r"^[0-9a-f]{64}$")
IMPORT = re.compile(r"\bimport\s+(?:all\s+)?(Qatlib(?:\.[A-Za-z_0-9]+)+)")


def _git(root: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


def _pin(manifest: dict) -> str:
    pins = [x["commit"] for x in manifest["libraries"] if x["namespace"] == "Qatlib"]
    if len(pins) != 1:
        raise ValueError("transition requires exactly one Qatlib library pin")
    return pins[0]


def _without_comments(text: str) -> str:
    """Remove nested Lean comments while retaining token separation."""
    special = re.compile(r'/-|-/|--|"')
    out = []
    cursor = 0
    while match := special.search(text, cursor):
        out.append(text[cursor:match.start()])
        cursor = match.end()
        token = match.group()
        if token == "/-":
            depth = 1
            while depth:
                item = re.search(r"/-|-/", text[cursor:])
                if item is None:
                    raise ValueError("unclosed source comment in module dependency scan")
                depth += 1 if item.group() == "/-" else -1
                cursor += item.end()
        elif token == "--":
            end = text.find("\n", cursor)
            cursor = len(text) if end < 0 else end
        elif token == '"':
            string_end = re.compile(r'\\.|"', re.DOTALL)
            while item := string_end.search(text, cursor):
                cursor = item.end()
                if item.group() == '"':
                    break
        else:
            out.append(token)
        out.append(" ")
    out.append(text[cursor:])
    return "".join(out)


def _local_imports(text: str) -> set[str]:
    """Extract the module header rather than scanning arbitrary Lean terms.

    A compiled module has a fixed header grammar. Local names not represented
    by the actual registry fail when the transitive graph is constructed.
    """
    masked = _without_comments(text)
    component = r"(?:«[^»\n]+»|[\w']+)"
    name = re.compile(component + r"(?:\." + component + ")*")
    tokens = iter(re.finditer(name.pattern + r"(?=\s|$)|\S+", masked.lstrip("\ufeff")))
    token = next(tokens, None)
    for keyword in ("module", "prelude"):
        if token is not None and token.group() == keyword:
            token = next(tokens, None)
    result = set()
    while token is not None:
        for modifier in ("public", "meta"):
            if token is not None and token.group() == modifier:
                token = next(tokens, None)
        if token is None or token.group() != "import":
            break
        token = next(tokens, None)
        if token is not None and token.group() == "all":
            token = next(tokens, None)
        if token is None or not name.fullmatch(token.group()):
            raise ValueError("unsupported Lean import module")
        value = token.group()
        if value == "Qatlib":
            raise ValueError("unsupported aggregate import")
        if value.startswith("Qatlib."):
            result.add(value)
        token = next(tokens, None)
    return result


def _module_fingerprints(modules: dict[str, dict], imports: dict[str, set[str]],
                         dependency_digest: str) -> dict[str, str]:
    """A conservative transitive identity, not a statement-equivalence test."""
    result: dict[str, str] = {}
    active: set[str] = set()

    def visit(name: str) -> str:
        if name in result:
            return result[name]
        if name in active:
            raise ValueError(f"cyclic module dependency: {name}")
        if name not in modules:
            raise ValueError(f"missing local module dependency: {name}")
        active.add(name)
        row = modules[name]
        deps = {dep: visit(dep) for dep in sorted(imports[name])}
        active.remove(name)
        result[name] = digest_json({"module": name, "source": row["source_sha256"],
                                    "artifacts": row["artifacts"], "imports": deps,
                                    "dependencies": dependency_digest})
        return result[name]

    for name in sorted(modules):
        visit(name)
    return result


@dataclass(frozen=True)
class Snapshot:
    commit: str
    tree: str
    toolchain: str
    registry: dict
    module_identities: dict[str, str]
    module_source: dict[str, str]
    dependency_digest: str
    registry_digest: str
    source_root: Path | None = None

    def identity(self) -> dict:
        return {"commit": self.commit, "tree": self.tree, "toolchain": self.toolchain,
                "registry_sha256": self.registry_digest,
                "modules_sha256": digest_json(self.module_identities),
                "dependencies_sha256": self.dependency_digest}

    def comparable(self) -> dict:
        return {k: v for k, v in self.identity().items() if k != "commit"}


def capture_snapshot(registry_file: Path, repo: Path) -> Snapshot:
    """Read only an exact verified, complete compiled Qatlib export."""
    repo = Path(repo).resolve()
    registry = load_verified_registry(registry_file, repo)
    manifest = registry["manifest"]
    if manifest["namespace"] != "Qatlib":
        raise ValueError("transition requires a Qatlib compiled registry")
    commit = _git(repo, "rev-parse", "HEAD")
    tree = _git(repo, "rev-parse", "HEAD^{tree}")
    if manifest.get("commit") != commit:
        raise ValueError("registry commit differs from snapshot HEAD")
    tracked = set(_git(repo, "ls-tree", "-r", "--name-only", commit).splitlines())
    expected = {p for p in tracked if p.startswith("Qatlib/") and p.endswith(".lean")}
    modules = {r["module"]: r for r in manifest["modules"]}
    actual = {r["file"] for r in modules.values()}
    if not expected or expected != actual or len(actual) != len(modules):
        raise ValueError("compiled registry module inventory is incomplete")
    # The aggregate root is intentionally not a leaf in the exported registry.
    # A leaf importing the aggregate cannot be safely dependency-scoped.
    inputs = {}
    for file in ("lean-toolchain", "lake-manifest.json", "lakefile.toml", "lakefile.lean"):
        if file in tracked:
            data = subprocess.check_output(["git", "-C", str(repo), "show", f"{commit}:{file}"])
            if (repo / file).read_bytes() != data:
                raise ValueError(f"dirty dependency input: {file}")
            if file in {"lean-toolchain", "lake-manifest.json"}:
                inputs[file] = digest_bytes(data)
            else:
                # Build/test-target changes do not alter dependency pins.
                # Hash dependency declarations and compilation-affecting options
                # conservatively; legacy test-only config does not affect Lean types.
                if file.endswith(".toml"):
                    import tomllib
                    parsed = tomllib.loads(data.decode())
                    inputs[file] = digest_json({
                        "require": parsed.get("require", []),
                        "leanOptions": parsed.get("leanOptions", {}),
                        "moreLeanArgs": parsed.get("moreLeanArgs", []),
                        "lean_lib": [x for x in parsed.get("lean_lib", []) if x.get("name") == "Qatlib"],
                    })
                else:
                    inputs[file] = digest_bytes(data)
    if "lean-toolchain" not in inputs or "lake-manifest.json" not in inputs:
        raise ValueError("missing exact dependency lock")
    dependency_digest = digest_json(inputs)
    imports = {}
    for name, row in modules.items():
        raw = (repo / row["file"]).read_bytes()
        if digest_bytes(raw) != row["source_sha256"]:
            raise ValueError(f"registry source changed during capture: {name}")
        imports[name] = _local_imports(raw.decode("utf-8-sig"))
    if _git(repo, "rev-parse", "HEAD") != commit or _git(repo, "diff", "--name-only", commit, "--", "Qatlib", "Qatlib.lean", "lean-toolchain", "lakefile.toml", "lakefile.lean", "lake-manifest.json"):
        raise ValueError("compiled snapshot changed during capture")
    identities = _module_fingerprints(modules, imports, dependency_digest)
    # Include actual elaborated type, statement, source and all module evidence.
    reg_digest = digest_json({"declarations": registry["declarations"],
                              "modules": sorted(modules.values(), key=lambda r: r["module"])})
    return Snapshot(commit, tree, manifest["toolchain"], registry, identities,
                    {m: r["source_sha256"] for m, r in modules.items()}, dependency_digest, reg_digest, repo)


def _semantic_paper(row: dict) -> dict:
    """Exclude the review output and purely editorial summary from impact input."""
    return {k: v for k, v in row.items()
            if k not in {"coverage_review", "coverage_claims", "summary"}}


def _fqns(value: Any) -> set[str]:
    if isinstance(value, dict):
        found = {value["fqn"]} if isinstance(value.get("fqn"), str) else set()
        return found.union(*(_fqns(x) for x in value.values()))
    if isinstance(value, list):
        return set().union(*(_fqns(x) for x in value))
    return set()


def _decl_identity(row: dict | None) -> Any:
    if row is None:
        return None
    return {k: row.get(k) for k in ("module", "file", "type", "statement", "statement_sha256")}


def _owner(module: str) -> str | None:
    parts = module.split(".")
    return parts[2] if len(parts) >= 3 and parts[:2] == ["Qatlib", "Papers"] else None


def _shared(module: str) -> bool:
    return module in {"Qatlib.Concepts", "Qatlib.Foundations"} or module.startswith(("Qatlib.Concepts.", "Qatlib.Foundations."))


def _draft_records(store: MetadataStore, changes: dict) -> tuple[dict, dict]:
    papers, units = read_records(store.root)
    manifest = changes.get("manifest") or store.manifest()
    transfers = manifest.get("domain_transfers", {})
    excluded = manifest.get("excluded_papers", {})
    removed = set(transfers) | set(excluded)
    if removed & set(changes.get("papers", {})):
        raise ValueError("excluded or transferred Paper cannot also appear in changes.papers")
    new_papers = {k: v for k, v in papers.items() if k not in removed}
    new_papers.update(changes.get("papers", {}))
    new_units = {**units, **changes.get("units", {})}
    return new_papers, new_units


def formal_base_identity(store: MetadataStore, tag: str) -> dict:
    """Confirm all digest-bearing base data still equal an immutable release tag."""
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag):
        raise ValueError("expected a formal Metadata version tag")
    commit = _git(store.root, "rev-parse", f"refs/tags/{tag}^{{commit}}")
    paths = ["metadata/manifest.json", "metadata/domains.json", "metadata/papers.json",
             "metadata/units.json", "metadata/theorems.json", "metadata/theorem_notes.json",
             "metadata/references.bib", "metadata/papers", "metadata/units", "metadata/theorems"]
    if _git(store.root, "diff", "--name-only", commit, "--", *paths):
        raise ValueError("base Metadata data differs from formal release tag")
    if _git(store.root, "ls-files", "--others", "--", *paths):
        raise ValueError("base Metadata contains untracked release data")
    return {"tag": tag, "commit": commit}


def build_plan(store: MetadataStore, old: Snapshot, new: Snapshot, changes: dict,
               shared_impact: dict, *, base_tag: str | None = None, version: str = VERSION,
               relocation: dict | None = None) -> dict:
    """Discover all mechanically affected papers plus explicitly reviewed shared impact."""
    if version not in {VERSION, LEGACY_VERSION}:
        raise ValueError("unsupported transition version")
    if _pin(store.manifest()) != old.commit:
        raise ValueError("old compiled snapshot does not match formal Metadata pin")
    if set(changes) - {"papers", "units", "manifest", "domains", "theorem_notes", "references"}:
        raise ValueError("unsupported transition changes")
    original, old_units = read_records(store.root)
    papers, units = _draft_records(store, changes)
    projection = original
    proof = None
    pin = changes.get("manifest", store.manifest())
    if relocation is not None and relocation.get("kind") == "domain_transfer":
        from .verified_transfer import verify
        if not base_tag or version != VERSION:
            raise ValueError("verified transfer requires a formal v2 release base")
        projection, proof = verify(store, old, new, old_units, units, changes, original,
                                   relocation, formal_base_identity(store, base_tag))
    elif pin.get("domain_transfers") != store.manifest().get("domain_transfers"):
        raise ValueError("domain transfer changes require pinned evidence")
    elif relocation is not None:
        from .verified_relocation import verify
        if not base_tag or version != VERSION:
            raise ValueError("verified migration requires a formal v2 release base")
        if _curated_artifacts(store, changes) != _curated_artifacts(store, {}):
            raise ValueError("curated artifacts differ in a pure relocation")
        if set(original) != set(papers):
            raise ValueError("Paper inventory differs in a pure relocation")
        if "manifest" in changes:
            def baseline(manifest):
                value = copy.deepcopy(manifest)
                value.pop("coverage_review_bases", None)
                value.pop("transition_sha256", None)
                for lib in value["libraries"]:
                    if lib["namespace"] == "Qatlib":
                        lib.pop("commit", None)
                return value
            if baseline(changes["manifest"]) != baseline(store.manifest()):
                raise ValueError("library or release inventory changed in a pure relocation")
        projection, proof = verify(store, old, new, old_units, units, changes, original, relocation)
    old_fqns = old.registry["declarations"]
    new_fqns = new.registry["declarations"]
    old_index = store.theorems_index()
    if set(old_index) != set(old_fqns):
        raise ValueError("old compiled inventory does not match Metadata")
    # The old released index must have the same exact visible statement identities.
    for fqn, row in old_index.items():
        decl = old_fqns[fqn]
        if any(row.get(k) != decl.get(k) for k in ("module", "file", "statement", "statement_sha256")):
            raise ValueError(f"old compiled statement differs from Metadata: {fqn}")
    changed_modules = {m for m in old.module_identities.keys() | new.module_identities.keys()
                       if old.module_identities.get(m) != new.module_identities.get(m)}
    direct_modules = {m for m in old.module_source.keys() | new.module_source.keys()
                      if old.module_source.get(m) != new.module_source.get(m)}
    declaration_changes = {f for f in old_fqns.keys() | new_fqns.keys()
                           if _decl_identity(old_fqns.get(f)) != _decl_identity(new_fqns.get(f))}
    rendered = set()
    if version == VERSION:
        # Identical source, locked transitive imports and compiled artifact
        # digests establish that an existing declaration did not change.
        # Exporter notation/pretty-print differences are still recorded and
        # reflected in the new index, but do not force a new semantic review.
        for f in declaration_changes & old_fqns.keys() & new_fqns.keys():
            a, b = old_fqns[f], new_fqns[f]
            module = a["module"]
            if (module == b["module"] and a["file"] == b["file"]
                    and old.module_identities.get(module) is not None
                    and old.module_identities[module] == new.module_identities.get(module)):
                rendered.add(f)
        declaration_changes -= rendered
    for f in declaration_changes:
        for registry in (old_fqns, new_fqns):
            if f in registry:
                direct_modules.add(registry[f]["module"])
    shared = {m for m in direct_modules if _shared(m)}
    if set(shared_impact) != shared:
        raise ValueError("shared impact mapping incomplete or stale: "
                         + str(sorted(shared - set(shared_impact))[:10]))
    affected: dict[str, set[str]] = {}

    def affect(pid: str, reason: str) -> None:
        if pid in papers:
            affected.setdefault(pid, set()).add(reason)

    # Keep physical changes in the plan. Only the complete checked bijection
    # can establish that none of them changes the underlying declarations.
    semantic_modules = changed_modules if proof is None else set()
    semantic_direct = direct_modules if proof is None else set()
    semantic_declarations = declaration_changes if proof is None else set()
    for module in semantic_modules | semantic_direct:
        owner = _owner(module)
        if owner:
            affect(owner, "owned_module:" + module)
    for fqn in semantic_declarations:
        for registry in (old_fqns, new_fqns):
            if fqn in registry:
                owner = _owner(registry[fqn]["module"])
                if owner:
                    affect(owner, "changed_declaration:" + fqn)
    for pid, paper in papers.items():
        if pid not in original:
            affect(pid, "new_paper")
        elif _semantic_paper(projection[pid]) != _semantic_paper(paper):
            affect(pid, "paper_semantic_change")
        for fqn in _fqns(original.get(pid, {})) | _fqns(paper):
            if fqn in semantic_declarations or any(
                registry.get(fqn, {}).get("module") in semantic_modules
                for registry in (old_fqns, new_fqns)
            ):
                affect(pid, "evidence_change:" + fqn)
    for module, decision in shared_impact.items():
        if (not isinstance(decision, dict) or set(decision) != {"papers", "reason"}
                or not isinstance(decision["reason"], str) or not decision["reason"].strip()
                or not isinstance(decision["papers"], list)
                or len(set(decision["papers"])) != len(decision["papers"])
                or set(decision["papers"]) - set(papers)):
            raise ValueError(f"invalid shared impact decision: {module}")
        for pid in decision["papers"]:
            affect(pid, "shared_semantic_impact:" + module)
    for pid, paper in papers.items():
        if pid in projection and pid not in affected and projection[pid].get("coverage_claims") != paper.get("coverage_claims"):
            affect(pid, "coverage_change")
    relocated = {}
    if proof is not None:
        for pid, expected in projection.items():
            if pid in affected:
                continue
            if expected != papers[pid]:
                raise ValueError(f"non-path changes require a review: {pid}")
            if expected != original[pid]:
                relocated[pid] = {"before": digest_json(original[pid]), "after": digest_json(expected)}
    excluded = (changes.get("manifest") or store.manifest()).get("excluded_papers", {})
    if proof is not None and excluded != store.manifest().get("excluded_papers", {}):
        raise ValueError("excluded papers changed in a pure relocation")
    from .verified_transfer import check_bridges
    bridges = check_bridges(pin, papers, new_fqns)
    owners = {_owner(row["module"]) for row in new_fqns.values() if row["module"] not in bridges} - {None}
    if owners - set(papers) - set(excluded):
        raise ValueError("unregistered compiled Paper owner: " + str(sorted(owners - set(papers) - set(excluded))))
    return {
        "format": version, "base_digest": store.digest(),
        "formal_base": formal_base_identity(store, base_tag) if base_tag else None,
        "old": old.identity(), "candidate": new.identity(),
        "affected": {pid: sorted(reasons) for pid, reasons in sorted(affected.items())},
        "reused": sorted(set(papers) - set(affected) - set(relocated)),
        **({"verified_relocation": proof, "relocated": relocated} if proof is not None else {}),
        "shared_impact": shared_impact,
        "declaration_delta": {
            "added": sorted(new_fqns.keys() - old_fqns.keys()),
            "removed": sorted(old_fqns.keys() - new_fqns.keys()),
            "changed": sorted(declaration_changes & old_fqns.keys() & new_fqns.keys()),
            **({"rendered_only": sorted(rendered)} if version == VERSION else {}),
        },
        "changed_modules": sorted(changed_modules),
        "semantic_input_sha256": digest_json({
            "papers": {pid: _semantic_paper(p) for pid, p in papers.items()},
            "units": units, "excluded": excluded,
            "domains": changes.get("domains", store.domains()),
            "artifacts": _curated_artifacts(store, changes),
        }),
    }


def _curated_artifacts(store: MetadataStore, changes: dict) -> dict:
    notes = store.metadata_root / "theorem_notes.json"
    bib = store.metadata_root / "references.bib"
    return {
        "theorem_notes": changes.get("theorem_notes", read_json(notes) if notes.is_file() else {}),
        "references": changes.get("references", bib.read_text(encoding="utf-8") if bib.is_file() else ""),
    }


def _review_check(plan: dict, papers: dict, reviews: dict, candidate: Snapshot) -> None:
    if set(reviews) != set(plan["affected"]):
        raise ValueError("affected and reviewed Paper sets differ")
    plan_digest = digest_json(plan)
    for pid, review in reviews.items():
        paper = papers[pid]
        if review.get("plan_sha256") != plan_digest:
            raise ValueError(f"stale review plan: {pid}")
        if review.get("source_sha256") != paper["source"]["sha256"]:
            raise ValueError(f"review source mismatch: {pid}")
        dimensions = review.get("dimensions", {})
        if set(dimensions) != set(DIMENSIONS):
            raise ValueError(f"all four dimensions must be reviewed: {pid}")
        for dimension, decision in dimensions.items():
            if (not isinstance(decision.get("reason"), str) or not decision["reason"].strip()
                    or not isinstance(decision.get("source_location"), str)
                    or not decision["source_location"].strip()
                    or decision.get("assessment_sha256") != digest_json(paper["coverage_claims"][dimension])):
                raise ValueError(f"invalid or stale assessment rationale: {pid}/{dimension}")
        issues = validate_paper(paper, _decls=candidate.registry["declarations"])
        if issues:
            raise ValueError(f"invalid reviewed paper {pid}: {issues[:3]}")
        # A re-review must explicitly pin the exact compiled candidate, even
        # when the grade happens not to change.
        if paper["coverage_review"].get("status") != "reviewed" or paper["coverage_review"].get("library_commit") != candidate.commit:
            raise ValueError(f"review is not pinned to candidate: {pid}")


def verify_source_artifacts(papers: dict, affected: set[str], artifacts: dict) -> None:
    """Hash local source and supplement bytes; never include paths in receipts."""
    import hashlib
    def sha(path):
        h = hashlib.sha256()
        with Path(path).open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                h.update(block)
        return h.hexdigest()
    if set(artifacts) != affected:
        raise ValueError("source artifacts must cover exactly affected Papers")
    for pid in affected:
        row = artifacts[pid]
        source = papers[pid]["source"]
        if sha(row["source"]) != source["sha256"]:
            raise ValueError(f"fixed source bytes differ: {pid}")
        expected = sorted(s["sha256"] for s in source.get("supplements", []))
        supplied = sorted(sha(path) for path in row.get("supplements", []))
        if expected != supplied:
            raise ValueError(f"fixed source supplements differ: {pid}")


def check_transition(store: MetadataStore, old: Snapshot, candidate: Snapshot, changes: dict,
                     shared_impact: dict, plan: dict, reviews: dict,
                     final: Snapshot | None = None, *, source_artifacts: dict | None = None,
                     relocation: dict | None = None) -> tuple[dict, dict]:
    """Verify proposed records and build final changes + immutable receipt."""
    final = final or candidate
    if candidate.comparable() != final.comparable():
        raise ValueError("candidate and final compiled snapshot identity differ")
    version = plan.get("format")
    actual_plan = build_plan(store, old, candidate, changes, shared_impact,
                             base_tag=(plan.get("formal_base") or {}).get("tag"), version=version, relocation=relocation)
    if actual_plan != plan:
        raise ValueError("transition plan is stale; regenerate and review actual affected set")
    papers, units = _draft_records(store, changes)
    _review_check(plan, papers, reviews, candidate)
    if source_artifacts is not None:
        verify_source_artifacts(papers, set(plan["affected"]), source_artifacts)
    elif plan.get("formal_base") and plan["affected"]:
        raise ValueError("formal affected-paper review requires verified source artifacts")
    original, _ = read_records(store.root)
    if version == VERSION:
        base_manifest = store.manifest()
        allowed = {lib["commit"] for lib in base_manifest["libraries"]}
        historical = set(base_manifest.get("coverage_review_bases", []))
        referenced = {paper["coverage_review"].get("library_commit") for paper in original.values()} - allowed
        if referenced != historical or (historical and not base_manifest.get("transition_sha256")):
            raise ValueError("unreviewed baseline contains unverified historical review bases")
    reused = {}
    relocated = plan.get("relocated", {})
    for pid in [*plan["reused"], *relocated]:
        paper = papers[pid]
        prior_review = original[pid].get("coverage_review", {})
        current_review = paper.get("coverage_review", {})
        prior_bases = {old.commit}
        if version == VERSION:
            prior_bases.update(store.manifest().get("coverage_review_bases", []))
        if prior_review.get("status") != "reviewed" or prior_review.get("library_commit") not in prior_bases:
            raise ValueError(f"unreviewed baseline cannot be reused: {pid}")
        if version == LEGACY_VERSION:
            changed_review = ({k:v for k,v in current_review.items() if k != "library_commit"}
                    != {k:v for k,v in prior_review.items() if k != "library_commit"}
                    or current_review.get("library_commit") not in {old.commit, candidate.commit})
        else:
            changed_review = current_review != prior_review
        if changed_review:
            raise ValueError(f"reused Paper review changed: {pid}")
        if pid in relocated:
            if (relocated[pid]["before"] != digest_json(original[pid])
                    or relocated[pid]["after"] != digest_json(paper)):
                raise ValueError(f"relocated Paper digest mismatch: {pid}")
            continue
        if paper.get("coverage_claims") != original[pid].get("coverage_claims"):
            raise ValueError(f"unchanged Paper grade was altered: {pid}")
        reused[pid] = digest_json(original[pid])
    manifest = copy.deepcopy(changes.get("manifest", store.manifest()))
    manifest.pop("transition_sha256", None)
    for lib in manifest["libraries"]:
        if lib["namespace"] == "Qatlib":
            lib.update(commit=final.commit, lean_toolchain=final.toolchain)
    final_papers = copy.deepcopy(papers)
    for pid, paper in final_papers.items():
        if version == LEGACY_VERSION or pid in plan["affected"]:
            paper["coverage_review"]["library_commit"] = final.commit
    if version == VERSION:
        # Derive, never trust a candidate-supplied list of review bases.
        current_pins = {lib["commit"] for lib in manifest["libraries"]}
        historical = {paper["coverage_review"]["library_commit"] for paper in final_papers.values()} - current_pins
        if historical:
            manifest["coverage_review_bases"] = sorted(historical)
        else:
            manifest.pop("coverage_review_bases", None)
    artifacts = _curated_artifacts(store, changes)
    output = {**changes, **artifacts, "papers": final_papers, "manifest": manifest}
    receipt = {"format": version, "plan": plan, "plan_sha256": digest_json(plan),
               "base_digest": store.digest(), "old": old.identity(),
               "candidate": candidate.identity(), "final": final.identity(),
               "affected": plan["affected"], "reviews": reviews, "reused": reused,
               **({"relocated": relocated} if "verified_relocation" in plan else {}),
               "paper_sha256": digest_json(final_papers),
               "unit_sha256": digest_json(units),
               "domains_sha256": digest_json(output.get("domains", store.domains())),
               "manifest_sha256": digest_json(manifest),
               "artifacts_sha256": digest_json(artifacts),
               "artifact_file_sha256": {"theorem_notes.json": digest_bytes(canonical_json(artifacts["theorem_notes"])),
                                        "references.bib": digest_bytes(artifacts["references"].encode("utf-8"))}}
    manifest["transition_sha256"] = digest_json(receipt)
    return output, receipt


def verify_release_records(store: MetadataStore, receipt: dict, snapshot: Snapshot) -> None:
    """Verify staged/final curated data against the checked transition receipt."""
    if (receipt.get("format") not in {VERSION, LEGACY_VERSION} or receipt.get("plan", {}).get("format") != receipt.get("format") or receipt.get("final") != snapshot.identity()
            or _pin(store.manifest()) != snapshot.commit
            or store.manifest().get("transition_sha256") != digest_json(receipt)):
        raise ValueError("release receipt is not paired to this exact compiled snapshot")
    papers, units = read_records(store.root)
    manifest = copy.deepcopy(store.manifest())
    manifest.pop("transition_sha256", None)
    if (receipt.get("manifest_sha256") != digest_json(manifest)
            or receipt.get("artifacts_sha256") != digest_json(_curated_artifacts(store, {}))
            or receipt.get("paper_sha256") != digest_json(papers)
            or receipt.get("unit_sha256") != digest_json(units)
            or receipt.get("domains_sha256") != digest_json(store.domains())):
        raise ValueError("release records differ from checked transition receipt")
    artifact_hashes = {name: digest_bytes((store.metadata_root / name).read_bytes())
                       for name in ("theorem_notes.json", "references.bib")}
    if receipt.get("artifact_file_sha256") != artifact_hashes:
        raise ValueError("release artifact byte digest differs from checked transition receipt")
    affected = set(receipt.get("affected", {}))
    reviewed = set(receipt.get("reviews", {}))
    reused = set(receipt.get("reused", {}))
    if "verified_relocation" in receipt["plan"]:
        from .verified_relocation import schema_inventory
        checked = receipt["plan"]["verified_relocation"]["schemas"]
        if schema_inventory(store.metadata_root / "schemas/v4") != checked["candidate"]:
            raise ValueError("release schemas differ from the checked transition")
    relocated = receipt.get("relocated", {})
    if (relocated != receipt["plan"].get("relocated", {})
            or (relocated and (receipt["format"] != VERSION or not receipt["plan"].get("verified_relocation")))
            or set(relocated) & (affected | reused)):
        raise ValueError("invalid relocated Paper inventory")
    for pid, entry in relocated.items():
        if pid not in papers or digest_json(papers[pid]) != entry.get("after"):
            raise ValueError(f"relocated Paper digest mismatch: {pid}")
    if (receipt.get("plan_sha256") != digest_json(receipt.get("plan"))
            or receipt.get("plan", {}).get("affected") != receipt.get("affected")
            or affected != reviewed or affected & reused or affected | reused | set(relocated) != set(papers)):
        raise ValueError("release receipt does not account for all Papers")


def recompute_release_receipt(base: MetadataStore, store: MetadataStore,
                              old: Snapshot, candidate: Snapshot, final: Snapshot,
                              receipt: dict, *, source_artifacts: dict | None = None,
                              relocation: dict | None = None) -> None:
    """Recompute discovery and review from the prior released tree and final data."""
    verify_release_records(store, receipt, final)
    papers, units = read_records(store.root)
    for pid, paper in papers.items():
        if receipt["format"] == LEGACY_VERSION or pid in receipt["affected"]:
            paper["coverage_review"]["library_commit"] = candidate.commit
    changes = {"papers": papers, "units": units, "manifest": store.manifest(),
               "domains": store.domains(), **_curated_artifacts(store, {})}
    plan = receipt["plan"]
    _, regenerated = check_transition(base, old, candidate, changes,
                                        plan["shared_impact"], plan, receipt["reviews"], final,
                                        source_artifacts=source_artifacts, relocation=relocation)
    if regenerated != receipt:
        raise ValueError("release receipt differs from recomputed transition")


def verify_live_public_head(commit: str) -> None:
    """Production apply may target only the actual publicly available main."""
    result = subprocess.check_output(
        ["git", "ls-remote", "--exit-code", "https://github.com/quantum-atlas-ai/qatlib.git",
         "refs/heads/main"], text=True
    ).splitlines()
    if result != [f"{commit}\trefs/heads/main"]:
        raise ValueError("final compiled snapshot is not the actual Public main")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("plan", "check", "apply"):
        p = sub.add_parser(name)
        for flag in ("root", "old-registry", "old-code", "candidate-registry", "candidate-code",
                     "changes", "shared-impact", "out"):
            p.add_argument("--" + flag, type=Path, required=True)
        p.add_argument("--base-tag", required=True)
        p.add_argument("--relocation", type=Path, help="artifact roots or pinned transcript for strict module relocation verification")
        if name != "plan":
            p.add_argument("--plan", type=Path, required=True)
            p.add_argument("--reviews", type=Path, required=True)
            p.add_argument("--sources", type=Path, required=True, help="local source artifact mapping (never published)")
            p.add_argument("--final-registry", type=Path)
            p.add_argument("--final-code", type=Path)
    args = parser.parse_args(argv)
    if args.command == "apply" and not (args.final_registry and args.final_code):
        parser.error("production apply requires --final-registry and --final-code for actual Public main")
    if args.out.exists():
        raise ValueError("transition output already exists")
    store = MetadataStore.open(args.root)
    old = capture_snapshot(args.old_registry, args.old_code)
    candidate = capture_snapshot(args.candidate_registry, args.candidate_code)
    changes = read_json(args.changes)
    impact = read_json(args.shared_impact)
    relocation = read_json(args.relocation) if args.relocation else None
    if args.command == "plan":
        atomic_write(args.out, build_plan(store, old, candidate, changes, impact, base_tag=args.base_tag, relocation=relocation))
        return 0
    if bool(args.final_registry) != bool(args.final_code):
        raise ValueError("final registry and source checkout must be supplied together")
    final = capture_snapshot(args.final_registry, args.final_code) if args.final_code else candidate
    plan = read_json(args.plan)
    if (plan.get("formal_base") or {}).get("tag") != args.base_tag:
        raise ValueError("plan formal base tag mismatch")
    reviews = read_json(args.reviews)
    output, receipt = check_transition(store, old, candidate, changes, impact, plan, reviews, final,
                                       source_artifacts=read_json(args.sources), relocation=relocation)
    if args.command == "apply":
        verify_live_public_head(final.commit)
    from .proposal import _apply_transition_proposal
    preflight=_apply_transition_proposal(args.root, output, receipt, final,
                                         expected_base=plan["base_digest"], dry_run=args.command=="check",
                                         receipt_path=args.out if args.command=="apply" else None)
    if args.command=="check":
        print("Validated isolated Metadata candidate: "+preflight["candidate"])
    if args.command=="check":
        atomic_write(args.out, receipt)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Verify a reduction of the core library against immutable domain tags.

The source archive, destination, reader and module coverage are checked in
the local clones. Only content digests and portable identifiers enter a plan.
"""
from __future__ import annotations

import copy
from collections import defaultdict
from pathlib import Path
import re
import subprocess

from .common import digest_bytes, digest_json, safe_path, strict_json, validate_id
from .navigation import source
from .verified_relocation import _schemas


def require(value, message):
    if not value:
        raise ValueError(message)


def owner(module):
    parts = module.split(".")
    return parts[2] if len(parts) > 2 and parts[:2] == ["Qatlib", "Papers"] else None


def statement_groups(declarations, transferred):
    result = defaultdict(dict)
    for name, row in declarations.items():
        module = row["module"]
        if owner(module) in transferred:
            result[module][name] = row["statement_sha256"]
    return result


def check_bridges(manifest, papers, declarations):
    """A retained module covers only its exact set of old statement hashes."""
    pins = manifest.get("domain_transfers", {})
    if not pins:
        return set()
    require(not pins.keys() & (set(papers) | set(manifest.get("excluded_papers", {}))),
            "a transferred paper also has a local owner or exclusion")
    destinations = {(p["repository"], p["paper"]) for p in pins.values()}
    require(len(pins) == len(destinations), "multiple owners for a domain paper")
    actual = statement_groups(declarations, pins)
    result = set()
    for pid, item in pins.items():
        for module, expected in item["retained_modules"].items():
            require(owner(module) == pid and digest_json(actual.get(module, {})) == expected,
                    f"changed retained domain interface: {module}")
            result.add(module)
    require(actual.keys() <= result, "unregistered retained domain declarations")
    return result


def project(original, pins):
    """Change only resolved outgoing bibliographic citations."""
    result = {}
    for key, paper in original.items():
        if key in pins:
            continue
        current = copy.deepcopy(paper)
        for rel in current["relations"]:
            target = pins.get(rel["target"])
            if target:
                require(rel["kind"] == "cites" and rel.get("note"),
                        f"requires semantic review of {key}")
                rel["target"] = f"external:{target['repository']}/{target['paper']}"
        result[key] = current
    return result


def check_subset(old, new):
    require(old.toolchain == new.toolchain and old.dependency_digest == new.dependency_digest,
            "dependency changes require a new review")
    require(new.module_identities.keys() < old.module_identities.keys(),
            "expected a strict reduction of compiled modules")
    for module, identity in new.module_identities.items():
        require(old.module_identities[module] == identity, f"changed retained module: {module}")
    remaining = {f: r for f, r in old.registry["declarations"].items()
                 if r["module"] in new.module_identities}
    actual = new.registry["declarations"]
    require(remaining.keys() == actual.keys(), "retained theorem inventory differs")
    for name, row in remaining.items():
        require(row["module"] == actual[name]["module"] and row["file"] == actual[name]["file"],
                f"changed retained theorem owner: {name}")


class TaggedLibrary:
    """Read only tracked files from a clean clone of a published domain tag."""

    def __init__(self, root, repository, tag, commit):
        require(re.fullmatch(r"quantum-atlas-ai/Qatlib[A-Za-z0-9]+", repository)
                and re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag)
                and re.fullmatch(r"[a-f0-9]{40}", commit), "invalid domain pin")
        self.name = repository.split("/")[1]
        self.root = Path(root) / self.name
        self.commit = commit
        url = self.git("remote", "get-url", "origin")
        require(url.removesuffix(".git") in {"https://github.com/" + repository,
                "git@github.com:" + repository}, "wrong domain origin")
        require(self.git("rev-parse", f"refs/tags/{tag}^{{commit}}") == commit,
                f"unverified domain tag: {self.name}")
        self.clean()
        self.files = set(self.git("ls-tree", "-r", "--name-only", self.commit).splitlines())

    def git(self, *args):
        return subprocess.check_output(["git", "-C", self.root, *args], text=True).strip()

    def clean(self):
        require(self.git("rev-parse", "HEAD") == self.commit
                and not self.git("diff", "--name-only", self.commit, "--"),
                f"domain checkout differs from verified commit: {self.name}")

    def data(self, path):
        require(path in self.files, f"missing tracked transfer file: {path}")
        return safe_path(self.root, path).read_bytes()


def check_record(original, target, row, reader, declarations):
    from .transition import _fqns
    pid = original["id"]
    require(target["id"] == row["paper"] and original["source"]["sha256"] == row["source_sha256"]
            and target["source"]["sha256"] == row["target_source_sha256"],
            f"incorrect destination or edition: {pid}")
    if row["source_sha256"] != row["target_source_sha256"]:
        require(row.get("source_equivalence") and original.get("arxiv_id")
                and original["arxiv_id"] == target.get("arxiv_id"), f"unverified source editions: {pid}")
    for field in ("claims", "errata", "supplemental_results"):
        before = {x["id"] for x in original[field]}
        after = {x["id"] for x in target[field]}
        mapping = row[field]
        if field == "supplemental_results":
            after.update(row.get("external_supplemental", []))
        require(before == mapping.keys() and set(mapping.values()) <= after
                and len(set(mapping.values())) == len(mapping), f"unresolved {field}: {pid}")
    require(_fqns(original) == row["theorems"].keys(), f"incomplete evidence: {pid}")
    current = {r["fqn"]: r["statement_sha256"] for r in reader["theorems"]}
    for name, dest in row["theorems"].items():
        require(declarations[name]["statement_sha256"] == row["source_statement_sha256"][name]
                and declarations[name]["module"] == row["source_fqn_modules"][name],
                f"wrong historical statement: {name}")
        edge = row["external_fqns"].get(name)
        if edge:
            require(edge["fqn"] == dest and edge["repository"] != row["repository"],
                    f"bad external declaration: {name}")
        else:
            require(dest in current and current[dest] == row["target_statement_sha256"][dest],
                    f"unresolved theorem: {name}")


def verify(store, old, new, old_units, units, changes, original, config, base):
    from .transition import _curated_artifacts
    check_subset(old, new)
    manifest = changes["manifest"]
    pins = manifest["domain_transfers"]
    require(not store.manifest().get("domain_transfers") and pins and pins.keys() < original.keys(),
            "expected a first transfer of registered papers")
    expected = copy.deepcopy(store.manifest())
    expected["domain_transfers"] = pins
    def inventory(value):
        candidate = copy.deepcopy(value)
        candidate.pop("coverage_review_bases", None)
        candidate.pop("transition_sha256", None)
        for library in candidate["libraries"]:
            if library["namespace"] == "Qatlib":
                library.pop("commit", None)
        return candidate
    require(inventory(manifest) == inventory(expected) and units == old_units
            and changes.get("domains", store.domains()) == store.domains(),
            "unrelated catalogue changes in paper transfer")
    curated = _curated_artifacts(store, {})
    curated["theorem_notes"] = {k: v for k, v in curated["theorem_notes"].items()
                                if k in new.registry["declarations"]}
    require(curated == _curated_artifacts(store, changes), "unexpected change to bibliography or notes")
    projection = project(original, pins)
    require(projection == {**{k: v for k, v in original.items() if k not in pins}, **changes.get("papers", {})},
            "unexpected retained paper edits")
    bridges = check_bridges(manifest, projection, new.registry["declarations"])
    inventory = defaultdict(set)
    for mod in old.module_source:
        if owner(mod) in pins:
            inventory[owner(mod)].add(mod)
    removed = old.module_source.keys() - new.module_source.keys()
    require(removed | bridges == set().union(*inventory.values()) and not removed & bridges,
            "unaccounted module or non-paper deletion")
    grouped = defaultdict(dict)
    for pid, pin in pins.items():
        grouped[pin["repository"], pin["tag"], pin["commit"]][pid] = pin
    catalogs = {}
    targets = set()
    for (repo, tag, commit), rows in sorted(grouped.items()):
        require(repo not in catalogs, "multiple revisions for one domain")
        lib = TaggedLibrary(config["root"], repo, tag, commit)
        archive = "workflow/qatlib-transfer"
        raw = lib.data(f"{archive}/manifest.json")
        data = strict_json(raw)
        release = data["source_releases"][base["tag"]]
        require(data["repository"] == lib.name and data["papers"].keys() == rows.keys()
                and release["metadata"] == base["commit"] and release["qatlib"] == old.commit
                and release["declarations_sha256"] == old.registry["manifest"]["declarations_sha256"],
                f"unmatched source release: {repo}")
        catalogs[repo] = digest_bytes(raw)
        moved = {}
        for pid, pin in rows.items():
            row = data["papers"][pid]
            dst = validate_id(pin["paper"])
            src = lib.data(f"{archive}/{base['tag']}/papers/{validate_id(pid)}.json")
            target = lib.data(f"metadata/papers/{dst}.json")
            require(row["repository"] == lib.name and row["paper"] == dst
                    and digest_bytes(src) == pin["source_sha256"] == row["paired_record_sha256"]
                    and digest_bytes(target) == pin["target_sha256"] == row["target_record_sha256"]
                    and src == (store.metadata_root / "papers" / f"{pid}.json").read_bytes(),
                    f"wrong record bytes: {pid}")
            reader = strict_json(lib.data(f"metadata/reader/papers/{dst}.json"))
            check_record(original[pid], strict_json(target), row, reader, old.registry["declarations"])
            require(row["source_modules"].keys() == inventory[pid], f"incomplete module mapping: {pid}")
            for mod, dest in row["source_modules"].items():
                if mod in bridges:
                    require(mod == dest, f"retained module renamed: {mod}")
                    continue
                evidence = data["modules"][mod]
                require(mod in removed and dest.startswith(f"{lib.name}.Papers.{dst}.")
                        and dest == evidence["module"] and dest not in targets
                        and old.module_source[mod] == evidence["from_sha256"]
                        and digest_bytes(lib.data(source(dest))) == evidence["to_sha256"],
                        f"unverified module transfer: {mod}")
                moved[mod] = dest
                targets.add(dest)
        require(data["modules"].keys() == moved.keys(), f"unexpected transferred modules in {repo}")
        lib.clean()
    return projection, {"kind": "domain_transfer", "schemas": _schemas(store),
                        "catalogs": catalogs, "pins_sha256": digest_json(pins),
                        "transferred": sorted(pins), "removed_modules": len(removed),
                        "retained_modules": len(bridges)}

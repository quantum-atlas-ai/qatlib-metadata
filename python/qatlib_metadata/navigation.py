"""Mathematical navigation and exact relocation of shared declaration references."""
from __future__ import annotations

import re


MODULE = re.compile(r"(Qatlib|QatlibDev)\.(Foundations|Concepts)(\.[A-Z][A-Za-z0-9_]*){3,}")


def source(module):
    return module.replace(".", "/") + ".lean"


def evidence(paper):
    for grade in paper["coverage_claims"].values():
        yield from grade.get("covered_by", [])
    for erratum in paper["errata"]:
        yield from erratum.get("lean_evidence", [])


def navigation(units, declarations, topics, papers):
    """Return module and FQN navigation. Validate even when a module has no theorems."""
    enabled = bool(topics)
    for name, details in topics.items():
        if details["neighbor"] == name or details["neighbor"] not in topics:
            raise ValueError(f"invalid neighboring topic for {name}")
    by_module, by_fqn, targets, moves = {}, {}, {}, {}
    for uid, unit in units.items():
        topic = unit.get("topic")
        if (enabled and topic not in topics) or (not enabled and topic is not None):
            raise ValueError(f"unknown or missing topic for {uid}")
        for item in unit["modules"]:
            if not enabled:
                if "next_module" in item or "capabilities" in item:
                    raise ValueError(f"navigation without a topic for {uid}")
                continue
            module = item["module"]
            target = item.get("next_module", module)
            parts = target.split(".")
            if (not MODULE.fullmatch(target) or parts[:2] != module.split(".")[:2]
                    or item["file"] != source(module)):
                raise ValueError(f"invalid source or target for {module}")
            if ".".join(parts[2:4]) != topic:
                raise ValueError(f"module topic differs from owner for {target}")
            if module in by_module or target.casefold() in targets:
                raise ValueError(f"duplicate module or destination for {module}")
            targets[target.casefold()] = module
            row = {"unit_id": uid, "object_path": ".".join(parts[2:5])}
            if "next_module" in item:
                if target == module:
                    raise ValueError(f"redundant relocation for {module}")
                moves[item["file"]] = source(target)
                row["next_module"] = target
            by_module[module] = row
            for fqn, paths in item.get("capabilities", {}).items():
                if declarations.get(fqn, {}).get("module") != module or fqn in by_fqn:
                    raise ValueError(f"capability outside its source module: {fqn}")
                if any(address.rsplit(".", 2)[0] not in topics for address in paths):
                    raise ValueError(f"unknown capability topic for {fqn}")
                by_fqn[fqn] = paths
    if enabled:
        for fqn, decl in declarations.items():
            module = decl["module"]
            if module.split(".")[1:2] in (["Concepts"], ["Foundations"]):
                if module not in by_module or decl["file"] != source(module):
                    raise ValueError(f"missing owner or inconsistent declaration file: {fqn}")
    for pid, paper in papers.items():
        for ref in evidence(paper):
            if ref.get("next_file") != moves.get(ref.get("file")):
                raise ValueError(f"incorrect relocation for {pid} {ref['fqn']}")
    return by_module, by_fqn

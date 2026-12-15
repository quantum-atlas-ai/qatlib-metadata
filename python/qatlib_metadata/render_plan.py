"""Partition a relocation export by the notation used in the paired catalogue.

Lean expands the notation environment over the entire export batch. An unrelated
module importing QuantumInfo.ForMathlib.HermitianMat.Unitary can change how
the complex unitary group is printed. A rendering plan contains paths only.
The exporter always computes types from the newly compiled artifacts.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .declarations import read_module_list
from .navigation import source
from .store import MetadataStore


def partition(paths, inventory, batch_size):
    """Keep long and short unitary notation apart, without changing coverage."""
    if not 1 <= batch_size <= 256:
        raise ValueError("batch size must be between 1 and 256")
    records = {}
    for file in paths:
        if file in records:
            raise ValueError(f"duplicate module {file}")
        records[file] = set()
    if not records:
        raise ValueError("empty module inventory")
    for row in inventory.values():
        file = source(row.get("next_module", row["module"]))
        if file not in records:
            raise ValueError(f"missing declaration file {file}")
        for token in ("Matrix.unitaryGroup", "𝐔["):
            if token in row["statement"]:
                records[file].add(token)

    # Mix independent paths among notation users to distribute transitive
    # providers. Other modules stay in sorted contiguous batches for locality.
    modes = {"plain": [], "notation": [], "other": []}
    for file, labels in sorted(records.items()):
        if len(labels) > 1:
            raise ValueError(f"mixed unitary notation in {file}")
        mode = "notation" if "𝐔[" in labels else "plain" if labels else "other"
        modes[mode].append(file)
    groups = []
    for mode, files in modes.items():
        if mode == "notation":
            n = (len(files) + batch_size - 1) // batch_size
            groups.extend(files[i::n] for i in range(n))
        else:
            groups.extend(files[i:i + batch_size] for i in range(0, len(files), batch_size))
    return groups


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--modules", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--batch-size", type=int, default=64)
    args = parser.parse_args()
    store = MetadataStore.open(args.root)
    groups = partition(read_module_list(args.modules), store.theorems_index(), args.batch_size)
    with args.out.open("x", encoding="utf-8") as out:
        json.dump(groups, out, ensure_ascii=False, indent=2)
        out.write("\n")


if __name__ == "__main__":
    main()

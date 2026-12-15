"""Thin CLI for the shared Metadata public projection implementation."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

REPOSITORY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPOSITORY / "python"))

from qatlib_metadata.export import audit_candidate_tree, export_legacy, export_public  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", required=True, help="exact Metadata Git commit")
    parser.add_argument("--out", required=True, type=Path, help="new output directory")
    parser.add_argument("--legacy", action="store_true", help="replay the historical papers-only export")
    parser.add_argument("--public-commit", help="exact Public code commit")
    parser.add_argument("--public-repo", type=Path, help="Public repository used to verify declarations")
    parser.add_argument("--declarations", type=Path, help="JSONL declaration registry for the Public commit")
    parser.add_argument("--receipt", type=Path, help="external pairing receipt; defaults beside --out")
    parser.add_argument("--audit-candidate", type=Path, help="audit a candidate open-source tree")
    for option in ("receipt", "base", "old-registry", "old-code", "candidate-registry", "candidate-code", "sources"):
        parser.add_argument("--transition-" + option, type=Path,
                            help="checked transition evidence: " + option)
    parser.add_argument("--transition-relocation", type=Path,
                        help="local artifact roots or pinned transcript for strict module relocation verification")
    args = parser.parse_args()

    if args.audit_candidate is not None:
        result = audit_candidate_tree(args.audit_candidate)
        if not result["ready"]:
            parser.error(f"candidate tree is not ready: {result}")
        return
    if args.legacy:
        if args.transition_relocation:
            parser.error("verified module relocation requires a v4 export")
        if any(value is not None for value in (args.public_commit, args.public_repo, args.declarations, args.receipt)):
            parser.error("--legacy cannot be combined with v4 export options")
        export_legacy(REPOSITORY, args.revision, args.out)
        return
    missing = [
        name
        for name, value in (
            ("--public-commit", args.public_commit),
            ("--public-repo", args.public_repo),
            ("--declarations", args.declarations),
        )
        if value is None
    ]
    if missing:
        parser.error(f"v4 export requires {', '.join(missing)}")
    evidence = {key: getattr(args, "transition_" + key)
                for key in ("receipt", "base", "old_registry", "old_code", "candidate_registry", "candidate_code", "sources")}
    if args.transition_relocation:
        evidence["relocation"] = args.transition_relocation
    if any(evidence.values()) and not all(evidence.values()):
        parser.error("all --transition-* evidence options must be provided together")
    export_public(
        args.revision,
        args.public_commit,
        args.out,
        metadata_repo=REPOSITORY,
        public_repo=args.public_repo,
        declarations=args.declarations,
        receipt=args.receipt,
        transition=evidence if all(evidence.values()) else None,
    )


if __name__ == "__main__":
    main()

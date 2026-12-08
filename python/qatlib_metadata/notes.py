"""Backfill declaration documentation from digest-pinned Lean source ranges.

This is a migration helper for old compiled registries, not a theorem-name
heuristic. New registries export the Lean environment's docstrings directly.
"""
from collections import defaultdict
from pathlib import Path
from .common import digest_bytes


def source_docstring(row: dict, source: str) -> str | None:
    """Read a declaration's own docstring, or return None for generated ranges."""
    lines = source.splitlines()
    start = row['range']['start']['line']
    first = row['selection_range']['start']
    last = row['selection_range']['end']
    if first['line'] != last['line'] or not 1 <= start <= first['line'] <= len(lines):
        return None
    encoded = lines[first['line'] - 1].encode('utf-16-le')
    token = encoded[2 * first['char_utf16']:2 * last['char_utf16']].decode('utf-16-le', errors='replace').strip()
    # A source range can also belong to a generated extensionality lemma or
    # instance. Never transfer a parent declaration's documentation to it.
    if token.rsplit('.', 1)[-1].strip('«»') != row['fqn'].rsplit('.', 1)[-1].strip('«»'):
        return None
    header = '\n'.join(lines[start - 1:first['line']])
    offset = header.find('/--')
    if offset < 0:
        return None
    i = offset + 3
    end, depth = i, 1
    while end < len(header) and depth:
        if header[end:end + 2] == '/-':
            depth += 1
            end += 2
        elif header[end:end + 2] == '-/':
            depth -= 1
            end += 2
        else:
            end += 1
    if depth:
        return None
    return header[i:end - 2].strip() or None


def backfill_source_docstrings(root: Path | str, declarations: list[dict]) -> tuple[dict[str, str], list[str]]:
    """Use actual registry source fingerprints and return notes and unresolved FQNs."""
    root = Path(root)
    grouped = defaultdict(list)
    for decl in declarations:
        grouped[decl['file']].append(decl)
    found, missing = {}, []
    for filename, rows in grouped.items():
        path = root / filename
        if not path.resolve().is_relative_to(root.resolve()):
            raise ValueError('source path escapes repository')
        raw = path.read_bytes()
        digest = digest_bytes(raw)
        if any(row['source_sha256'] != digest for row in rows):
            raise ValueError('source digest mismatch: ' + filename)
        source = raw.decode('utf-8')
        for row in rows:
            note = source_docstring(row, source)
            if note:
                found[row['fqn']] = note
            else:
                missing.append(row['fqn'])
    return found, sorted(missing)

def load_note_overrides(meta: Path, declarations: dict) -> dict:
    """Load optional curated Notes; only exact unchanged statements may be joined."""
    import re
    from .common import read_json
    from .export import PRIVATE_REPOSITORY_RE, PRIVATE_PATH_RE
    path = meta / "theorem_notes.json"
    if not path.is_file():
        return {}
    notes = read_json(path)
    if not isinstance(notes, dict):
        raise ValueError("theorem_notes.json must be an object")
    for fqn, row in notes.items():
        if fqn not in declarations or not isinstance(row, dict) or set(row) != {"statement_sha256", "note"}:
            raise ValueError("invalid theorem note identity: " + fqn)
        statement = declarations[fqn]["statement"]
        note = row["note"]
        if row["statement_sha256"] != digest_bytes(statement.encode()):
            raise ValueError("stale theorem note statement digest: " + fqn)
        if (not isinstance(note, str) or not 8 <= len(note.strip()) <= 600
            or note.strip() == statement.strip() or not re.search(r"[A-Za-z]{2,}", note)
            or PRIVATE_REPOSITORY_RE.search(note) or PRIVATE_PATH_RE.search(note)):
            raise ValueError("invalid curated theorem note: " + fqn)
    return notes

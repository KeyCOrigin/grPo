"""Canonical artifact I/O and safe relative references."""
import hashlib
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def file_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def checked_path(root, reference):
    root = Path(root).resolve()
    target = (root / reference).resolve()
    if not target.is_relative_to(root):
        raise ValueError(f"Reference escapes artifact root: {reference}")
    return target


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def read_jsonl(path):
    with Path(path).open(encoding="utf-8") as source:
        return [json.loads(line) for line in source if line.strip()]


def atomic_write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as temporary:
        temporary.write(data)
    try:
        os.replace(temporary.name, path)
    finally:
        Path(temporary.name).unlink(missing_ok=True)


def write_json(path, value):
    atomic_write(path, canonical(value) + b"\n")


def write_jsonl(path, rows):
    atomic_write(path, b"".join(canonical(row) + b"\n" for row in rows))

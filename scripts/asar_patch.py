#!/usr/bin/env python3
"""Equal-length patcher for Electron app.asar renderer JS (Electron paywall channel).

Subcommands:
  list     --asar PATH                    list entries (path, size, offset)
  apply    --asar PATH --spec SPEC.json   apply equal-length edits, write back in place
  verify   --asar PATH --manifest MAN.json  re-read markers and confirm PATCHED
  revert   --asar PATH --manifest MAN.json  restore PATH.orig

Spec format:
{
  "edits": [
    {"id": "status", "entry": "renderer/common.js",
     "find": "<exact original substring>", "replace": "<new substring>", "count": 1}
  ]
}

Contract: each `find` must occur exactly `count` times in the entry; `len(replace) <= len(find)`;
the remainder is space-padded. Entry size is unchanged, so all other offsets in the asar stay
valid and no header/integrity rewrite is needed. Only works when Electron fuse
EnableEmbeddedAsarIntegrityValidation is 0 (check before use; see references/electron-asar.md).
"""
import argparse
import hashlib
import json
import os
import struct
import sys


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def parse_asar(asar: str):
    """Return (header dict, data_base)."""
    with open(asar, "rb") as f:
        head = f.read(16)
        if len(head) < 16:
            raise SystemExit(f"not an asar (short header): {asar}")
        _, header_pickle_size, _, json_size = struct.unpack("<4I", head)
        hdr = json.loads(f.read(json_size).decode("utf-8"))
    return hdr, 8 + header_pickle_size


def entry_node(hdr: dict, path: str) -> dict:
    node = hdr
    for part in path.split("/"):
        node = node["files"][part]
    return node


def walk_entries(node: dict, prefix: str = ""):
    for name, child in node.get("files", {}).items():
        rel = prefix + name
        if "files" in child:
            yield from walk_entries(child, rel + "/")
        else:
            yield rel, child


def entry_off(child: dict) -> int:
    """Absolute-in-asar file offset for a packed entry; unpacked entries have no offset."""
    if child.get("unpacked") or "offset" not in child:
        return -1
    return int(child["offset"])


def read_entry(asar: str, hdr: dict, base: int, entry: str):
    node = entry_node(hdr, entry)
    off = entry_off(node)
    if off < 0:
        raise SystemExit(f"entry is unpacked (lives in app.asar.unpacked, not patched in place): {entry}")
    size = int(node["size"])
    with open(asar, "rb") as f:
        f.seek(base + off)
        return f.read(size), base + off, size


def cmd_list(args) -> int:
    hdr, base = parse_asar(args.asar)
    for rel, child in walk_entries(hdr):
        off = entry_off(child)
        loc = "UNPACKED" if off < 0 else str(base + off)
        print(f"{rel}\t{child.get('size', 0)}\t{loc}")
    return 0


def _load_spec(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        spec = json.load(f)
    edits = spec.get("edits")
    if not isinstance(edits, list) or not edits:
        raise SystemExit("spec.edits must be a non-empty list")
    for e in edits:
        for k in ("id", "entry", "find", "replace"):
            if k not in e:
                raise SystemExit(f"edit missing {k!r}: {e}")
    return spec


def cmd_apply(args) -> int:
    spec = _load_spec(args.spec)
    hdr, base = parse_asar(args.asar)

    # group edits per entry so each entry is read/written once
    by_entry = {}
    for e in spec["edits"]:
        by_entry.setdefault(e["entry"], []).append(e)

    original_total = _sha256_file(args.asar)
    backup = args.asar + ".orig"
    if not os.path.exists(backup):
        with open(args.asar, "rb") as src, open(backup, "wb") as dst:
            while True:
                chunk = src.read(1 << 20)
                if not chunk:
                    break
                dst.write(chunk)

    manifest = {"asar": os.path.abspath(args.asar), "original_sha256": original_total, "edits": []}

    for entry, edits in by_entry.items():
        raw, abs_off, size = read_entry(args.asar, hdr, base, entry)
        text = raw.decode("utf-8")
        new_text = text
        for e in edits:
            n = new_text.count(e["find"])
            want = int(e.get("count", 1))
            if n != want:
                raise SystemExit(f"{e['id']}: find occurs {n} times in {entry}, expected {want}")
            if len(e["replace"]) > len(e["find"]):
                raise SystemExit(f"{e['id']}: replacement longer than find")
            pad = " " * (len(e["find"]) - len(e["replace"]))
            new_text = new_text.replace(e["find"], e["replace"] + pad)
            manifest["edits"].append(
                {
                    "id": e["id"],
                    "entry": entry,
                    "find": e["find"],
                    "replace": e["replace"],
                    "occurrences": n,
                }
            )
        if len(new_text) != len(text):
            raise SystemExit(f"{entry}: text length changed")
        new_raw = new_text.encode("utf-8")
        if len(new_raw) != size:
            raise SystemExit(f"{entry}: byte length changed")
        with open(args.asar, "r+b") as f:
            f.seek(abs_off)
            f.write(new_raw)
            f.flush()
            os.fsync(f.fileno())
        manifest["edits"][-1]["entry_sha256_after"] = _sha256_bytes(new_raw)
        print(f"applied {len(edits)} edit(s) to {entry} @ {abs_off} ({size} bytes)")

    manifest["patched_sha256"] = _sha256_file(args.asar)
    out = args.out or (args.spec + ".manifest.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)
    print(f"manifest -> {out}")
    print(f"sha256 {manifest['original_sha256']} -> {manifest['patched_sha256']}")
    return 0


def cmd_verify(args) -> int:
    with open(args.manifest, encoding="utf-8") as f:
        man = json.load(f)
    hdr, base = parse_asar(args.asar)
    ok = True
    per_entry = {}
    for e in man["edits"]:
        per_entry.setdefault(e["entry"], []).append(e)
    for entry, edits in per_entry.items():
        raw, _, _ = read_entry(args.asar, hdr, base, entry)
        text = raw.decode("utf-8")
        for e in edits:
            patched = e["replace"]
            if text.count(patched) >= 1 and text.count(e["find"]) == 0:
                print(f"{e['id']}: PATCHED ({entry})")
            else:
                print(f"{e['id']}: NOT-PATCHED ({entry}) find={text.count(e['find'])} replace={text.count(patched)}")
                ok = False
    print("sha256:", _sha256_file(args.asar))
    return 0 if ok else 1


def cmd_revert(args) -> int:
    backup = args.asar + ".orig"
    if not os.path.exists(backup):
        raise SystemExit(f"backup not found: {backup}")
    with open(backup, "rb") as src, open(args.asar, "wb") as dst:
        while True:
            chunk = src.read(1 << 20)
            if not chunk:
                break
            dst.write(chunk)
    print("reverted from", backup)
    print("sha256:", _sha256_file(args.asar))
    return 0


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main(argv) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    l = sub.add_parser("list")
    l.add_argument("--asar", required=True)
    a = sub.add_parser("apply")
    a.add_argument("--asar", required=True)
    a.add_argument("--spec", required=True)
    a.add_argument("--out", default=None)
    v = sub.add_parser("verify")
    v.add_argument("--asar", required=True)
    v.add_argument("--manifest", required=True)
    r = sub.add_parser("revert")
    r.add_argument("--asar", required=True)
    r.add_argument("--manifest", required=True)
    args = ap.parse_args(argv)
    return {"list": cmd_list, "apply": cmd_apply, "verify": cmd_verify, "revert": cmd_revert}[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

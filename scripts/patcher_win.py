#!/usr/bin/env python3
"""Manifest-driven patcher for Windows PE binaries (Native PE32 / PE32+).

Subcommands:
  build     spec.json -> manifest.json (resolves VAs via the PE section table)
  apply     write sites, back up .orig, optional signature / checksum fix
  verify    check each site holds replacement_hex
  revert    restore .orig
  selftest  offset math + full round trip on a synthetic PE32+
"""
import argparse
import hashlib
import json
import os
import struct
import sys
import tempfile

PE32_MAGIC = 0x10B
PE32P_MAGIC = 0x20B
MACHINE_NAMES = {0x014C: "x86", 0x8664: "x86_64", 0xAA64: "arm64"}


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _u16(data: bytes, off: int) -> int:
    return struct.unpack_from("<H", data, off)[0]


def _u32(data: bytes, off: int) -> int:
    return struct.unpack_from("<I", data, off)[0]


def _u64(data: bytes, off: int) -> int:
    return struct.unpack_from("<Q", data, off)[0]


def parse_pe(path: str) -> dict:
    """Headers, section table and the file offsets of the mutable PE fields."""
    with open(path, "rb") as f:
        data = f.read()
    if data[:2] != b"MZ":
        raise SystemExit(f"not a PE (no MZ header): {path}")
    lfanew = _u32(data, 0x3C)
    if data[lfanew:lfanew + 4] != b"PE\0\0":
        raise SystemExit(f"not a PE (no PE signature at {lfanew:#x}): {path}")
    coff = lfanew + 4
    machine = _u16(data, coff)
    nsec = _u16(data, coff + 2)
    opt_size = _u16(data, coff + 16)
    opt = coff + 20
    magic = _u16(data, opt)
    if magic == PE32_MAGIC:
        is64 = False
        image_base = _u32(data, opt + 28)
        sec_dir_off = opt + 128
    elif magic == PE32P_MAGIC:
        is64 = True
        image_base = _u64(data, opt + 24)
        sec_dir_off = opt + 144
    else:
        raise SystemExit(f"unknown optional header magic {magic:#x} in {path}")
    sec = opt + opt_size
    sections = []
    for i in range(nsec):
        o = sec + i * 40
        name = data[o:o + 8].split(b"\0", 1)[0].decode("ascii", "replace")
        vsize, vaddr, rsize, roff = struct.unpack_from("<IIII", data, o + 8)
        sections.append({
            "name": name, "vsize": vsize, "vaddr": vaddr,
            "rsize": rsize, "roff": roff,
        })
    return {
        "data": data,
        "is64": is64,
        "machine": machine,
        "image_base": image_base,
        "checksum_off": opt + 64,
        "security_dir_off": sec_dir_off,
        "sections": sections,
    }


def rva_to_offset(pe: dict, rva: int) -> int:
    for s in pe["sections"]:
        span = max(s["vsize"], s["rsize"])
        if s["vaddr"] <= rva < s["vaddr"] + span:
            delta = rva - s["vaddr"]
            if delta >= s["rsize"]:
                # The tail past SizeOfRawData is zero-filled at load time; nothing to patch.
                raise SystemExit(
                    f"RVA {rva:#x} is in the zero-filled tail of section {s['name']}"
                )
            return s["roff"] + delta
    raise SystemExit(f"RVA {rva:#x} is not inside any section")


def va_to_offset(pe: dict, va: int) -> int:
    rva = va - pe["image_base"]
    if rva < 0:
        raise SystemExit(f"VA {va:#x} is below ImageBase {pe['image_base']:#x}")
    return rva_to_offset(pe, rva)


def binary_path(app: str, manifest: dict) -> str:
    """`app` may be the .exe itself, or a directory holding binary_relpath."""
    if os.path.isfile(app):
        return app
    rel = manifest.get("target", {}).get("binary_relpath")
    if not rel:
        raise SystemExit("spec needs target.binary_relpath when --app is a directory")
    p = os.path.join(app, rel)
    if not os.path.isfile(p):
        raise SystemExit(f"binary not found: {p}")
    return p


def load_manifest(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        m = json.load(f)
    # schema 2 keeps this file from being read by the macOS skill's schema-1 loader.
    if m.get("schema") != 2:
        raise SystemExit(f"unsupported manifest schema: {m.get('schema')} (expected 2)")
    return m


def site_bytes(site: dict, data: bytes, off: int) -> tuple[str, str]:
    """Only raw replacements exist here: x86/x64 instructions are variable length."""
    kind = site.get("kind", "raw")
    if kind != "raw":
        raise SystemExit(f"{site['id']}: kind {kind!r} is not supported on PE; use raw")
    repl = site.get("replacement_hex")
    if not repl:
        raise SystemExit(f"{site['id']}: kind raw needs replacement_hex")
    try:
        rb = bytes.fromhex(repl)
    except ValueError:
        raise SystemExit(f"{site['id']}: replacement_hex is not valid hex")
    if not rb:
        raise SystemExit(f"{site['id']}: replacement_hex is empty")
    orig = data[off:off + len(rb)].hex()
    if orig == rb.hex():
        raise SystemExit(f"{site['id']}: replacement equals original")
    return orig, rb.hex()


def update_checksum(data: bytearray, checksum_off: int) -> None:
    """Best-effort PE checksum: 16-bit ones-complement sum + file length.

    Not verified against the Windows loader here; the loader ignores it for
    user-mode EXEs, so this stays behind --update-checksum.
    """
    data[checksum_off:checksum_off + 4] = b"\0\0\0\0"
    total = 0
    n = len(data)
    for i in range(0, n - (n % 2), 2):
        total += data[i] | (data[i + 1] << 8)
        total = (total & 0xFFFF) + (total >> 16)
    if n % 2:
        total += data[-1]
    total = (total & 0xFFFF) + (total >> 16)
    total = (total & 0xFFFF) + (total >> 16)
    total = (total & 0xFFFF) + n
    struct.pack_into("<I", data, checksum_off, total & 0xFFFFFFFF)


def cmd_build(args) -> int:
    with open(args.spec, encoding="utf-8") as f:
        spec = json.load(f)
    binp = binary_path(args.app, spec)
    pe = parse_pe(binp)
    out = {"schema": 2, "target": dict(spec["target"])}
    out["target"]["platform"] = "windows"
    out["target"]["arch"] = spec["target"].get("arch") or MACHINE_NAMES.get(
        pe["machine"], f"0x{pe['machine']:x}"
    )
    out["target"]["binary_sha256"] = sha256(binp)
    sites = []
    for site in spec.get("sites", []):
        if not site.get("id") or "va" not in site:
            raise SystemExit(f"site needs id and va: {site}")
        off = va_to_offset(pe, int(site["va"], 16))
        orig, repl = site_bytes(site, pe["data"], off)
        s = dict(site)
        s["kind"] = "raw"
        s["orig_hex"] = orig
        s["replacement_hex"] = repl
        sites.append(s)
    if not sites:
        raise SystemExit("spec has no sites")
    out["sites"] = sites
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2)
    print(f"wrote {args.out}: {len(sites)} sites, sha256={out['target']['binary_sha256']}")
    return 0


def cmd_apply(args) -> int:
    m = load_manifest(args.manifest)
    binp = binary_path(args.app, m)
    pe = parse_pe(binp)
    cur = sha256(binp)
    if cur != m["target"]["binary_sha256"]:
        # Idempotent re-run: all sites already patched is fine, anything else is not.
        for s in m["sites"]:
            off = va_to_offset(pe, int(s["va"], 16))
            n = len(bytes.fromhex(s["replacement_hex"]))
            if pe["data"][off:off + n].hex() != s["replacement_hex"]:
                raise SystemExit(
                    f"target sha256 {cur} != manifest {m['target']['binary_sha256']}"
                )
    orig = binp + ".orig"
    if not os.path.isfile(orig):
        if cur == m["target"]["binary_sha256"]:
            with open(binp, "rb") as f:
                data = f.read()
            with open(orig, "wb") as f:
                f.write(data)
            print(f"backup: {orig}")
        else:
            print("note: no backup created (binary already patched)")
    try:
        f = open(binp, "r+b")
    except PermissionError:
        raise SystemExit(
            f"cannot write {binp}: the file is in use. Close the app "
            "(including tray/background processes) and re-run."
        )
    with f:
        data = f.read()
        for s in m["sites"]:
            off = va_to_offset(pe, int(s["va"], 16))
            before, after = s["orig_hex"], s["replacement_hex"]
            n = len(bytes.fromhex(after))
            got = data[off:off + n].hex()
            if got == before:
                f.seek(off)
                f.write(bytes.fromhex(after))
                print(f"patch {s['id']:20s} VA={s['va']} off={off:#x} {before} -> {after}")
            elif got == after:
                print(f"already {s['id']:20s} VA={s['va']} off={off:#x}")
            else:
                raise SystemExit(
                    f"unexpected bytes at {s['id']} off={off:#x}: {got} "
                    f"(expected {before} or {after})"
                )
        f.seek(0)
        buf = bytearray(f.read())
        if args.strip_signature:
            struct.pack_into("<II", buf, pe["security_dir_off"], 0, 0)
            print("stripped Authenticode security directory")
        if args.update_checksum:
            update_checksum(buf, pe["checksum_off"])
            print("updated PE checksum")
        f.seek(0)
        f.write(buf)
    print("patched sha256:", sha256(binp))
    return 0


def cmd_verify(args) -> int:
    m = load_manifest(args.manifest)
    binp = binary_path(args.app, m)
    pe = parse_pe(binp)
    data = pe["data"]
    ok = True
    for s in m["sites"]:
        off = va_to_offset(pe, int(s["va"], 16))
        n = len(bytes.fromhex(s["replacement_hex"]))
        cur = data[off:off + n].hex()
        status = "PATCHED" if cur == s["replacement_hex"] else (
            "ORIGINAL" if cur == s["orig_hex"] else "UNKNOWN"
        )
        if status != "PATCHED":
            ok = False
        print(f"{status:8s} {s['id']:20s} VA={s['va']} off={off:#x} {cur}")
    print("binary sha256:", sha256(binp))
    bp = binp + ".orig"
    if os.path.isfile(bp):
        print("backup sha256:", sha256(bp))
    return 0 if ok else 1


def cmd_revert(args) -> int:
    m = load_manifest(args.manifest)
    binp = binary_path(args.app, m)
    bp = binp + ".orig"
    if not os.path.isfile(bp):
        raise SystemExit(f"no backup at {bp}")
    with open(bp, "rb") as f:
        data = f.read()
    try:
        with open(binp, "wb") as f:
            f.write(data)
    except PermissionError:
        raise SystemExit(f"cannot write {binp}: the file is in use. Close the app first.")
    print("restored:", binp)
    print("binary sha256:", sha256(binp))
    return 0


def cmd_selftest(_args) -> int:
    """Offset math + build/apply/verify/revert round trip on a synthetic PE32+."""
    e_lfanew = 0x80
    dos = bytearray(e_lfanew)
    dos[0:2] = b"MZ"
    struct.pack_into("<I", dos, 0x3C, e_lfanew)
    opt_size = 0xF0
    coff = bytearray(20)
    struct.pack_into("<HHIIIHH", coff, 0, 0x8664, 1, 0, 0, 0, opt_size, 0x22)
    opt = bytearray(opt_size)
    struct.pack_into("<H", opt, 0, PE32P_MAGIC)
    struct.pack_into("<Q", opt, 24, 0x140000000)      # ImageBase
    struct.pack_into("<I", opt, 32, 0x1000)           # SectionAlignment
    struct.pack_into("<I", opt, 36, 0x200)            # FileAlignment
    struct.pack_into("<I", opt, 56, 0x2000)           # SizeOfImage
    struct.pack_into("<I", opt, 60, 0x200)            # SizeOfHeaders
    sec = bytearray(40)
    sec[0:6] = b".text\0"
    struct.pack_into("<IIII", sec, 8, 0x1000, 0x1000, 0x1000, 0x200)
    struct.pack_into("<I", sec, 36, 0x60000020)
    image = bytearray(0x200 + 0x1000)
    image[0:e_lfanew] = dos
    image[e_lfanew:e_lfanew + 4] = b"PE\0\0"
    image[e_lfanew + 4:e_lfanew + 24] = coff
    image[e_lfanew + 24:e_lfanew + 24 + opt_size] = opt
    image[e_lfanew + 24 + opt_size:e_lfanew + 24 + opt_size + 40] = sec
    image[0x200:0x208] = b"\x90\x90\x90\x90\xc3\x00\x00\x00"

    fd, path = tempfile.mkstemp(suffix=".exe")
    with os.fdopen(fd, "wb") as f:
        f.write(image)
    try:
        pe = parse_pe(path)
        assert pe["is64"] and pe["image_base"] == 0x140000000, pe
        assert va_to_offset(pe, 0x140001000) == 0x200
        assert va_to_offset(pe, 0x140001004) == 0x204
        try:
            va_to_offset(pe, 0x140002000)
            raise AssertionError("expected zero-fill rejection")
        except SystemExit:
            pass

        spec = {
            "target": {"binary_relpath": "app.exe", "arch": "x86_64"},
            "sites": [{"id": "gate", "va": "0x140001000", "kind": "raw",
                       "replacement_hex": "b801000000c3"}],
        }
        sp = path + ".spec.json"
        mp = path + ".manifest.json"
        with open(sp, "w", encoding="utf-8") as f:
            json.dump(spec, f)
        assert cmd_build(argparse.Namespace(app=path, spec=sp, out=mp)) == 0
        m = load_manifest(mp)
        assert m["schema"] == 2 and m["target"]["platform"] == "windows"
        assert m["sites"][0]["orig_hex"] == "90909090c300", m["sites"][0]
        assert cmd_apply(argparse.Namespace(
            app=path, manifest=mp, strip_signature=True, update_checksum=True)) == 0
        assert cmd_verify(argparse.Namespace(app=path, manifest=mp)) == 0
        assert cmd_revert(argparse.Namespace(app=path, manifest=mp)) == 0
        assert cmd_verify(argparse.Namespace(app=path, manifest=mp)) == 1
        print("selftest ok")
        return 0
    finally:
        for p in (path, path + ".orig", path + ".spec.json", path + ".manifest.json"):
            if os.path.exists(p):
                os.unlink(p)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--app", required=True)
    b.add_argument("--spec", required=True)
    b.add_argument("--out", required=True)
    a = sub.add_parser("apply")
    a.add_argument("--app", required=True)
    a.add_argument("--manifest", required=True)
    a.add_argument("--strip-signature", action="store_true")
    a.add_argument("--update-checksum", action="store_true")
    for name in ("verify", "revert"):
        p = sub.add_parser(name)
        p.add_argument("--app", required=True)
        p.add_argument("--manifest", required=True)
    sub.add_parser("selftest")
    args = ap.parse_args(argv)
    return {
        "build": cmd_build,
        "apply": cmd_apply,
        "verify": cmd_verify,
        "revert": cmd_revert,
        "selftest": cmd_selftest,
    }[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""
Build the 512 MiB 4K-sector FAT32 ESP image (esp.img) and the macOS dual-boot
root image (userdata-root.img) with verified .vroot hash tables.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

MIB = 1024 * 1024
GIB = 1024 * 1024 * 1024
ESP_SIZE_MIB = 512
ESP_SIZE_BYTES = ESP_SIZE_MIB * MIB
DATA_GIB = int(os.environ.get("UNIXNU_DATA_GIB", "58"))
LOG_RESERVE_BYTES = 1 * GIB
SAFETY_MARGIN_BYTES = 4 * MIB
VROOT_BLOCK_BYTES = 4096


def verify_fat32_4k_bpb(esp_path: Path) -> dict:
    data = esp_path.read_bytes()
    if len(data) != ESP_SIZE_BYTES:
        raise RuntimeError(f"esp.img size mismatch: {len(data)} != {ESP_SIZE_BYTES}")
    bpb = data[:512]
    bps = struct.unpack_from("<H", bpb, 11)[0]
    spc = bpb[13]
    rsv = struct.unpack_from("<H", bpb, 14)[0]
    nfats = bpb[16]
    tot32 = struct.unpack_from("<I", bpb, 32)[0]
    fatsz32 = struct.unpack_from("<I", bpb, 36)[0]
    boot_sig = bpb[510:512]
    if boot_sig != b"\x55\xaa":
        raise RuntimeError(f"Invalid FAT32 boot signature: {boot_sig.hex()}")
    if bps != 4096 or spc != 1:
        raise RuntimeError(f"Expected 4K-sector FAT32 (bps=4096, spc=1), got bps={bps}, spc={spc}")
    if nfats < 1 or fatsz32 == 0 or tot32 == 0:
        raise RuntimeError(f"Invalid FAT32 BPB geometry: nfats={nfats}, fatsz32={fatsz32}, tot32={tot32}")
    data_sectors = tot32 - rsv - nfats * fatsz32
    clusters = data_sectors // spc
    if clusters < 65525:
        raise RuntimeError(f"FAT32 cluster count too small: {clusters} < 65525")
    info = {"bps": bps, "spc": spc, "rsv": rsv, "nfats": nfats, "fatsz32": fatsz32, "tot32": tot32, "clusters": clusters}
    print(f"[OK] FAT32 4K BPB verified: {info}")
    return info


def build_esp(payload_img: Path, out_esp: Path) -> None:
    if not payload_img.is_file():
        raise FileNotFoundError(f"payload.img not found: {payload_img}")

    mkfs = shutil.which("mkfs.vfat")
    if not mkfs:
        prefix = subprocess.check_output(["brew", "--prefix", "dosfstools"], text=True).strip()
        cand = Path(prefix) / "sbin" / "mkfs.vfat"
        if cand.is_file():
            mkfs = str(cand)
        else:
            raise RuntimeError("mkfs.vfat not found")

    env = dict(os.environ, MTOOLS_SKIP_CHECK="1", TZ="UTC")
    with tempfile.TemporaryDirectory(prefix="sheng-esp-") as td:
        tmp = Path(td)
        extract_dir = tmp / "extract"
        extract_dir.mkdir(parents=True, exist_ok=True)

        # Copy EFI tree out of payload.img
        subprocess.run(["mcopy", "-i", str(payload_img), "-s", "-m", "::/EFI", str(extract_dir)], env=env, check=True)
        efi_dir = extract_dir / "EFI"
        unixnu_toml = efi_dir / "UniXNU" / "unixnu.toml"
        payloads_dir = efi_dir / "UniXNU" / "Payloads"
        if not unixnu_toml.is_file():
            raise RuntimeError(f"Missing {unixnu_toml}")

        toml_text = unixnu_toml.read_text(encoding="utf-8")
        if 'default = "xnu"' not in toml_text:
            raise RuntimeError('unixnu.toml missing default = "xnu"')
        # Ensure the default id = "xnu" entry does NOT carry data-reset=
        entries = toml_text.split("[[entry]]")
        found_xnu = False
        for ent in entries[1:]:
            if 'id = "xnu"' in ent:
                found_xnu = True
                if "data-reset=" in ent:
                    raise RuntimeError('Default id = "xnu" entry unexpectedly contains data-reset=')
        if not found_xnu:
            raise RuntimeError('unixnu.toml missing [[entry]] with id = "xnu"')

        # Verify required payload files exist
        required_exact = ["kernel.macho", "kernel.macho.adt", "kernel.macho.trustcache", "kernel.macho.gpuaddon", "kernel.macho.vroot", "scratch-data.img"]
        for fname in required_exact:
            p = payloads_dir / fname
            if not p.is_file() or p.stat().st_size == 0:
                raise RuntimeError(f"Missing or empty payload file: {p}")
        print(f"[OK] Verified EFI/UniXNU/unixnu.toml and all {len(required_exact)} required payload files")

        # Write sharky-boot.cfg
        cfg = extract_dir / "sharky-boot.cfg"
        cfg.write_text("default=HyperOS\ntimeout=5\nlang=zh\nremember_last=1\n", encoding="utf-8")

        # Create 512 MiB zeroed image and format as 4K-sector FAT32
        out_esp.parent.mkdir(parents=True, exist_ok=True)
        with out_esp.open("wb") as f:
            f.truncate(ESP_SIZE_BYTES)
        subprocess.run([mkfs, "-F", "32", "-S", "4096", "-s", "1", "-n", "SHENGESP", str(out_esp)], check=True)
        verify_fat32_4k_bpb(out_esp)

        # Populate ESP via mcopy
        subprocess.run(["mcopy", "-i", str(out_esp), "-s", "-Q", "-m", str(efi_dir), "::/"], env=env, check=True)
        subprocess.run(["mcopy", "-i", str(out_esp), "-Q", "-m", str(cfg), "::/"], env=env, check=True)

        # Re-verify BPB and listing after writes
        verify_fat32_4k_bpb(out_esp)
        listing = subprocess.check_output(["mdir", "-i", str(out_esp), "::/EFI/UniXNU/Payloads"], env=env, text=True)
        print("=== mdir ::/EFI/UniXNU/Payloads ===")
        print(listing)
        for fname in required_exact:
            if fname.lower() not in listing.lower() and fname.split(".")[0].lower() not in listing.lower():
                raise RuntimeError(f"File {fname} missing in ESP listing")
        root_listing = subprocess.check_output(["mdir", "-i", str(out_esp), "::/"], env=env, text=True)
        print("=== mdir ::/ ===")
        print(root_listing)


def build_vroot_and_root_img(unixnu_dir: Path, device_dir: Path, work_dir: Path, macos_part_bytes: int, out_dir: Path) -> None:
    sys.path.insert(0, str(unixnu_dir / "scripts"))
    from unixnu import cli
    from unixnu.config import Context
    from unixnu.ipsw import Ipsw
    from unixnu.userdata import disk_blocks, image_size

    args = cli.parser().parse_args(["build", "userdata", "-D", str(device_dir), "--os", "macos-27"])
    ctx = Context(args)
    source = Ipsw(ctx)
    policies_dir = device_dir / "scripts" / "policies" / "macos-27.3-26C5035r"

    windows = ctx.board["userdata"]["windows"]
    window_names = [w["name"] for w in windows]
    print(f"Configured windows: {window_names}")
    for required_name in ("OS", "SystemOS", "App"):
        if required_name not in window_names:
            raise RuntimeError(f"Missing expected window {required_name} in {window_names}")

    vroot_dir = out_dir / "_vroot_tmp"
    vroot_dir.mkdir(parents=True, exist_ok=True)
    object_args = []

    for w in windows:
        name = w["name"]
        comp = w["component"]
        header_path = policies_dir / name / "manifest.header.bin"
        if not header_path.is_file():
            raise FileNotFoundError(f"Missing policy header: {header_path}")
        hdr = header_path.read_bytes()
        if len(hdr) != 544 or hdr[:8] != b"VROOT01\x00":
            raise RuntimeError(f"Invalid manifest header for {name}: len={len(hdr)}, magic={hdr[:8]!r}")
        expected_image_sha = hdr[56:88]
        expected_table_sha = hdr[88:120]

        dmg = source.disk_image(comp)
        size = image_size(dmg)
        print(f"Hashing {name} ({dmg.name}, {size} bytes) into {name}.vroot ...")

        vroot_path = vroot_dir / f"{name}.vroot"
        img_hash = hashlib.sha256()
        tbl_hash = hashlib.sha256()
        buf = bytearray()
        total_read = 0
        blocks_hashed = 0

        with vroot_path.open("wb") as vf:
            for chunk in disk_blocks(dmg, size):
                img_hash.update(chunk)
                total_read += len(chunk)
                buf.extend(chunk)
                while len(buf) >= VROOT_BLOCK_BYTES:
                    d = hashlib.sha256(buf[:VROOT_BLOCK_BYTES]).digest()
                    del buf[:VROOT_BLOCK_BYTES]
                    tbl_hash.update(d)
                    vf.write(d)
                    blocks_hashed += 1
            if buf:
                d = hashlib.sha256(buf).digest()
                tbl_hash.update(d)
                vf.write(d)
                blocks_hashed += 1

        if total_read != size:
            raise RuntimeError(f"{name}: read {total_read} != expected {size}")
        if img_hash.digest() != expected_image_sha:
            raise RuntimeError(
                f"{name}: image_sha256 mismatch!\n"
                f"  got:      {img_hash.hexdigest()}\n"
                f"  expected: {expected_image_sha.hex()}"
            )
        if tbl_hash.digest() != expected_table_sha:
            raise RuntimeError(
                f"{name}: vroot table_hash mismatch!\n"
                f"  got:      {tbl_hash.hexdigest()}\n"
                f"  expected: {expected_table_sha.hex()}"
            )
        print(f"[OK] {name}.vroot verified ({blocks_hashed} blocks, {vroot_path.stat().st_size} bytes)")
        object_args.extend(["--object", f"{name}.vroot={vroot_path}"])

    # Run unixnu build userdata
    cmd = [sys.executable, str(unixnu_dir / "unixnu"), "build", "userdata", "-D", str(device_dir), "--os", "macos-27", *object_args]
    print(f"Running: {' '.join(cmd)}")
    subprocess.run(cmd, cwd=str(unixnu_dir), check=True)

    # Clean up temporary .vroot files immediately
    shutil.rmtree(vroot_dir, ignore_errors=True)

    report_path = work_dir / "userdata" / "userdata-root.json"
    img_path = work_dir / "userdata" / "userdata-root.img"
    if not report_path.is_file() or not img_path.is_file():
        raise RuntimeError(f"Missing userdata build output in {work_dir / 'userdata'}")

    report = json.loads(report_path.read_text(encoding="utf-8"))
    if len(report.get("windows", [])) != 3:
        raise RuntimeError(f"Expected 3 windows, got {len(report.get('windows', []))}")
    if len(report.get("objects", [])) != 3:
        raise RuntimeError(f"Expected 3 objects, got {len(report.get('objects', []))}")

    image_bytes = int(report["image_bytes"])
    required_total = image_bytes + DATA_GIB * GIB + LOG_RESERVE_BYTES + SAFETY_MARGIN_BYTES
    print(f"Root image bytes:   {image_bytes} ({image_bytes / GIB:.3f} GiB)")
    print(f"Required total:     {required_total} ({required_total / GIB:.3f} GiB)")
    print(f"macos part bytes:   {macos_part_bytes} ({macos_part_bytes / GIB:.3f} GiB)")
    if required_total >= macos_part_bytes:
        raise RuntimeError("Root image + 90 GiB Data + 1 GiB log reserve exceeds macOS partition capacity!")
    print(f"[OK] Headroom inside macos partition: {(macos_part_bytes - required_total) / GIB:.3f} GiB")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--mode", choices=("esp", "root", "both"), default="both")
    ap.add_argument("--unixnu", type=Path, required=True)
    ap.add_argument("--device", type=Path, required=True)
    ap.add_argument("--work-dir", type=Path, required=True)
    ap.add_argument("--macos-part-bytes", type=int, required=True)
    ap.add_argument("--out-esp", type=Path, required=True)
    args = ap.parse_args()

    if args.mode in ("esp", "both"):
        build_esp(args.work_dir / "payload" / "payload.img", args.out_esp)
    if args.mode in ("root", "both"):
        build_vroot_and_root_img(args.unixnu, args.device, args.work_dir, args.macos_part_bytes, args.out_esp.parent)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

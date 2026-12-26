#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""
Patch UniXNU-sheng v1.0.0 + ShengUfs (d9cdb02c) to prefer GPT partition "macos"
over "userdata" for dual-boot HyperOS + macOS on Xiaomi Pad 6S Pro (sheng).

Also compiles and runs:
  1. Upstream ShengUfs/tests/RootLayout.cpp (after patching)
  2. A dedicated dual-partition C++ host test verifying that when both
     "userdata" (ext4/F2FS) and "macos" (SHNGROOT) exist, "macos" is selected
     and duplicate "macos" or duplicate "userdata" partitions are rejected.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import tempfile
from pathlib import Path


ROOT_LAYOUT_OLD = """  static const char wanted[] = "userdata";
  bool found = false;
  for (uint32_t index = 0; index < count; index++) {
    const uint8_t *entry = gScratch + index * 128;
    if (!rootEntryUsed (entry)) continue;
    uint64_t entryFirst = le64 (entry + 32), entryLast = le64 (entry + 40);
    if (entryFirst < first || entryLast < entryFirst || entryLast > last) {
      *why = "GPT partition bounds";
      return false;
    }
    for (uint32_t prior = 0; prior < index; ++prior) {
      const uint8_t *other = gScratch + prior * 128;
      if (rootEntryUsed (other) && entryFirst <= le64 (other + 40) && le64 (other + 32) <= entryLast) {
        *why = "GPT partition overlap";
        return false;
      }
    }
    bool match = true;
    for (unsigned c = 0; c < sizeof (wanted); c++) {
      if (entry[56 + 2 * c] != static_cast<uint8_t> (wanted[c]) || entry[57 + 2 * c] != 0) {
        match = false;
        break;
      }
    }
    if (match) {
      if (found) {
        *why = "duplicate userdata partition";
        return false;
      }
      layout->userdataFirst = le64 (entry + 32);
      layout->userdataLast = le64 (entry + 40);
      found = true;
    }
  }
  if (!found || layout->userdataLast < layout->userdataFirst) {
    *why = "no userdata partition";
    return false;
  }"""

ROOT_LAYOUT_NEW = """  static const char wantedMacos[] = "macos";
  static const char wantedUserdata[] = "userdata";
  bool foundMacos = false, foundUserdata = false;
  uint64_t macosFirst = 0, macosLast = 0;
  uint64_t userdataFirst = 0, userdataLast = 0;
  for (uint32_t index = 0; index < count; index++) {
    const uint8_t *entry = gScratch + index * 128;
    if (!rootEntryUsed (entry)) continue;
    uint64_t entryFirst = le64 (entry + 32), entryLast = le64 (entry + 40);
    if (entryFirst < first || entryLast < entryFirst || entryLast > last) {
      *why = "GPT partition bounds";
      return false;
    }
    for (uint32_t prior = 0; prior < index; ++prior) {
      const uint8_t *other = gScratch + prior * 128;
      if (rootEntryUsed (other) && entryFirst <= le64 (other + 40) && le64 (other + 32) <= entryLast) {
        *why = "GPT partition overlap";
        return false;
      }
    }
    bool matchMacos = true, matchUserdata = true;
    for (unsigned c = 0; c < sizeof (wantedMacos); c++) {
      if (entry[56 + 2 * c] != static_cast<uint8_t> (wantedMacos[c]) || entry[57 + 2 * c] != 0) {
        matchMacos = false;
        break;
      }
    }
    for (unsigned c = 0; c < sizeof (wantedUserdata); c++) {
      if (entry[56 + 2 * c] != static_cast<uint8_t> (wantedUserdata[c]) || entry[57 + 2 * c] != 0) {
        matchUserdata = false;
        break;
      }
    }
    if (matchMacos) {
      if (foundMacos) {
        *why = "duplicate macos partition";
        return false;
      }
      macosFirst = entryFirst;
      macosLast = entryLast;
      foundMacos = true;
    }
    if (matchUserdata) {
      if (foundUserdata) {
        *why = "duplicate userdata partition";
        return false;
      }
      userdataFirst = entryFirst;
      userdataLast = entryLast;
      foundUserdata = true;
    }
  }
  if (foundMacos) {
    layout->userdataFirst = macosFirst;
    layout->userdataLast = macosLast;
  } else if (foundUserdata) {
    layout->userdataFirst = userdataFirst;
    layout->userdataLast = userdataLast;
  } else {
    *why = "no macos or userdata partition";
    return false;
  }
  if (layout->userdataLast < layout->userdataFirst) {
    *why = "invalid root partition range";
    return false;
  }"""

SOURCE_STORAGE_OLD = '  if (!native_ufs_part_find("userdata", &lun, &part, &partBlocks)) { printf("ufsbench: no userdata\\n"); return; }'
SOURCE_STORAGE_NEW = '  if (!native_ufs_part_find("macos", &lun, &part, &partBlocks) && !native_ufs_part_find("userdata", &lun, &part, &partBlocks)) { printf("ufsbench: no macos or userdata\\n"); return; }'

DUAL_TEST_CPP = r"""// SPDX-License-Identifier: BSD-2-Clause-Patent
#define OPENSSL_SUPPRESS_DEPRECATED
#include <openssl/sha.h>
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include "../RootDiagnostics.h"
using IOReturn = uint32_t;
constexpr IOReturn kIOReturnSuccess = 0;
constexpr unsigned kDataMax = 131072;
static UfsRootDiagnostics gRootDiagnostic;
static uint8_t header[4096], entries[16384], block_userdata[4096], block_macos[4096];
static uint64_t gUserdataLba = 8, gMacosLba = 200;
static IOReturn hostRead4k(uint8_t, uint64_t lba, uint32_t blocks, void *out) {
  if (lba == 1 && blocks == 1) memcpy(out, header, 4096);
  else if (lba == 2 && blocks <= 4) memcpy(out, entries, blocks * 4096);
  else if (lba == gUserdataLba && blocks == 1) memcpy(out, block_userdata, 4096);
  else if (lba == gMacosLba && blocks == 1) memcpy(out, block_macos, 4096);
  else { assert(false && "unexpected LBA read"); }
  return 0;
}
#include "../RootLayout.h"
static void put32(uint8_t *p, uint32_t v) { for (unsigned i = 0; i < 4; ++i) p[i] = uint8_t(v >> (i * 8)); }
static void put64(uint8_t *p, uint64_t v) { for (unsigned i = 0; i < 8; ++i) p[i] = uint8_t(v >> (i * 8)); }
static void set_part(unsigned idx, uint8_t id, uint64_t fl, uint64_t ll, const char *name) {
  uint8_t *e = entries + idx * 128;
  memset(e, 0, 128);
  e[0] = id; e[16] = id;
  put64(e + 32, fl); put64(e + 40, ll);
  for (unsigned i = 0; name[i]; ++i) e[56 + 2 * i] = uint8_t(name[i]);
}
static void rehash() {
  SHA256(block_macos, 4064, block_macos + 4064);
  put32(header + 88, rootCrc32(entries, 32 * 128));
  put32(header + 16, rootCrc32(header, 92, true));
}
static void init_gpt() {
  memset(header, 0, sizeof(header));
  memset(entries, 0, sizeof(entries));
  memset(block_userdata, 0, sizeof(block_userdata));
  memset(block_macos, 0, sizeof(block_macos));
  memcpy(header, "EFI PART", 8);
  put32(header + 8, 0x10000); put32(header + 12, 92);
  put64(header + 24, 1); put64(header + 32, 511); put64(header + 40, 6); put64(header + 48, 506);
  put64(header + 72, 2); put32(header + 80, 32); put32(header + 84, 128);
  // HyperOS userdata with ext4 magic (not SHNGROOT)
  block_userdata[1080] = 0x53; block_userdata[1081] = 0xef;
  // macOS partition with valid SHNGROOT manifest
  memcpy(block_macos, "SHNGROOT", 8);
  put32(block_macos + 8, 1); put32(block_macos + 12, 1); put64(block_macos + 16, 65536);
  uint8_t *w = block_macos + 24;
  strcpy(reinterpret_cast<char *>(w), "OS");
  put64(w + 32, 4096); put64(w + 40, 8192); put32(w + 48, 512); put32(w + 52, 1);
}
int main() {
  // 1. userdata first, macos second -> selects macos
  init_gpt();
  set_part(0, 1, 8, 199, "userdata");
  set_part(1, 2, 200, 506, "macos");
  rehash();
  RootLayout layout; const char *why = nullptr;
  assert(findRootLayout(&layout, &why));
  assert(layout.userdataFirst == 200 && layout.userdataLast == 506);
  assert(layout.manifestStatus == 0 && layout.windows == 1);

  // 2. macos first, userdata second -> still selects macos
  init_gpt();
  set_part(0, 2, 200, 506, "macos");
  set_part(1, 1, 8, 199, "userdata");
  rehash();
  assert(findRootLayout(&layout, &why));
  assert(layout.userdataFirst == 200 && layout.userdataLast == 506);
  assert(layout.manifestStatus == 0);

  // 3. duplicate macos -> rejected
  init_gpt();
  set_part(0, 1, 8, 100, "userdata");
  set_part(1, 2, 101, 200, "macos");
  set_part(2, 3, 201, 300, "macos");
  rehash();
  assert(!findRootLayout(&layout, &why));
  assert(strcmp(why, "duplicate macos partition") == 0);

  // 4. duplicate userdata even when macos present -> rejected
  init_gpt();
  set_part(0, 1, 8, 100, "userdata");
  set_part(1, 2, 101, 200, "userdata");
  set_part(2, 3, 201, 300, "macos");
  rehash();
  assert(!findRootLayout(&layout, &why));
  assert(strcmp(why, "duplicate userdata partition") == 0);

  // 5. neither macos nor userdata -> rejected
  init_gpt();
  set_part(0, 1, 8, 100, "other");
  rehash();
  assert(!findRootLayout(&layout, &why));

  puts("PASS: dual-partition test (userdata+macos prefers macos, order-independent, rejects duplicates/missing)");
  return 0;
}
"""


def replace_exact(path: Path, old: str, new: str, label: str) -> None:
    text = path.read_text(encoding="utf-8")
    count = text.count(old)
    if count != 1:
        raise RuntimeError(f"{label}: expected 1 match in {path}, found {count}")
    path.write_text(text.replace(old, new, 1), encoding="utf-8")
    print(f"[OK] Patched {label}: {path}")


def run_host_tests(sheng_ufs_dir: Path) -> None:
    openssl_prefix = subprocess.check_output(["brew", "--prefix", "openssl@3"], text=True).strip()
    inc = os.path.join(openssl_prefix, "include")
    lib = os.path.join(openssl_prefix, "lib")
    tests_dir = sheng_ufs_dir / "tests"
    with tempfile.TemporaryDirectory(prefix="root-layout-test-") as td:
        tmp = Path(td)
        # 1. Upstream RootLayout.cpp test
        bin1 = tmp / "test_root_layout"
        subprocess.run(
            ["clang++", "-std=c++17", "-O2", f"-I{inc}", f"-L{lib}",
             str(tests_dir / "RootLayout.cpp"), "-lcrypto", "-o", str(bin1)],
            check=True,
        )
        subprocess.run([str(bin1)], check=True)

        # 2. Dedicated dual-partition test (written under tests_dir temporarily so ../RootLayout.h resolves)
        dual_src = tests_dir / "_DualPartitionRootLayoutTest.cpp"
        bin2 = tmp / "test_dual_layout"
        try:
            dual_src.write_text(DUAL_TEST_CPP, encoding="utf-8")
            subprocess.run(
                ["clang++", "-std=c++17", "-O2", f"-I{inc}", f"-L{lib}",
                 str(dual_src), "-lcrypto", "-o", str(bin2)],
                check=True,
            )
            subprocess.run([str(bin2)], check=True)
        finally:
            dual_src.unlink(missing_ok=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--device", type=Path, required=True, help="Path to UniXNU-sheng checkout")
    ap.add_argument("--skip-tests", action="store_true")
    args = ap.parse_args()

    sheng_ufs = args.device / "drivers" / "ShengUfs"
    root_layout = sheng_ufs / "RootLayout.h"
    source_storage = args.device / "package" / "SourceStorage.cpp"

    replace_exact(root_layout, ROOT_LAYOUT_OLD, ROOT_LAYOUT_NEW, "RootLayout.h")
    replace_exact(source_storage, SOURCE_STORAGE_OLD, SOURCE_STORAGE_NEW, "SourceStorage.cpp")

    if not args.skip_tests:
        run_host_tests(sheng_ufs)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

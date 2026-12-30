#!/usr/bin/env python3
"""Apply dual-boot edits to the UniXNU-sheng v1.1.2 checkout for sheng HyperOS+macOS dual-boot.

  * [userdata] first_lba/last_lba -> dedicated macOS GPT partition [43746816, 64007162]
    (10 MiB-owned table, 4096-byte LBAs). This is what `unixnu build userdata` uses
    to size userdata-root.img and what the kernel's VerifiedRoot windows read.
  * payload.runtime.data_gib -> validated 210 -> 58 GiB, to fit the 76.96 GiB macos partition
    (root ~16.4 GiB + Data + 1 GiB log reserve + margin).
  * macOS kernel_args: drop "aks-sls=3", "aks-keybag=1" -> "aks-keybag=0" (hardware-tested
    Apple Account sign-in workaround from UniXNU-sheng issue #350).
    (leave aks-data-identity=1 to preserve AKS identity keys across boots)
"""
import argparse
import re
from pathlib import Path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--device', type=Path, required=True)
    ap.add_argument('--data-gib', type=str, default='58')
    a = ap.parse_args()
    data_gib = int(a.data_gib)
    p = a.device / 'board.toml'
    s = p.read_text(encoding='utf-8')

    # [userdata] geometry: the macos dedicated partition
    s2, n = re.subn(r'("first_lba"\s*=\s*)3094592\b', r'\g<1>43746816', s, count=1)
    assert n == 1, 'first_lba 3094592 not found'
    s = s2
    s2, n = re.subn(r'("last_lba"\s*=\s*)64007162\b', r'\g<1>64007162', s, count=1)
    assert n == 1
    s = s2

    # data_gib (macos runtime) 210 -> requested
    s2, n = re.subn(r'("data_gib"\s*=\s*)210\b', r'\g<1>' + str(data_gib), s, count=1)
    assert n == 1, 'data_gib 210 not found'
    s = s2

    # macOS kernel args within the single quoted kernel_args line that contains aks-keybag=1
    lines = s.splitlines(keepends=True)
    hit = 0
    for i, line in enumerate(lines):
        if line.lstrip().startswith('"kernel_args" = [') and '"aks-keybag=1"' in line:
            assert hit == 0
            assert line.count('"aks-sls=3", ') == 1 and line.count('"aks-keybag=1"') == 1, 'aks tokens unexpected'
            nl = line.replace('"aks-sls=3", ', '').replace('"aks-keybag=1"', '"aks-keybag=0"')
            lines[i] = nl
            hit += 1
    assert hit == 1, 'kernel_args line not found'
    s = ''.join(lines)

    p.write_text(s, encoding='utf-8')
    print(f'[OK] board.toml: userdata -> [43746816, 64007162], data_gib={data_gib}, aks-keybag=0, aks-sls removed')


if __name__ == '__main__':
    main()

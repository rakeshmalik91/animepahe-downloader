"""Generate a PyInstaller ``--version-file`` from the release date.

    python packaging/make_version_info.py --product my-idm --date 2026.12.13 \\
        --out build/version-my-idm.txt

The file version is the release date itself (YYYY.MM.DD.0), which fits the
four numeric fields of VSVersionInfo. The date is the release identity in
this project's scheme (tag YYYY.MM.DD), so the executable's Properties >
Details matches the release it was built for.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--product", required=True, help="Display/internal product name")
    parser.add_argument("--date", required=True, help="Release date, YYYY.MM.DD")
    parser.add_argument("--out", required=True, help="Version file to write")
    args = parser.parse_args(argv)

    parts = args.date.split(".")
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        parser.error(f"--date must be YYYY.MM.DD, got {args.date!r}")
    nums = [int(part) for part in parts] + [0]
    file_ver = ", ".join(str(n) for n in nums)
    exe_name = f"{args.product}.exe"
    text = f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers=({file_ver}),
    prodvers=({file_ver}), mask=0x3f,
    flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('FileDescription', '{args.product}'),
      StringStruct('FileVersion', '{args.date}'),
      StringStruct('InternalName', '{args.product}'),
      StringStruct('OriginalFilename', '{exe_name}'),
      StringStruct('ProductName', '{args.product}'),
      StringStruct('ProductVersion', '{args.date}')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ])
"""
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())

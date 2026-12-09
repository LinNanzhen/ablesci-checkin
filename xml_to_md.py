#!/usr/bin/env python3
"""Convert Europe PMC JATS XML (out/xml/*.xml) to Markdown via pandoc.

Fallback for PMC articles whose PDF is not in the OA package subset.
Keeps section structure, tables and references; images are not extracted.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--xml", default="out/xml")
    ap.add_argument("--out", default="out/markdown")
    args = ap.parse_args()

    if not shutil.which("pandoc"):
        print("pandoc not found")
        return 1

    src = Path(args.xml)
    out_root = Path(args.out)
    out_root.mkdir(parents=True, exist_ok=True)
    results = []
    for xml in sorted(src.glob("*.xml")):
        outdir = out_root / xml.stem
        outdir.mkdir(parents=True, exist_ok=True)
        md = outdir / "markdown.md"
        proc = subprocess.run(
            ["pandoc", "-f", "jats", "-t", "gfm", "--wrap=none", str(xml), "-o", str(md)],
            capture_output=True, text=True,
        )
        ok = md.exists() and md.stat().st_size > 500
        results.append({"slug": xml.stem, "ok": ok, "bytes": md.stat().st_size if ok else 0,
                        "err": proc.stderr[-200:]})
        print(xml.stem, "OK" if ok else "FAIL", md.stat().st_size if ok else 0)
    (out_root.parent / "xml2md_results.json").write_text(
        json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())

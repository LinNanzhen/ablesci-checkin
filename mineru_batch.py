#!/usr/bin/env python3
"""Batch PDF -> Markdown via MinerU (pdf-mineru-extract skill).

Reads out/pdfs/*.pdf, writes out/markdown/<slug>/markdown.md (+ images/).
Uses MINERU_TOKEN when present; otherwise falls back to the token-free flash
channel (<=10 MB, <=20 pages, text only) and records what still needs a token.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path


def run_one(parse_pdf: Path, pdf: Path, outdir: Path, flash: bool, timeout: int) -> dict:
    cmd = [sys.executable, str(parse_pdf), str(pdf), "--output", str(outdir)]
    if flash:
        cmd.append("--flash")
    else:
        cmd.append("--no-sdk")
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    md = outdir / "markdown.md"
    if not md.exists():
        alt = list(outdir.glob("*.md"))
        if alt:
            md = alt[0]
    ok = md.exists() and md.stat().st_size > 200
    return {
        "ok": ok,
        "returncode": proc.returncode,
        "markdown": str(md) if ok else None,
        "bytes": md.stat().st_size if ok else 0,
        "tail": re.sub(r"\s+", " ", (proc.stdout or "")[-400:]),
        "err": re.sub(r"\s+", " ", (proc.stderr or "")[-400:]),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pdfs", default="out/pdfs")
    ap.add_argument("--out", default="out/markdown")
    ap.add_argument("--skill", default="mineru-skill")
    ap.add_argument("--timeout", type=int, default=240)
    ap.add_argument("--only", default=None)
    args = ap.parse_args()

    parse_pdf = Path(args.skill) / "scripts" / "parse_pdf.py"
    if not parse_pdf.exists():
        print("missing", parse_pdf)
        return 1
    token = os.environ.get("MINERU_TOKEN", "").strip()
    print("token", "present" if token else "absent -> flash fallback")

    pdf_dir = Path(args.pdfs)
    out_root = Path(args.out)
    out_root.mkdir(parents=True, exist_ok=True)
    results = []
    only = {x.strip() for x in args.only.split(",") if x.strip()} if args.only else None

    for pdf in sorted(pdf_dir.glob("*.pdf")):
        slug = pdf.stem
        if only and slug.split("_", 1)[0] not in only and slug not in only:
            continue
        outdir = out_root / slug
        if (outdir / "markdown.md").exists():
            results.append({"slug": slug, "ok": True, "markdown": str(outdir / "markdown.md"),
                            "bytes": (outdir / "markdown.md").stat().st_size, "cached": True})
            print(slug, "cached")
            continue
        size_mb = pdf.stat().st_size / 1e6
        use_flash = not token
        print(slug, f"{size_mb:.1f} MB", "flash" if use_flash else "vlm")
        try:
            res = run_one(parse_pdf, pdf, outdir, use_flash, args.timeout)
        except subprocess.TimeoutExpired:
            res = {"ok": False, "returncode": -1, "err": "timeout"}
        res["slug"] = slug
        res["size_mb"] = round(size_mb, 1)
        print(slug, "OK" if res["ok"] else "FAIL", res.get("bytes"),
              (res.get("err") or "")[:200], (res.get("tail") or "")[:300])
        results.append(res)

    (Path(args.out).parent / "mineru_results.json").write_text(
        json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    ok = sum(1 for r in results if r.get("ok"))
    print(f"summary ok={ok}/{len(results)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

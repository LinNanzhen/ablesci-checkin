#!/usr/bin/env python3
"""Fetch included papers: lawful OA first, then report 科研通 request cost.

Phase 1 tries open-access / publisher PDFs from the runner's clean network.
Phase 2 asks 科研通 for the minimum bounty of each remaining DOI.
It never posts a 求助 unless --create is given, and never prints secrets.
"""

import argparse
import json
import re
import ssl
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

import ablesci_checkin as ac

BASE = "https://www.ablesci.com"
UA = ac.UA
EMAIL = "research@example.org"


def _ctx():
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def _get(url, dest=None, timeout=60):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_ctx()) as r:
            data = r.read()
            if dest is None:
                return r.status, data
            dest.write_bytes(data)
            return r.status, data
    except Exception as exc:
        return 0, str(exc).encode()


def _json(url):
    code, data = _get(url)
    try:
        return json.loads(data)
    except Exception:
        return None


def _is_pdf(path):
    return path.exists() and path.stat().st_size > 20000 and path.read_bytes()[:5] == b"%PDF-"


def oa_candidates(doi, journal):
    urls = []
    work = _json("https://api.openalex.org/works/https://doi.org/" + doi)
    if work:
        for loc in work.get("locations") or []:
            if (loc or {}).get("pdf_url"):
                urls.append(loc["pdf_url"])
    up = _json(f"https://api.unpaywall.org/v2/{doi}?email={EMAIL}")
    if up:
        for loc in up.get("oa_locations") or []:
            for key in ("url_for_pdf", "url"):
                if loc.get(key):
                    urls.append(loc[key])
    suffix = doi.split("/", 1)[1] if "/" in doi else doi
    j = journal.lower()
    if "frontiers" in j:
        urls.append(f"https://www.frontiersin.org/articles/{doi}/pdf")
    if "nature communications" in j:
        urls.append(f"https://www.nature.com/articles/{suffix}.pdf")
    if any(k in j for k in ("springer", "discover oncology", "cell biology and toxicology")):
        urls.append(f"https://link.springer.com/content/pdf/{doi}.pdf")
    if "research square" in j:
        m = re.search(r"rs-(\d+)", doi)
        if m:
            urls.append(f"https://www.researchsquare.com/article/rs-{m.group(1)}/v1.pdf")
    if "biorxiv" in j:
        urls.append(f"https://www.biorxiv.org/content/{doi}v1.full.pdf")
    seen, out = set(), []
    for u in urls:
        if u and u not in seen:
            seen.add(u)
            out.append(u)
    return out


def slug(p):
    t = re.sub(r"[^A-Za-z0-9]+", "-", p["title"])[:50].strip("-")
    return f"{p['n']:02d}_{t}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--papers", default="papers.json")
    ap.add_argument("--out", default="out")
    ap.add_argument("--config", default=None)
    ap.add_argument("--env", default=None)
    ap.add_argument("--create", action="store_true", help="actually post 求助 (spends points)")
    ap.add_argument("--max-points", type=int, default=0, help="refuse requests above this bounty")
    args = ap.parse_args()

    papers = json.loads(Path(args.papers).read_text(encoding="utf-8"))
    out = Path(args.out)
    (out / "pdfs").mkdir(parents=True, exist_ok=True)
    accounts = ac.load_accounts(args)
    if not accounts:
        print("no account configured")
        return 1
    ac.register_account_secrets(accounts)
    ac.mask_actions_secrets()
    session = ac.AbleSciSession(accounts[0].cookie)
    home = session.request(BASE + "/user/home")
    if home.status != 200 or ac.looks_like_login_html(home.body):
        ok, msg = session.login(accounts[0].email, accounts[0].password)
        print("login", ok, msg)
        if not ok:
            return 2
        home = session.request(BASE + "/user/home")
    m = re.search(r'id="point-has"[^>]*>(\d+)', home.body) or re.search(r"剩余(\d+)积分", home.body)
    print("session_ok points", m.group(1) if m else "unknown")

    manifest = []
    for p in papers:
        entry = dict(p)
        dest = out / "pdfs" / (slug(p) + ".pdf")
        if _is_pdf(dest):
            entry["status"] = "cached"
            manifest.append(entry)
            print(p["n"], "cached")
            continue
        for url in oa_candidates(p["doi"], p["journal"]):
            code, _ = _get(url, dest)
            if _is_pdf(dest):
                entry.update(status="oa", source=url, bytes=dest.stat().st_size)
                print(p["n"], "OA", dest.stat().st_size, url[:90])
                break
            dest.unlink(missing_ok=True)
        else:
            q = session.request(
                BASE + "/assist/query-lowest-point?doi=" + urllib.parse.quote(p["doi"], safe="")
            )
            try:
                point = json.loads(q.body).get("point")
            except Exception:
                point = None
            entry.update(status="needs_request", min_point=point)
            print(p["n"], "needs_request min_point", point)
            # duplicate check only; does not create anything
            check = session.request(
                BASE + "/assist/check-before-assist-create?"
                + urllib.parse.urlencode({"doi": p["doi"], "title": p["title"]})
            )
            entry["duplicate_check"] = check.body[:200]
        manifest.append(entry)
        time.sleep(1)

    (out / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    oa = sum(1 for e in manifest if e["status"] in {"oa", "cached"})
    need = [e for e in manifest if e["status"] == "needs_request"]
    total = sum(e.get("min_point") or 0 for e in need)
    print(f"summary oa={oa} needs_request={len(need)} min_point_total={total}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Fetch included papers: lawful OA first, then report 科研通 request cost.

Phase 1 tries open-access / publisher PDFs from the runner's clean network:
  * doi.org landing page -> <meta name="citation_pdf_url">
  * Unpaywall / OpenAlex locations
  * Europe PMC -> PMC Open Access package (tgz) -> PDF
  * publisher-specific patterns (Frontiers, Nature, MDPI, bioRxiv, Springer)
Phase 2 asks 科研通 for the minimum bounty of each remaining DOI.
It never posts a 求助 unless --create is given, and never prints secrets.
"""

import argparse
import io
import json
import re
import ssl
import sys
import tarfile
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


def _get_bytes(url, timeout=90, referer=None):
    headers = {"User-Agent": UA, "Accept": "application/pdf,*/*;q=0.8"}
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout, context=_ctx()) as r:
        return r.status, r.read(), r.geturl()


def _get(url, dest=None, timeout=90, referer=None):
    try:
        code, data, final = _get_bytes(url, timeout=timeout, referer=referer)
    except Exception as exc:
        return 0, str(exc).encode()
    if dest is not None:
        dest.write_bytes(data)
    return code, data


def _json(url):
    code, data = _get(url)
    try:
        return json.loads(data)
    except Exception:
        return None


def _is_pdf(path):
    try:
        return path.exists() and path.stat().st_size > 20000 and path.read_bytes()[:5] == b"%PDF-"
    except Exception:
        return False


# ------------------------------------------------------------------ OA 路线


def citation_pdf_url(doi):
    """Follow doi.org and read the publisher's citation_pdf_url meta tag."""
    try:
        code, data, final = _get_bytes("https://doi.org/" + doi, timeout=60)
    except Exception:
        return []
    html_text = data.decode("utf-8", "replace")
    urls = []
    for pattern in (
        r'<meta[^>]+name=["\']citation_pdf_url["\'][^>]+content=["\']([^"\']+)',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']citation_pdf_url["\']',
    ):
        for m in re.finditer(pattern, html_text, re.I):
            urls.append(urllib.parse.urljoin(final, m.group(1)))
    # MDPI / Frontiers sometimes only expose a download link in the page body.
    for m in re.finditer(r'href=["\']([^"\']+\.pdf(?:\?[^"\']*)?)["\']', html_text, re.I):
        urls.append(urllib.parse.urljoin(final, m.group(1)))
    return urls


def epmc_pmcid(doi):
    q = urllib.parse.quote(f'DOI:"{doi}"')
    payload = _json(
        "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
        f"?query={q}&format=json&resultType=core"
    )
    for rec in ((payload or {}).get("resultList") or {}).get("result", []):
        if rec.get("pmcid"):
            return rec["pmcid"]
    return None


def pmc_oa_pdf(pmcid, dest):
    """Download the PMC Open Access package and extract the first PDF."""
    try:
        code, data, _ = _get_bytes(
            f"https://www.ncbi.nlm.nih.gov/pmc/utils/oa/oa.fcgi?id={pmcid}", timeout=60
        )
    except Exception:
        return None
    xml_text = data.decode("utf-8", "replace")
    match = re.search(r'<link[^>]+format="tgz"[^>]+href="([^"]+)"', xml_text)
    if not match:
        return None
    href = match.group(1).replace("ftp://", "https://")
    try:
        code, blob, _ = _get_bytes(href, timeout=180)
    except Exception:
        return None
    try:
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tar:
            for member in tar.getmembers():
                if member.name.lower().endswith(".pdf"):
                    handle = tar.extractfile(member)
                    if handle:
                        dest.write_bytes(handle.read())
                        return href
    except Exception:
        return None
    return None


def biorxiv_pdf(doi):
    payload = _json(f"https://api.biorxiv.org/details/biorxiv/{doi}")
    urls = []
    for rec in ((payload or {}).get("collection") or []):
        version = rec.get("version") or "1"
        urls.append(f"https://www.biorxiv.org/content/{doi}v{version}.full.pdf")
        published = rec.get("published")
        if published and published != "NA":
            urls.extend(citation_pdf_url(published))
    return urls


def oa_candidates(doi, journal, published_doi=None):
    urls = []
    urls.extend(citation_pdf_url(doi))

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
    if "nature" in j or "communications" in j:
        urls.append(f"https://www.nature.com/articles/{suffix}.pdf")
    if any(k in j for k in ("springer", "discover oncology", "cell biology and toxicology")):
        urls.append(f"https://link.springer.com/content/pdf/{doi}.pdf")
    if "research square" in j:
        m = re.search(r"rs-(\d+)", doi)
        if m:
            urls.append(f"https://www.researchsquare.com/article/rs-{m.group(1)}/v1.pdf")
    if "biorxiv" in j:
        urls.extend(biorxiv_pdf(doi))
    if published_doi:
        urls.extend(citation_pdf_url(published_doi))
        suffix2 = published_doi.split("/", 1)[1] if "/" in published_doi else published_doi
        if "s41586" in suffix2 or "s41467" in suffix2 or "s41598" in suffix2:
            urls.append(f"https://www.nature.com/articles/{suffix2}.pdf")

    seen, out = set(), []
    for u in urls:
        if u and u not in seen:
            seen.add(u)
            out.append(u)
    return out


def epmc_xml(pmcid, dest):
    """Save the Europe PMC JATS full text; converted to Markdown later."""
    try:
        code, data, _ = _get_bytes(
            f"https://www.ebi.ac.uk/europepmc/webservices/rest/{pmcid}/fullTextXML",
            timeout=120,
        )
    except Exception:
        return None
    if b"<article" not in data[:2000]:
        return None
    dest.write_bytes(data)
    return str(dest)


def try_oa(doi, journal, dest, xml_dir=None, published_doi=None):
    """Try every lawful OA route.

    Returns (source_url, status, attempts) where status is oa/xml_only/none.
    """
    attempts = []

    # PMC Open Access package first: most reliable on a clean runner.
    pmcid = epmc_pmcid(doi)
    if pmcid:
        src = pmc_oa_pdf(pmcid, dest)
        if src and _is_pdf(dest):
            attempts.append({"url": src, "ok": True})
            return src, "oa", attempts
        attempts.append({"url": f"pmc-package:{pmcid}", "ok": False})
        dest.unlink(missing_ok=True)
        for url in (
            f"https://pmc.ncbi.nlm.nih.gov/articles/{pmcid}/pdf/",
            f"https://europepmc.org/articles/{pmcid}?pdf=render",
        ):
            code, _ = _get(url, dest)
            ok = _is_pdf(dest)
            attempts.append({"url": url, "status": code, "ok": ok})
            if ok:
                return url, "oa", attempts
            dest.unlink(missing_ok=True)

    for url in oa_candidates(doi, journal, published_doi=published_doi):
        for attempt in range(2):
            code, _ = _get(url, dest, referer="https://doi.org/" + doi)
            ok = _is_pdf(dest)
            attempts.append({"url": url, "status": code,
                             "bytes": dest.stat().st_size if ok else 0, "ok": ok,
                             "attempt": attempt + 1})
            if ok:
                return url, "oa", attempts
            dest.unlink(missing_ok=True)
            if attempt == 0:
                time.sleep(4)

    # Last resort: keep the JATS full text so it can still become Markdown.
    if pmcid and xml_dir is not None:
        xml_path = xml_dir / (dest.stem + ".xml")
        saved = epmc_xml(pmcid, xml_path)
        if saved:
            attempts.append({"url": f"europepmc-xml:{pmcid}", "ok": True})
            return saved, "xml_only", attempts

    return None, "none", attempts


def slug(p):
    if p.get("slug"):
        return p["slug"]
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
    ap.add_argument("--only", default=None, help="comma separated paper numbers")
    args = ap.parse_args()

    papers = json.loads(Path(args.papers).read_text(encoding="utf-8"))
    if args.only:
        keep = {int(x) for x in args.only.split(",") if x.strip()}
        papers = [p for p in papers if p["n"] in keep]
    out = Path(args.out)
    (out / "pdfs").mkdir(parents=True, exist_ok=True)
    (out / "xml").mkdir(parents=True, exist_ok=True)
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
        source, kind, attempts = try_oa(
            p["doi"], p["journal"], dest,
            xml_dir=out / "xml", published_doi=p.get("published_doi"),
        )
        entry["attempts"] = attempts
        if kind == "oa":
            entry.update(status="oa", source=source, bytes=dest.stat().st_size)
            print(p["n"], "OA", dest.stat().st_size, source[:110])
        elif kind == "xml_only":
            entry.update(status="xml_only", source=source)
            print(p["n"], "XML only ->", source)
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

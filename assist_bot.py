#!/usr/bin/env python3
"""科研通 文献求助机器人：发求助 → 轮询应助 → 下载 PDF。

只做三件事，全部通过你本人账号的登录态：
  probe     打印 /assist/create 表单字段与“我的求助”入口（不花积分）
  create    按 papers.json 逐条发求助，悬赏默认 10 积分
  download  轮询自己的求助，文件到位后下载到 out/pdfs/

设计约束：
  * 默认 --dry-run，只有显式 --yes 才会真正发求助（花积分）；
  * 每条求助之间 sleep，避免触发风控；
  * 不打印 Cookie / 密码，Actions 里额外 ::add-mask::；
  * 只访问 www.ablesci.com。
"""

from __future__ import annotations

import argparse
import html.parser
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

import ablesci_checkin as ac

BASE = "https://www.ablesci.com"


# ------------------------------------------------------------------ 表单解析


class FormParser(html.parser.HTMLParser):
    """Collect the fields of the form whose action contains `needle`."""

    def __init__(self, needle: str = "/assist/create"):
        super().__init__()
        self.needle = needle
        self.in_form = False
        self.fields: list[dict] = []
        self.action = ""
        self._current_select = None

    def handle_starttag(self, tag, attrs):
        attrs = {k: (v or "") for k, v in attrs}
        if tag == "form":
            action = attrs.get("action", "")
            self.in_form = self.needle in action or not action
            if self.in_form:
                self.action = action
            return
        if not self.in_form:
            return
        if tag == "input":
            name = attrs.get("name")
            if not name:
                return
            self.fields.append({
                "tag": "input",
                "name": name,
                "value": attrs.get("value", ""),
                "type": attrs.get("type", "text"),
                "checked": "checked" in attrs,
            })
        elif tag == "select":
            self._current_select = {"tag": "select", "name": attrs.get("name", ""),
                                    "value": "", "options": []}
            self.fields.append(self._current_select)
        elif tag == "option" and self._current_select is not None:
            self._current_select["options"].append(
                (attrs.get("value", ""), "selected" in attrs)
            )
        elif tag == "textarea":
            name = attrs.get("name")
            if name:
                self.fields.append({"tag": "textarea", "name": name, "value": ""})

    def handle_endtag(self, tag):
        if tag == "form":
            self.in_form = False
        elif tag == "select":
            self._current_select = None

    def defaults(self) -> dict:
        data = {}
        for f in self.fields:
            if f["tag"] == "select":
                chosen = next((v for v, sel in f["options"] if sel), None)
                if chosen is None and f["options"]:
                    chosen = f["options"][0][0]
                data[f["name"]] = chosen or ""
            elif f["tag"] == "input" and f["type"] in ("checkbox", "radio"):
                if f["checked"]:
                    data[f["name"]] = f["value"] or "on"
            elif f["tag"] == "input" and f["type"] == "submit":
                continue
            else:
                data[f["name"]] = f["value"]
        return data


def parse_form(body: str, needle: str = "/assist/create") -> FormParser:
    parser = FormParser(needle)
    try:
        parser.feed(body)
    except Exception:
        pass
    return parser


# ------------------------------------------------------------------ 登录


def open_session(args):
    accounts = ac.load_accounts(args)
    if not accounts:
        raise SystemExit("没有可用账号：请在 Secrets 里配置 ABLESCI_ACCOUNTS_JSON")
    ac.register_account_secrets(accounts)
    ac.mask_actions_secrets()
    acc = accounts[0]
    session = ac.AbleSciSession(acc.cookie)
    home = session.request(BASE + "/user/home")
    if home.status != 200 or ac.looks_like_login_html(home.body):
        ok, msg = session.login(acc.email, acc.password)
        print("login", ok, msg)
        if not ok:
            raise SystemExit(2)
        home = session.request(BASE + "/user/home")
    balance = points_balance(session)
    print("session_ok points", balance if balance is not None else "unknown")
    return session, home.body


def points_balance(session):
    page = session.request(BASE + "/my/point")
    for pat in (
        r'id="point-has"[^>]*>\s*(\d+)',
        r"(?:当前积分|剩余积分|积分余额|可用积分)[^0-9]{0,30}(\d+)",
        r"(\d+)\s*积分",
    ):
        m = re.search(pat, page.body)
        if m:
            return m.group(1)
    return None


# ------------------------------------------------------------------ probe


def cmd_probe(session, home_body, out: Path):
    out.mkdir(parents=True, exist_ok=True)
    (out / "home.html").write_text(home_body, encoding="utf-8")

    point_page = session.request(BASE + "/my/point")
    (out / "my_point.html").write_text(point_page.body, encoding="utf-8")
    print("point_page", point_page.status, "balance", points_balance(session))

    links = sorted(set(re.findall(r'href="(/[^"#?]*(?:求助|assist|paper)[^"]*)"', home_body)))
    print("home_links", links[:20])

    create = session.request(BASE + "/assist/create")
    (out / "create.html").write_text(create.body, encoding="utf-8")
    form = parse_form(create.body)
    print("create_status", create.status, "action", form.action or "/assist/create")
    print("fields", json.dumps(
        [{"name": f["name"], "type": f.get("type", f["tag"]),
          "value": (f.get("value") or "")[:40]} for f in form.fields],
        ensure_ascii=False))

    # discover the "my requests" page from the home page
    for candidate in ("/user/assist", "/assist/my", "/user/paper", "/user/home"):
        page = session.request(BASE + candidate)
        if page.status == 200 and not ac.looks_like_login_html(page.body):
            (out / (candidate.strip("/").replace("/", "_") + ".html")).write_text(
                page.body, encoding="utf-8")
            ids = sorted(set(re.findall(r'/assist/detail\?id=([A-Za-z0-9]+)', page.body)))
            print("page", candidate, page.status, "detail_ids", ids[:10])
    return 0


# ------------------------------------------------------------------ create


FIELD_ALIASES = {
    "title": ["Assist[title]", "title", "paper_title"],
    "doi": ["Assist[doi]", "doi"],
    "url": ["Assist[url]", "url", "link"],
    "point": ["Assist[point]", "point", "points"],
    "note": ["Assist[note]", "note", "remark"],
    "remark": ["Assist[remark]"],
    "type": ["Assist[type]", "type"],
    "suppl": ["Assist[suppl]"],
}


def fill_form(defaults: dict, paper: dict, points: int) -> dict:
    data = dict(defaults)
    values = {
        "title": paper.get("title", ""),
        "doi": paper.get("doi", ""),
        "url": "https://doi.org/" + paper.get("doi", ""),
        "point": str(points),
        "note": "用于口腔虚拟细胞综述的文献精读，仅个人阅读，不外传。",
        "remark": "",
        "type": "1",
        "suppl": "0",
    }
    for key, aliases in FIELD_ALIASES.items():
        for alias in aliases:
            if alias in data:
                data[alias] = values[key]
                break
    return data


def csrf_token(body: str) -> str:
    for pat in (
        r'<meta[^>]*name=["\']csrf-token["\'][^>]*content=["\']([^"\']+)',
        r'<meta[^>]*content=["\']([^"\']+)["\'][^>]*name=["\']csrf-token["\']',
    ):
        m = re.search(pat, body, re.I)
        if m:
            return m.group(1)
    return ""


def cmd_create(session, papers, out: Path, points: int, yes: bool, only=None):
    create = session.request(BASE + "/assist/create")
    form = parse_form(create.body)
    defaults = form.defaults()
    action = form.action or "/assist/create"
    token = csrf_token(create.body)
    print("create_form", create.status, "fields", list(defaults), "csrf", bool(token))

    results = []
    for p in papers:
        if only and p["n"] not in only:
            continue
        data = fill_form(defaults, p, points)
        print(p["n"], "would_post", {k: (v[:60] if isinstance(v, str) else v)
                                     for k, v in data.items() if k in
                                     ("title", "doi", "point", "journal", "year")})
        if not yes:
            results.append({"n": p["n"], "status": "dry_run"})
            continue
        payload = dict(data)
        if token:
            payload["_csrf"] = token
        dup = session.request(
            BASE + "/assist/check-before-assist-create?"
            + urllib.parse.urlencode({"doi": p["doi"], "title": p["title"]}))
        try:
            dup_payload = json.loads(dup.body)
        except Exception:
            dup_payload = None
        if isinstance(dup_payload, dict) and str(dup_payload.get("code")) not in ("0", "None"):
            print(p["n"], "skip_duplicate", str(dup_payload.get("msg"))[:100])
            results.append({"n": p["n"], "status": "duplicate",
                            "msg": dup_payload.get("msg")})
            continue
        resp = session.request(action, method="POST", data=payload,
                               extra_headers={"Referer": BASE + "/assist/create",
                                              "X-CSRF-Token": token})
        try:
            payload = json.loads(resp.body.strip())
        except Exception:
            payload = {"code": None, "msg": re.sub(r"\s+", " ", resp.body)[:200]}
        print(p["n"], "create_resp", payload.get("code"), str(payload.get("msg"))[:120])
        results.append({"n": p["n"], "status": "posted" if str(payload.get("code")) == "0" else "failed",
                        "code": payload.get("code"), "msg": payload.get("msg")})
        time.sleep(8)

    (out / "create_results.json").write_text(
        json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    return 0


# ------------------------------------------------------------------ download


def my_requests(session, home_body: str) -> list[str]:
    ids = []
    for candidate in ("/my/assist-my", "/user/home"):
        page = session.request(BASE + candidate)
        if page.status == 200 and not ac.looks_like_login_html(page.body):
            ids.extend(re.findall(r'/assist/detail\?id=([A-Za-z0-9]+)', page.body))
    seen, out = set(), []
    for i in ids:
        if i not in seen:
            seen.add(i)
            out.append(i)
    return out


def fetch_binary(session, url, referer=None, timeout=180):
    """Raw bytes, no UTF-8 decode (PDFs must not go through _read)."""
    headers = dict(session.base_headers)
    if referer:
        headers["Referer"] = referer
    headers["Accept"] = "application/pdf,*/*;q=0.8"
    req = urllib.request.Request(url, headers=headers)
    with session.opener.open(req, timeout=timeout) as r:
        return r.status, r.read(), {str(k).lower(): str(v) for k, v in r.headers.items()}


def download_file(session, fid, dest: Path):
    """科研通两段式下载：进度页取 config → 申请令牌 → 拉文件。"""
    try:
        _, page_raw, page_headers = fetch_binary(
            session, BASE + f"/assist/download?id={fid}", timeout=60)
    except Exception as exc:
        return False, f"page_error:{type(exc).__name__}"
    if page_raw[:5] == b"%PDF-":
        dest.write_bytes(page_raw)
        return True, "direct"
    page = type("P", (), {"body": page_raw.decode("utf-8", "replace")})()
    m = re.search(r"const config\s*=\s*(\{.*?\});", page.body, re.S)
    if not m:
        return False, "no_config"
    try:
        cfg = json.loads(m.group(1))
    except Exception:
        return False, "bad_config"
    token = csrf_token(page.body)
    data = {
        "type": "assistFile",
        "id": cfg.get("hashid", fid),
        "channel": "normal",
        "highspeed": "0",
        "fallback": "0",
        "file_server": str(cfg.get("defaultServerId") or "2"),
        "remove_sensitive": "1",
    }
    try:
        tok = session.request(
            BASE + cfg.get("tokenUrl", "/file/request-download-token"), method="POST", data=data,
            extra_headers={"Referer": BASE + f"/assist/download?id={fid}", "X-CSRF-Token": token},
            timeout=90,
        )
    except Exception as exc:
        return False, f"token_error:{type(exc).__name__}"
    try:
        payload = json.loads(tok.body.strip())
    except Exception:
        return False, f"token_not_json:{tok.status}"
    if str(payload.get("code")) != "0" or not payload.get("data"):
        return False, f"token_reject:{str(payload.get('msg'))[:80]}"
    info = payload["data"]
    host = info.get("host", "")
    url = host if host.startswith("http") else BASE + host
    sep = "&" if "?" in url else "?"
    url = f"{url}{sep}token={urllib.parse.quote(info.get('token', ''))}"
    try:
        status, raw, got_headers = fetch_binary(
            session, url, referer=BASE + f"/assist/download?id={fid}", timeout=300)
    except Exception as exc:
        return False, f"file_error:{type(exc).__name__}"
    if raw[:5] != b"%PDF-":
        return False, f"not_pdf:{got_headers.get('content-type')}:{status}"
    dest.write_bytes(raw)
    return True, info.get("output_filename", "")


def _safe(session, url, **kw):
    try:
        return session.request(url, **kw)
    except Exception as exc:
        print("req_error", url.split("?")[0], type(exc).__name__)
        return None


def cmd_download(session, home_body, papers, out: Path, only=None):
    pdf_dir = out / "pdfs"
    pdf_dir.mkdir(parents=True, exist_ok=True)
    if only:
        papers = [p for p in papers if p["n"] in only]
    wanted = {re.sub(r"\W+", "", p["title"].lower()): p for p in papers}
    results = []
    for rid in my_requests(session, home_body):
        detail = _safe(session, BASE + f"/assist/detail?id={rid}", timeout=60)
        if detail is None:
            continue
        body = detail.body
        title_m = re.search(r"<title>(.*?)</title>", body, re.S)
        title = re.sub(r"\s+", " ", title_m.group(1)).replace(" - 科研通", "").strip() if title_m else ""
        clean_title = re.sub(r"^【[^】]+】", "", title)
        paper = wanted.get(re.sub(r"\W+", "", clean_title.lower()))
        if not paper:
            print(rid, "| skip (不在 14 篇清单)", clean_title[:50])
            continue
        file_ids = re.findall(r'class="assist-file-id"[^>]*value="([A-Za-z0-9]+)"', body)
        if not file_ids:
            file_ids = re.findall(r'value="([A-Za-z0-9]+)"[^>]*class="assist-file-id"', body)
        print(rid, "|", clean_title[:60], "| files", file_ids)
        if not file_ids:
            results.append({"request": rid, "title": title, "n": paper["n"], "status": "waiting"})
            continue
        dest = pdf_dir / (paper.get("slug", f"{paper['n']:02d}") + ".pdf")
        ok, note = False, ""
        for fid in file_ids:
            ok, note = download_file(session, fid, dest)
            print("   ", "saved" if ok else "blocked", dest.name, note)
            if ok:
                break
        results.append({"request": rid, "title": title, "n": paper["n"],
                        "status": "downloaded" if ok else "blocked",
                        "file": dest.name if ok else None, "note": note})
    (out / "download_results.json").write_text(
        json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    print("summary downloaded", sum(1 for r in results if r["status"] == "downloaded"),
          "of", len(results))
    return 0


# ------------------------------------------------------------------ main


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["probe", "create", "download"])
    ap.add_argument("--papers", default="papers.json")
    ap.add_argument("--out", default="out")
    ap.add_argument("--config", default=None)
    ap.add_argument("--env", default=None)
    ap.add_argument("--points", type=int, default=10)
    ap.add_argument("--only", default=None)
    ap.add_argument("--yes", action="store_true", help="真正发求助（会花积分）")
    args = ap.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    session, home_body = open_session(args)

    if args.command == "probe":
        return cmd_probe(session, home_body, out)

    papers = json.loads(Path(args.papers).read_text(encoding="utf-8"))
    only = {int(x) for x in args.only.split(",")} if args.only else None
    if args.command == "create":
        return cmd_create(session, papers, out, args.points, args.yes, only)
    return cmd_download(session, home_body, papers, out, only)


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Probe v4: validate the CSRF mechanism on a read-only endpoint. No create."""

import argparse
import json
import re
import sys

import ablesci_checkin as ac

BASE = "https://www.ablesci.com"
DOI = "10.1111/cpr.70203"


def csrf(body):
    for pat in (
        r'<meta[^>]*name=["\']csrf-token["\'][^>]*content=["\']([^"\']+)',
        r'<meta[^>]*content=["\']([^"\']+)["\'][^>]*name=["\']csrf-token["\']',
        r'name=["\']_csrf["\'][^>]*value=["\']([^"\']+)',
    ):
        m = re.search(pat, body, re.I)
        if m:
            return m.group(1)
    return ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=None)
    ap.add_argument("--env", default=None)
    args = ap.parse_args()
    accounts = ac.load_accounts(args)
    if not accounts:
        return 1
    ac.register_account_secrets(accounts)
    ac.mask_actions_secrets()
    acc = accounts[0]
    session = ac.AbleSciSession(acc.cookie)
    home = session.request(BASE + "/user/home")
    if home.status != 200 or ac.looks_like_login_html(home.body):
        ok, msg = session.login(acc.email, acc.password)
        print("login", ok, msg)
        if not ok:
            return 2
    create = session.request(BASE + "/assist/create")
    token = csrf(create.body)
    print("create", create.status, "csrf_len", len(token))
    payload = {"title": "test", "doi": DOI, "url": "", "point": "10"}
    r1 = session.request(BASE + "/assist/check-before-assist-create", method="POST",
                         data={**payload, "_csrf": token},
                         extra_headers={"X-CSRF-Token": token, "Referer": BASE + "/assist/create"})
    print("with_both", r1.status, re.sub(r"\s+", " ", r1.body)[:250])
    r2 = session.request(BASE + "/assist/check-before-assist-create", method="POST",
                         data=payload,
                         extra_headers={"X-CSRF-Token": token, "Referer": BASE + "/assist/create"})
    print("header_only", r2.status, re.sub(r"\s+", " ", r2.body)[:250])
    # JSON body variant
    body = json.dumps(payload).encode()
    req_headers = {"Content-Type": "application/json", "X-CSRF-Token": token,
                   "Referer": BASE + "/assist/create"}
    import urllib.request
    req = urllib.request.Request(BASE + "/assist/check-before-assist-create", data=body,
                                 headers={**session.base_headers, **req_headers}, method="POST")
    try:
        with session.opener.open(req, timeout=30) as r:
            print("json", r.status, re.sub(r"\s+", " ", r.read().decode("utf-8", "replace"))[:250])
    except Exception as exc:
        print("json_err", type(exc).__name__, str(exc)[:120])
    return 0


if __name__ == "__main__":
    sys.exit(main())

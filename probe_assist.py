#!/usr/bin/env python3
"""Dry-run probe v2: read the 求助 form options and submit handler. No POST."""

import argparse
import re
import sys

import ablesci_checkin as ac


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default=None)
    parser.add_argument("--env", default=None)
    args = parser.parse_args()

    accounts = ac.load_accounts(args)
    if not accounts:
        print("no account configured")
        return 1
    ac.register_account_secrets(accounts)
    ac.mask_actions_secrets()
    acc = accounts[0]
    session = ac.AbleSciSession(acc.cookie)
    home = session.request("https://www.ablesci.com/user/home")
    if home.status != 200 or ac.looks_like_login_html(home.body):
        if not (acc.email and acc.password):
            return 2
        ok, msg = session.login(acc.email, acc.password)
        print("login_ok", ok, msg)
        if not ok:
            return 2

    create = session.request("https://www.ablesci.com/assist/create")
    print("create", create.status, len(create.body))
    print("csrf_meta", bool(re.search(r'name=["\']csrf-token["\']', create.body)))
    for m in re.finditer(r"<meta[^>]*csrf[^>]*>", create.body, re.I):
        print("csrf_tag_len", len(m.group(0)))
    for tag in re.findall(r"<(?:input|select|textarea)\b[^>]*>", create.body):
        name = re.search(r'name=["\']([^"\']+)', tag)
        if not name:
            continue
        kind = re.search(r'type=["\']([^"\']+)', tag)
        value = re.search(r'value=["\']([^"\']*)', tag)
        ph = re.search(r'placeholder=["\']([^"\']*)', tag)
        val = value.group(1) if value else ""
        if (kind and kind.group(1) == "hidden") or "csrf" in name.group(1).lower():
            val = f"<len {len(val)}>"
        print("field", name.group(1), kind.group(1) if kind else "", "value=", val[:60],
              "ph=", (ph.group(1) if ph else "")[:40])
    # print radio option labels nearby
    for m in re.finditer(r'name=["\']Assist\[(type|suppl)\]["\'][^>]*value=["\']([^"\']*)', create.body):
        s = max(0, m.start() - 40); e = min(len(create.body), m.end() + 120)
        snippet = re.sub(r"\s+", " ", create.body[s:e])
        print("radio", m.group(1), m.group(2), "|", snippet[:160])
    # submit handler / ajax
    for m in re.finditer(r"(assist-create-form|Assist\[doi\])", create.body):
        s = max(0, m.start() - 300); e = min(len(create.body), m.start() + 1500)
        block = create.body[s:e]
        if "ajax" in block or "submit" in block or "url:" in block:
            print("JS_BLOCK", re.sub(r"\s+", " ", block)[:1200])
            break
    for path in sorted(set(re.findall(r"['\"](/assist/[a-z\-]+)['\"]", create.body))):
        print("endpoint", path)
    return 0


if __name__ == "__main__":
    sys.exit(main())

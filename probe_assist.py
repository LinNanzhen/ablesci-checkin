#!/usr/bin/env python3
"""Dry-run probe for 科研通 文献求助.

Logs in with the configured account, reads the current points balance and dumps
the field names of the 求助 form. It never posts a request and never prints
cookies, passwords or page bodies. Safe to run with the Actions secret.
"""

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
    print("label", acc.label)
    print("has_cookie", bool(acc.cookie), "has_password", bool(acc.email and acc.password))

    session = ac.AbleSciSession(acc.cookie)
    home = session.request("https://www.ablesci.com/user/home")
    print("home", home.status, len(home.body))
    if home.status != 200 or ac.looks_like_login_html(home.body):
        print("cookie unusable, trying password login")
        if not (acc.email and acc.password):
            print("no password configured")
            return 2
        ok, msg = session.login(acc.email, acc.password)
        print("login_ok", ok, msg)
        if not ok:
            return 2
        home = session.request("https://www.ablesci.com/user/home")
        print("home_after_login", home.status, len(home.body))

    match = re.search(r"(?:积分|point)[^0-9]{0,40}(\d{1,7})", home.body, re.I)
    print("points", match.group(1) if match else "not_found")

    create = session.request("https://www.ablesci.com/assist/create")
    print("create", create.status, len(create.body))
    if create.status != 200 or ac.looks_like_login_html(create.body):
        print("create page requires login")
        return 3

    print("form_tags", re.findall(r"<form\b[^>]*>", create.body)[:3])
    for tag in re.findall(r"<(?:input|select|textarea)\b[^>]*>", create.body):
        name = re.search(r'name=["\']([^"\']+)', tag)
        kind = re.search(r'type=["\']([^"\']+)', tag)
        if name:
            print("field", name.group(1), kind.group(1) if kind else "")
    counts = {}
    for script in re.findall(r"<script\b[^>]*>(.*?)</script>", create.body, re.S):
        for path in re.findall(r"['\"](/assist/[a-z\-]+)['\"]", script):
            counts[path] = counts.get(path, 0) + 1
    print("assist_endpoints", sorted(counts))
    return 0


if __name__ == "__main__":
    sys.exit(main())

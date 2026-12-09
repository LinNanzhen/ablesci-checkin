#!/usr/bin/env python3
"""Dry-run probe v3: lowest points, balance, duplicate-check endpoint. No create."""

import argparse
import json
import re
import sys

import ablesci_checkin as ac

SAMPLE_DOI = "10.1111/cpr.70203"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default=None)
    parser.add_argument("--env", default=None)
    args = parser.parse_args()
    accounts = ac.load_accounts(args)
    if not accounts:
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
        home = session.request("https://www.ablesci.com/user/home")

    print("home", home.status, len(home.body))
    for m in re.finditer("积分", home.body):
        s = max(0, m.start() - 120); e = min(len(home.body), m.start() + 60)
        print("HOME_POINTS", re.sub(r"\s+", " ", home.body[s:e])[:220])
    for path in ("/user/point", "/user/score", "/user/points"):
        r = session.request("https://www.ablesci.com" + path)
        print("try", path, r.status, len(r.body))

    create = session.request("https://www.ablesci.com/assist/create")
    print("create", create.status, len(create.body))
    for m in re.finditer("积分", create.body):
        s = max(0, m.start() - 100); e = min(len(create.body), m.start() + 60)
        print("CREATE_POINTS", re.sub(r"\s+", " ", create.body[s:e])[:180])

    for path in ("/assist/query-lowest-point", "/assist/check-before-assist-create"):
        for payload in ({"doi": SAMPLE_DOI, "type": "1"}, {"Assist[doi]": SAMPLE_DOI, "Assist[type]": "1"}):
            r = session.request("https://www.ablesci.com" + path, method="POST", data=payload)
            print("POST", path, list(payload)[0], r.status, re.sub(r"\s+", " ", r.body)[:300])
        r = session.request("https://www.ablesci.com" + path + "?doi=" + SAMPLE_DOI + "&type=1")
        print("GET", path, r.status, re.sub(r"\s+", " ", r.body)[:300])

    for kw in ("query-lowest-point", "check-before-assist-create"):
        i = create.body.find(kw)
        if i >= 0:
            print("JS", kw, re.sub(r"\s+", " ", create.body[max(0, i-400):i+600])[:900])
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""离线单测：status_state / parse_credits / auth_headers 纯函数，不联网。"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import mobileclaw_signin as m


def main():
    assert m.status_state({"data": {"claimed": True}}) == "claimed"
    assert m.status_state({"data": {"claimed": False}}) == "claimable"
    assert m.status_state({"data": [{"claimable": True}]}) == "claimable"
    assert m.status_state({"data": {"status": "claimed"}}) == "claimed"
    assert m.status_state({"data": {"status": 0}}) == "claimable"
    assert m.status_state({"data": {"status": 2}}) == "claimed"
    assert m.status_state({"data": {"foo": 1}}) == "unknown"
    assert m.status_state({}) == "unknown"

    assert m.parse_credits({"data": {"remainTokens": 1234}}) == 1234
    assert m.parse_credits({"data": {"balance": 55}}) == 55
    assert m.parse_credits({"data": {}}) is None

    h = m.auth_headers("Bearer abc")
    assert h["Authorization"] == "Bearer abc", h
    assert "Authorization" in m.auth_headers("abc")
    h2 = m.auth_headers("SESSDATA=x; bili_jct=y")
    assert h2["Cookie"].startswith("SESSDATA="), h2
    h3 = m.auth_headers("Cookie: a=b; c=d")
    assert h3["Cookie"] == "a=b; c=d", h3

    assert m.looks_already_claimed({"message": "already claimed"})
    assert not m.looks_already_claimed({"message": "ok"})
    print("offline tests OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())

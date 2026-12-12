#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""离线单测：parse_card / decide / _streak_days 纯函数，不联网、不碰真实凭证。"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import autoclaw_signin as m


def card(status="claimed", visible=True, amount=300, streak=None):
    return {"code": 0, "data": {
        "card_visible": visible,
        "claim_status": status,
        "biz_date": "2026-12-12",
        "total_claimable_amount": amount,
        "daily": {"amount": amount, "streak": streak},
    }}


def main():
    c = m.parse_card(card("claimed", streak=[
        {"biz_date": "2026-12-10", "status": "checked"},
        {"biz_date": "2026-12-11", "status": "checked"},
        {"biz_date": "2026-12-12", "status": "checked"},
        {"biz_date": "2026-12-13", "status": "upcoming"},
    ]))
    assert c["known"] and c["visible"] and c["claim_status"] == "claimed", c
    assert c["amount"] == 300, c
    assert c["streak_days"] == 3, c
    assert m.decide(c)[0] == "ALREADY", c

    c2 = m.parse_card(card("claimable", streak=[{"biz_date": "2026-12-11", "status": "missed"}]))
    assert c2["streak_days"] == 0, c2
    assert m.decide(c2)[0] == "CLAIMABLE"
    assert m.decide(c2, dry_run=True)[0] == "DRY_RUN"

    c3 = m.parse_card(card("processing"))
    assert m.decide(c3)[0] == "CLAIM_PENDING"

    c4 = m.parse_card(card("", visible=False))
    assert m.decide(c4)[0] == "NO_CARD"
    assert m.parse_card({"code": 0, "data": None})["known"] is False
    assert m.parse_card({})["known"] is False

    c5 = m.parse_card(card("claimed", streak={"days": 7}))
    assert c5["streak_days"] == 7, c5

    print("offline tests OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Adversarial checks: ledger edge cases, nasty inputs, concurrent duplicates, load. usage: python3 breakit.py BASE_URL [--load-only]
Rule texts are ones the parser handles, so results don't depend on the LLM."""
import json, sys, time, uuid, threading
import replay_helpers as h

B = sys.argv[1].rstrip("/")
fails = 0
ts = lambda m, hh=22: f"2026-12-10T{hh}:{m:02d}:00+06:00"
C1 = {"id": "C-1", "segment": "SALARIED", "age_band": "26-35", "account_age_days": 900, "last_active_days": 1,
      "avg_monthly_out": 30000, "home_geo": "Dhaka"}
C2 = {**C1, "id": "C-2"}


def check(label, got, **want):
    global fails
    st, b = got
    bad = {k: (b.get(k) if k != "status" else st) for k, v in want.items() if (b.get(k) if k != "status" else st) != v}
    fails += bool(bad)
    print(("ok   " if not bad else "FAIL ") + label + ("" if not bad else f"  got {bad} want { {k: want[k] for k in bad} }"))


def night(sid, rules, accounts, cap=2):
    return {"session_id": sid, "seq": 1, "type": "SESSION_START", "ts": ts(0), "received_at": ts(0),
            "config": {"night_start": ts(0), "night_end": "2026-12-11T04:00:00+06:00", "hold_capacity_per_hour": cap,
                       "gap_timeout_ms": 1500, "accounts": accounts,
                       "rules": {"version": "R", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": rules}}}


def tr(sid, seq, amt, cp, rail="NPSB", cust=C1, acct="A-1", first_seen=None):
    return {"session_id": sid, "seq": seq, "type": "TRANSFER", "ts": ts(seq), "received_at": ts(seq), "customer": cust,
            "account_id": acct, "amount": amt, "rail": rail, "device_id": "D-1", "geo": "Dhaka",
            "counterparty": {"account_id": cp, "bank": "B", "name": "N", "first_seen": first_seen}}


def ev(sid, seq, typ, **kw):
    return {"session_id": sid, "seq": seq, "type": typ, "ts": ts(seq), "received_at": ts(seq), **kw}


def ledger():
    sid = "BRK-" + uuid.uuid4().hex[:6]
    rules = [
        {"id": "R-D", "priority": 1, "enabled": True,
         "text": "If the amount is 3000 Taka or more, decline it as mule activity, freeze the account, and don't check any further rules."},
        {"id": "R-H", "priority": 2, "enabled": True,
         "text": "If the amount is 1000 Taka or more, hold it for the analysts as an account takeover and keep checking the rest."},
        {"id": "R-F", "priority": 3, "enabled": True,
         "text": "If the analysts have confirmed this payee as a fraudster, decline it as mule activity and keep checking the rest."},
        {"id": "R-OFF", "priority": 0, "enabled": False, "text": "this rule is disabled and must never be compiled or matched"},
    ]
    accts = [{"account_id": "A-1", "customer_id": "C-1", "balance": 10000}, {"account_id": "A-2", "customer_id": "C-2", "balance": 0}]
    check("start", h.post(B, night(sid, rules, accts)), status=200, decision="ACK")
    check("2 internal transfer held", h.post(B, tr(sid, 2, 1500, "A-2", "INTERNAL")), decision="HOLD", balance_after=8500, matched_rules=["R-H"])
    check("3 LEGIT verdict", h.post(B, ev(sid, 3, "ANALYST_VERDICT", ref_seq=2, verdict="LEGIT")), decision="ACK")
    check("4 hold #2 this hour", h.post(B, tr(sid, 4, 1200, "X-9")), decision="HOLD", balance_after=7300)
    check("5 hold capacity exceeded -> approve", h.post(B, tr(sid, 5, 1100, "X-9")), decision="APPROVE",
          reason_codes=["HOLD_CAPACITY_EXCEEDED"], matched_rules=["R-H"], balance_after=6200)
    check("6 FRAUD verdict releases hold", h.post(B, ev(sid, 6, "ANALYST_VERDICT", ref_seq=4, verdict="FRAUD")), decision="ACK")
    st, b = h.post(B, tr(sid, 7, 500, "X-9"))
    check("7 confirmed-fraud payee declined (no freeze)", (st, b), decision="DECLINE", reason_codes=["MULE_ACTIVITY"],
          matched_rules=["R-F"], actions=[], balance_after=7400)
    check("7 facts", (st, {"f": (b.get("facts") or {}).get("counterparty.confirmed_fraud")}), f=True)
    check("8 big transfer declined + freeze", h.post(B, tr(sid, 8, 3500, "X-1")), decision="DECLINE",
          actions=[{"type": "FREEZE", "account_id": "A-1"}], matched_rules=["R-D"], balance_after=7400)
    check("9 salary into frozen account credited", h.post(B, ev(sid, 9, "SALARY_CREDIT", customer=C1, account_id="A-1", amount=100, source="ACME")),
          decision="APPROVE", balance_after=7500)
    check("10 frozen account declined", h.post(B, ev(sid, 10, "BILL_PAY", customer=C1, account_id="A-1", amount=10, biller_category="GAS")),
          decision="DECLINE", reason_codes=["ACCOUNT_FROZEN"], matched_rules=[], balance_after=7500)
    check("11 repeated verdict no effect", h.post(B, ev(sid, 11, "ANALYST_VERDICT", ref_seq=4, verdict="LEGIT")), decision="ACK")
    check("12 A-2 got LEGIT internal credit; overspend declined", h.post(B, tr(sid, 12, 2000, "X-2", cust=C2, acct="A-2")),
          decision="DECLINE", reason_codes=["INSUFFICIENT_FUNDS"], balance_after=1500)
    # concurrent duplicates of a seq that is waiting behind a gap
    res = {}
    e14 = ev(sid, 14, "SIM_SWAP", customer=C1)
    ths = [threading.Thread(target=lambda i=i: res.__setitem__(i, h.post(B, e14))) for i in range(3)]
    [t.start() for t in ths]; time.sleep(0.2)
    h.post(B, ev(sid, 13, "LOGIN", customer=C1, device_id="D-1", geo="Dhaka", success=True))
    [t.join() for t in ths]
    check("14 concurrent duplicates all same answer", (200, {"same": len({json.dumps(r) for r in res.values()}) == 1}), same=True)
    check("15 end", h.post(B, ev(sid, 15, "SESSION_END")), decision="ACK")
    check("seq after end of night answered at once", h.post(B, ev(sid, 16, "SIM_SWAP", customer=C1)), status=409, error="STALE_SEQ")


def nasty():
    sid = "BAD-" + uuid.uuid4().hex[:6]
    h.post(B, night(sid, [], [{"account_id": "A-1", "customer_id": "C-1", "balance": 100}]))
    base = tr(sid, 2, 50, "X-1")
    cases = [
        ("array body", b"[1,2]", 400, "MALFORMED_JSON"),
        ("empty body", b"", 400, "MALFORMED_JSON"),
        ("not utf8", b"\xff\xfe{", 400, "MALFORMED_JSON"),
        ("float amount", {**base, "amount": 50.5}, 400, "INVALID_FIELD"),
        ("bool amount", {**base, "amount": True}, 400, "INVALID_FIELD"),
        ("string amount", {**base, "amount": "50"}, 400, "INVALID_FIELD"),
        ("negative amount", {**base, "amount": -5}, 400, "INVALID_FIELD"),
        ("seq zero", {**base, "seq": 0}, 400, "INVALID_FIELD"),
        ("seq string", {**base, "seq": "2"}, 400, "INVALID_FIELD"),
        ("bad month in ts", {**base, "ts": "2026-13-10T22:00:00+06:00"}, 400, "INVALID_FIELD"),
        ("ts wrong zone", {**base, "ts": "2026-12-10T22:00:00Z"}, 400, "INVALID_FIELD"),
        ("unknown rail", {**base, "rail": "SWIFT"}, 400, "INVALID_FIELD"),
        ("lowercase rail", {**base, "rail": "npsb"}, 400, "INVALID_FIELD"),
        ("first_seen key absent", {**base, "counterparty": {"account_id": "X-1", "bank": "B", "name": "N"}}, 400, "MISSING_FIELD"),
        ("first_seen bad date", {**base, "counterparty": {**base["counterparty"], "first_seen": "2026-02-30"}}, 400, "INVALID_FIELD"),
        ("customer field null", {**base, "customer": {**C1, "segment": None}}, 400, "MISSING_FIELD"),
        ("bad segment", {**base, "customer": {**C1, "segment": "VIP"}}, 400, "INVALID_FIELD"),
        ("internal to unknown", {**base, "rail": "INTERNAL", "counterparty": {**base["counterparty"], "account_id": "A-404"}}, 400, "UNKNOWN_ACCOUNT"),
        ("type null", {**base, "type": None}, 400, "MISSING_FIELD"),
        ("type number", {**base, "type": 5}, 400, "UNKNOWN_TYPE"),
    ]
    for label, body, st, code in cases:
        check(label, h.post(B, body), status=st, error=code)
    huge = {**base, "amount": 10**20}
    check("huge amount (>64 bit) -> insufficient funds", h.post(B, huge), decision="DECLINE", reason_codes=["INSUFFICIENT_FUNDS"])
    check("memo null ok + extra fields ignored", h.post(B, {**tr(sid, 3, 10, "X-1"), "memo": None, "zzz": {"a": 1}}),
          decision="APPROVE", balance_after=90)


def load(nights=12, events=25):
    lat, errs = [], []
    def one():
        sid = "LD-" + uuid.uuid4().hex[:6]
        h.post(B, night(sid, [], [{"account_id": "A-1", "customer_id": "C-1", "balance": 10**9}]))
        ths = []
        for s in range(events + 1, 1, -1):  # whole night at once, reversed: worst-case reordering
            def go(s=s):
                t = time.time()
                try:
                    st, b = h.post(B, tr(sid, s, 1, "X-1"))
                    lat.append(time.time() - t)
                    if st != 200: errs.append(st)
                except Exception as e:
                    errs.append(repr(e)[:60])
            th = threading.Thread(target=go); th.start(); ths.append(th)
        [t.join() for t in ths]
    t0 = time.time()
    ths = [threading.Thread(target=one) for _ in range(nights)]
    [t.start() for t in ths]; [t.join() for t in ths]
    lat.sort()
    check(f"load {nights} nights x {events} events in {time.time()-t0:.1f}s, p50 {lat[len(lat)//2]:.2f}s max {lat[-1]:.2f}s",
          (200, {"errors": errs[:3], "slow": lat[-1] > 6}), errors=[], slow=False)


if "--load-only" not in sys.argv:
    ledger(); nasty()
load()
print(f"\n{fails} failing")
sys.exit(1 if fails else 0)

"""Send uncached rule texts to a live service and check the decisions. usage: python3 live_compile.py BASE_URL"""
import sys, time, uuid, replay_helpers as h
B = sys.argv[1].rstrip("/")
cust = {"id": "C-1", "segment": "ELDERLY", "age_band": "60+", "account_age_days": 100, "last_active_days": 1,
        "avg_monthly_out": 1000, "home_geo": "Dhaka"}
ts = lambda m: f"2026-12-10T22:{m:02d}:00+06:00"
tag = uuid.uuid4().hex[:4]  # vary amounts per run so texts are never cached
a = 500 + int(tag, 16) % 50
cases = [  # (rule text, expected decision, expected matched, expected facts subset)
    (f"If the amount is {a} Taka or more and the bill being paid is one of these: \"GAS\", decline it as mule activity "
     "and don't check any further rules.", "DECLINE", ["R-1"], {}),
    (f"Hold it for the analysts as a social engineering scam when the customer is elderly and the amount is more than {a+100} "
     "Taka, and keep checking the rest.", "HOLD", ["R-1"], {}),
    (f"If it is not the case that the bill being paid is one of these: \"GAS\", \"WATER\", decline it as card testing "
     f"and keep checking the rest. This applies only when the amount is at least {a}.", None, None, {}),
    (f"If the customer's fraud risk score is {a} or more, decline it as an account takeover and don't check any further rules.",
     "APPROVE", [], {}),
    (f"If the account has made {a % 3 + 1} or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in "
     "the 20 minutes before this one, hold it for the analysts as an account takeover and keep checking the rest.",
     "APPROVE", [], {"f.out_count_20m": 0}),
]
fails = 0
for text, exp, expm, expf in cases:
    if exp is None: continue
    sid = "L-" + uuid.uuid4().hex[:6]
    rules = {"version": "R", "default": {"decision": "APPROVE", "reason": "NONE"},
             "rules": [{"id": "R-1", "priority": 1, "enabled": True, "text": text}]}
    h.post(B, {"session_id": sid, "seq": 1, "type": "SESSION_START", "ts": ts(0), "received_at": ts(0),
               "config": {"night_start": ts(0), "night_end": "2026-12-11T04:00:00+06:00", "hold_capacity_per_hour": 2,
                          "gap_timeout_ms": 1500, "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 1000}],
                          "rules": rules}})
    t = time.time()
    try:
        st, b = h.post(B, {"session_id": sid, "seq": 2, "type": "BILL_PAY", "ts": ts(1), "received_at": ts(1),
                           "customer": cust, "account_id": "A-1", "amount": 800, "biller_category": "GAS"})
    except Exception as e:
        st, b = None, {"err": repr(e)}
    good = b.get("decision") == exp and b.get("matched_rules") == expm and \
        all((b.get("facts") or {}).get(k, "<absent>") == v for k, v in expf.items())
    fails += not good
    print("ok  " if good else "FAIL", f"{time.time()-t:.1f}s", b.get("decision"), b.get("reason_codes"),
          b.get("matched_rules"), b.get("facts"), b.get("err", ""))
sys.exit(1 if fails else 0)

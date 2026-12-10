"""Edge-case checks. usage: python3 selftest.py [base_url]  (server must be running)"""
import json, sys, time, threading, uuid
from engine import holds
import replay_helpers as h

# --- operator semantics (Rule Language §1.4), no server needed
class F:
    def __init__(self, d): self.d = d
    def get(self, n): return self.d.get(n)
f = F({"a": 5, "b": True, "s": "Bkash Agent", "n": None})
assert holds({"fact": "a", "op": "gte", "value": 5}, f)
assert not holds({"fact": "b", "op": "eq", "value": 1}, f)            # booleans are not numbers
assert not holds({"fact": "x", "op": "neq", "value": 1}, f)           # missing -> false, even neq
assert holds({"not": {"fact": "x", "op": "neq", "value": 1}}, f)      # ... and not flips it
assert holds({"fact": "n", "op": "is_missing", "value": None}, f)
assert not holds({"fact": "a", "op": "in", "value": []}, f) and holds({"fact": "a", "op": "not_in", "value": []}, f)
assert holds({"fact": "s", "op": "contains_any", "value": ["AGENT"]}, f)
assert holds({"all": []}, f) and not holds({"any": []}, f)
print("ok   operators")

# --- gap timeout, stale seq, rush on one account
BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000").rstrip("/")
sid = f"G-{uuid.uuid4().hex[:6]}"
cust = {"id": "C-1", "segment": "GENERAL", "age_band": "26-35", "account_age_days": 100, "last_active_days": 1,
        "avg_monthly_out": 1000, "home_geo": "Dhaka"}
rules = {"version": "R", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []}
start = {"session_id": sid, "seq": 1, "type": "SESSION_START", "ts": "2026-12-10T22:00:00+06:00",
         "received_at": "2026-12-10T22:00:00+06:00",
         "config": {"night_start": "2026-12-10T22:00:00+06:00", "night_end": "2026-12-11T04:00:00+06:00",
                    "hold_capacity_per_hour": 2, "gap_timeout_ms": 1500,
                    "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 1000}], "rules": rules}}
assert h.post(BASE, start)[0] == 200


def bill(seq, amt=100):
    return {"session_id": sid, "seq": seq, "type": "BILL_PAY", "ts": f"2026-12-10T22:{seq:02d}:00+06:00",
            "received_at": f"2026-12-10T22:{seq:02d}:00+06:00", "customer": cust, "account_id": "A-1",
            "amount": amt, "biller_category": "GAS"}


t0 = time.time()
st, body = h.post(BASE, bill(3))                      # seq 2 is lost
waited = time.time() - t0
assert st == 200 and body["balance_after"] == 900 and 1.3 < waited < 3, (st, body, waited)
assert h.post(BASE, bill(2)) == (409, {"error": "STALE_SEQ"})
print(f"ok   gap timeout ({waited:.2f}s) and STALE_SEQ")

# rush: seqs 4..15 at once, each 100 Taka, balance 900 -> exactly 9 approved
res = {}
ths = [threading.Thread(target=lambda s=s: res.__setitem__(s, h.post(BASE, bill(s)))) for s in range(15, 3, -1)]
[t.start() for t in ths]; [t.join() for t in ths]
approved = [s for s in res if res[s][1]["decision"] == "APPROVE"]
assert sorted(approved) == list(range(4, 13)), res
assert res[15][1]["reason_codes"] == ["INSUFFICIENT_FUNDS"] and res[15][1]["balance_after"] == 0
print("ok   rush on one account, ordered by seq, no overdraft")

"""Offline test of batching + background retry with a fake Gemini. usage: python3 test_compiler.py"""
import asyncio, json
import compiler, server

calls = []
fail_first = {"n": 1}
RULE = lambda amt: {"when": {"fact": "event.amount", "op": "gte", "value": amt},
                    "then": {"decision": "DECLINE", "reason": "MULE_ACTIVITY"}, "stop": False}


def fake(model, texts, timeout):
    calls.append((model, len(texts)))
    if fail_first["n"] > 0:
        fail_first["n"] -= 1
        raise RuntimeError("HTTP 429: quota")
    return [RULE(int(t.split()[3])) for t in texts]


compiler.call_gemini = fake
compiler.KEY = "test"
compiler.MODELS = ["only-model"]  # one model: a 429 means no fallback, so the rules must come from the retry
compiler.TIMEOUT = 2.0  # room for exactly one attempt inside the request; the next one is the background retry
ts = lambda m: f"2026-12-10T22:{m:02d}:00+06:00"
cust = {"id": "C-1", "segment": "GENERAL", "age_band": "26-35", "account_age_days": 1, "last_active_days": 1,
        "avg_monthly_out": 1, "home_geo": "Dhaka"}


async def main():
    rules = {"version": "R", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": [
        {"id": f"R-{i}", "priority": i, "enabled": True, "text": f"If amount is {a} Taka or more, decline"}
        for i, a in enumerate((900, 700, 500))]}
    start = {"session_id": "S", "seq": 1, "type": "SESSION_START", "ts": ts(0), "received_at": ts(0),
             "config": {"night_start": ts(0), "night_end": ts(59), "hold_capacity_per_hour": 1, "gap_timeout_ms": 1500,
                        "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 10000}], "rules": rules}}
    bill = lambda seq: {"session_id": "S", "seq": seq, "type": "BILL_PAY", "ts": ts(seq), "received_at": ts(seq),
                        "customer": cust, "account_id": "A-1", "amount": 600, "biller_category": "GAS"}
    assert (await server.decide(json.dumps(start).encode()))[0] == 200
    st, b = await server.decide(json.dumps(bill(2)).encode())
    assert b["decision"] == "APPROVE" and b["matched_rules"] == [], b  # compile hit 429: no rules yet
    await asyncio.sleep(3)  # background retry after 2 s
    st, b = await server.decide(json.dumps(bill(3)).encode())
    assert b["decision"] == "DECLINE" and b["matched_rules"] == ["R-2"], b  # rules swapped in mid-night
    assert all(n == 3 for _, n in calls), calls  # every request carried the whole ruleset
    assert len(calls) == 2, calls
    print("ok   one request per ruleset; 429'd rules compiled in background and swapped in:", calls)


asyncio.run(main())

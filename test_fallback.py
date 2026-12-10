"""LLM always rate-limited -> a parseable rule still applies at once via the parser. usage: python3 test_fallback.py"""
import asyncio, json, compiler, server

compiler.KEY, compiler.MODELS, compiler.TIMEOUT = "test", ["m"], 2.0
def fake(model, texts, timeout): raise RuntimeError("HTTP 429: quota")
compiler.call_gemini = fake
ts = lambda m: f"2026-12-10T22:{m:02d}:00+06:00"
cust = {"id": "C-1", "segment": "ELDERLY", "age_band": "60+", "account_age_days": 1, "last_active_days": 1,
        "avg_monthly_out": 1, "home_geo": "Dhaka"}
text = ("Hold it for the analysts as a social engineering scam when the customer is elderly and the amount is more "
        "than 500 Taka, and keep checking the rest.")


async def main():
    rules = {"version": "R", "default": {"decision": "APPROVE", "reason": "NONE"},
             "rules": [{"id": "R-X", "priority": 1, "enabled": True, "text": text}]}
    start = {"session_id": "P", "seq": 1, "type": "SESSION_START", "ts": ts(0), "received_at": ts(0),
             "config": {"night_start": ts(0), "night_end": ts(59), "hold_capacity_per_hour": 5, "gap_timeout_ms": 1500,
                        "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 10000}], "rules": rules}}
    await server.decide(json.dumps(start).encode())
    st, b = await server.decide(json.dumps({"session_id": "P", "seq": 2, "type": "BILL_PAY", "ts": ts(1), "received_at": ts(1),
                                            "customer": cust, "account_id": "A-1", "amount": 600,
                                            "biller_category": "GAS"}).encode())
    assert b["decision"] == "HOLD" and b["matched_rules"] == ["R-X"], b
    print("ok   parser fallback applies the rule at once when the LLM is down")

asyncio.run(main())

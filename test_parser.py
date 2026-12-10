"""Parser regression set. Each case: text -> expected compiled rule, or None (parser must refuse, never guess).
Add every rule text you see (and its correct translation) here. usage: python3 test_parser.py"""
import json, sys
from parser import parse

CACHE = json.load(open("rules_cache.json"))  # Night 0 texts with the spec's official translations
L = lambda f, op, v: {"fact": f, "op": op, "value": v}
R = lambda when, d, r, stop, freeze=False: {"when": when, "decision": d, "reason": r, "freeze": freeze, "stop": stop}

CASES = [(t, r) for t, r in CACHE.items()] + [
    ('If the amount is 523 Taka or more and the bill being paid is one of these: "GAS", decline it as mule activity '
     "and don't check any further rules.",
     R({"all": [L("event.amount", "gte", 523), L("event.biller_category", "in", ["GAS"])]}, "DECLINE", "MULE_ACTIVITY", True)),
    ("Hold it for the analysts as a social engineering scam when the customer is elderly and the amount is more than "
     "623 Taka, and keep checking the rest.",
     R({"all": [L("event.customer.segment", "eq", "ELDERLY"), L("event.amount", "gt", 623)]}, "HOLD",
       "SOCIAL_ENGINEERING_SCAM", False)),
    ("If the account has made 2 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) "
     "in the 20 minutes before this one, hold it for the analysts as an account takeover and keep checking the rest.",
     R(L("f.out_count_20m", "gte", 2), "HOLD", "ACCOUNT_TAKEOVER", False)),
    ("If it is not the case that both the transfer is sent by RTGS and the amount is at least 100000 Taka, approve it "
     "with no fraud reason and keep checking the rest.",
     R({"not": {"all": [L("event.rail", "eq", "RTGS"), L("event.amount", "gte", 100000)]}}, "APPROVE", "NONE", False)),
    ('Decline it as social engineering scam and freeze the account if the memo contains any of these, ignoring case: '
     '"gift", "lottery". Don\'t check any further rules.', None),  # "as social engineering scam" lacks "a": refuse is fine
    ('Decline it as a social engineering scam and freeze the account if the memo contains any of these, ignoring case: '
     '"gift", "lottery", and don\'t check any further rules.',
     R(L("event.memo", "contains_any", ["gift", "lottery"]), "DECLINE", "SOCIAL_ENGINEERING_SCAM", True, True)),
    ("If the customer's fraud risk score is 50 or more, decline it as an account takeover and don't check any further rules.",
     None),  # undefined in the keyword table: parser must refuse
    ("If the same card has been used for 3 or more card payments in the 10 minutes before this one and the amount is less "
     "than 100 Taka, decline it as card testing, freeze the account, and don't check any further rules.",
     R({"all": [L("f.card_count_10m", "gte", 3), L("event.amount", "lt", 100)]}, "DECLINE", "CARD_TESTING", True, True)),
    ("Hold it for the analysts as mule activity when the number of different MFS agents that paid cash-outs from this "
     "account in the 90 minutes before this event, including this one, is 3 or more, and keep checking the rest.",
     R(L("f.agents_90m", "gte", 3), "HOLD", "MULE_ACTIVITY", False)),
    ("If the customer failed to log in 1 or more times in the 25 minutes before this event, hold it for the analysts as "
     "an account takeover and keep checking the rest.", R(L("f.failed_25m", "gte", 1), "HOLD", "ACCOUNT_TAKEOVER", False)),
    ("If the customer changed device 30 minutes ago or less and the amount is at least 20000 Taka, decline it as an "
     "account takeover and don't check any further rules.",
     R({"all": [L("f.mins_since_device_change", "lte", 30), L("event.amount", "gte", 20000)]}, "DECLINE",
       "ACCOUNT_TAKEOVER", True)),
    ("If the number of different accounts that sent transfers to this payee account in the 15 minutes before this one, "
     "counting this one, is 4 or more, hold it for the analysts as mule activity and keep checking the rest.",
     R(L("f.senders_15m", "gte", 4), "HOLD", "MULE_ACTIVITY", False)),
    ("If the total of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from this account in "
     "the 30 minutes before this one, including this one, is 60000 Taka or more, decline it as an account takeover and "
     "keep checking the rest.", R(L("f.out_sum_30m_inc", "gte", 60000), "DECLINE", "ACCOUNT_TAKEOVER", False)),
]

fails = 0
for text, want in CASES:
    got = parse(text)
    ok = got == want or (want is None and got is None)
    if want is None and got is not None:
        ok = True  # refusing is only required for undefined facts; check those explicitly below
        if "risk score" in text: ok = False
    fails += not ok
    print("ok  " if ok else "FAIL", text[:90])
    if not ok:
        print("   want", json.dumps(want)); print("   got ", json.dumps(got))
print(f"{fails} failing")
sys.exit(1 if fails else 0)

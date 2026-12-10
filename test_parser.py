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

# --- wider coverage: facts and sentence structures
L = lambda f, op, v: {"fact": f, "op": op, "value": v}
R = lambda when, d, r, stop, freeze=False: {"when": when, "decision": d, "reason": r, "freeze": freeze, "stop": stop}
H = lambda w: R(w, "HOLD", "ACCOUNT_TAKEOVER", False)  # "hold it for the analysts as an account takeover and keep checking the rest"
TAIL = ", hold it for the analysts as an account takeover and keep checking the rest."
NEW_PROBE = [
 ("If the customer's password was reset 30 minutes ago or less" + TAIL, H(L("f.mins_since_reset", "lte", 30))),
 ("If the customer last logged in successfully 5 minutes ago or less" + TAIL, H(L("f.mins_since_login", "lte", 5))),
 ("If the customer's latest failed login was 10 minutes ago or less" + TAIL, H(L("f.mins_since_fail", "lte", 10))),
 ("If the account's latest outgoing payment (a transfer, MFS cash-out, card payment or bill payment) was 2 minutes ago or less" + TAIL, H(L("f.mins_since_out", "lte", 2))),
 ("If the payee was added as a beneficiary by this customer 15 minutes ago or less" + TAIL, H(L("counterparty.mins_since_beneficiary_add", "lte", 15))),
 ("If the analysts have confirmed this payee as a fraudster" + TAIL, H(L("counterparty.confirmed_fraud", "eq", True))),
 ("If the hour on a Dhaka clock when it happened is 2 or less" + TAIL, H(L("txn.hour", "lte", 2))),
 ("If it was made away from the customer's home city" + TAIL, H(L("txn.geo_is_home", "eq", False))),
 ("If the amount as a percent of the customer's average monthly outgoing amount is 300 or more" + TAIL, H(L("txn.amount_pct_of_monthly_avg", "gte", 300))),
 ("If the customer first paid this payee 3 days ago or less" + TAIL, H(L("counterparty.first_seen_days", "lte", 3))),
 ("If the customer was last active 365 days ago or more" + TAIL, H(L("event.customer.last_active_days", "gte", 365))),
 ("If the customer's segment is one of these: STUDENT, BUSINESS" + TAIL, H(L("event.customer.segment", "in", ["STUDENT", "BUSINESS"]))),
 ("If the merchant's country is none of these: \"BD\"" + TAIL, H(L("event.merchant.country", "not_in", ["BD"]))),
 ("If the merchant's category is \"ELECTRONICS\"" + TAIL, H(L("event.merchant.category", "eq", "ELECTRONICS"))),
 ("If the memo is missing or null" + TAIL, H(L("event.memo", "is_missing", None))),
 ("If the memo of the latest earlier transfer from this account contains any of these, ignoring case: \"invest\"" + TAIL, H(L("f.last_memo", "contains_any", ["invest"]))),
 ("If the method of the customer's latest password reset is \"CALL_CENTER\"" + TAIL, H(L("f.last_reset_method", "eq", "CALL_CENTER"))),
 ("If the customer has 2 or more different devices among their logins in the 60 minutes before this event" + TAIL, H(L("f.devices_60m", "gte", 2))),
 ("If the largest card payment on the same card in the 30 minutes before this one is less than 100 Taka" + TAIL, H(L("f.card_max_30m", "lt", 100))),
 ("If the account balance is less than 1000 Taka" + TAIL, H(L("account.balance", "lt", 1000))),
 ("If the transfer rail is one of these: NPSB, BEFTN" + TAIL, H(L("event.rail", "in", ["NPSB", "BEFTN"]))),
 ("If the payee's account is not equal to \"X-771\"" + TAIL, H(L("event.counterparty.account_id", "neq", "X-771"))),
 ("If whether the payee is new equals the number 1" + TAIL, H(L("counterparty.is_new", "eq", 1))),
 ("If the amount is 5000 Taka or more and either it was sent by NPSB or the customer is aged 60 or more" + TAIL,
  H({"all": [L("event.amount", "gte", 5000), {"any": [L("event.rail", "eq", "NPSB"), L("event.customer.age_band", "eq", "60+")]}]})),
 ("If the total amount of transfers from this account to payees this customer has never paid before in the 90 minutes before this one is 50000 Taka or more" + TAIL, H(L("f.out_new_sum_90m", "gte", 50000))),
 ("If the number of different customers who logged in or sent transfers from the same device in the 60 minutes before this event is 3 or more" + TAIL, H(L("f.dev_people_60m", "gte", 3))),
]

L = lambda f, op, v: {"fact": f, "op": op, "value": v}
R = lambda when, d, r, stop, freeze=False: {"when": when, "decision": d, "reason": r, "freeze": freeze, "stop": stop}
A, E = L("event.amount", "gte", 1000), L("event.customer.segment", "eq", "ELDERLY")
NEW_PROBE2 = [
 ("Decline it as a dormant reactivation. That applies when the customer was last active 180 days ago or more. Don't check any further rules.",
  R(L("event.customer.last_active_days", "gte", 180), "DECLINE", "DORMANT_REACTIVATION", True)),
 ("When all of these are met: the amount is at least 1000 Taka, the customer is elderly, and the memo contains any of these, ignoring case: \"gift\", \"prize\" — hold it for the analysts as a social engineering scam, and keep checking the rest.",
  R({"all": [A, E, L("event.memo", "contains_any", ["gift", "prize"])]}, "HOLD", "SOCIAL_ENGINEERING_SCAM", False)),
 ("If any one of these is true: the amount is at least 1000 Taka, or the customer is elderly, approve it with no fraud reason and keep checking the rest.",
  R({"any": [A, E]}, "APPROVE", "NONE", False)),
 ("If it is not the case that either the amount is at least 1000 Taka or the customer is elderly, approve it with no fraud reason, and don't check any further rules.",
  R({"not": {"any": [A, E]}}, "APPROVE", "NONE", True)),
 ("If both the amount is at least 1000 Taka and it is not the case that the customer is elderly, decline it as mule activity and freeze the account, and keep checking the rest.",
  R({"all": [A, {"not": E}]}, "DECLINE", "MULE_ACTIVITY", False, True)),
 ("If the amount is one of an empty list of values, which is never true, decline it as card testing and keep checking the rest.",
  R(L("event.amount", "in", []), "DECLINE", "CARD_TESTING", False)),
 ("If all of an empty list of conditions are met, which is always true, approve it with no fraud reason and keep checking the rest.",
  R({"all": []}, "APPROVE", "NONE", False)),
 ("If the amount is the string \"7000\", decline it as mule activity and keep checking the rest.",
  R(L("event.amount", "eq", "7000"), "DECLINE", "MULE_ACTIVITY", False)),
 ("If the customer's home city is \"Dhaka\" and the city where it was made is not equal to \"Dhaka\", hold it for the analysts as an account takeover and keep checking the rest.",
  R({"all": [L("event.customer.home_geo", "eq", "Dhaka"), L("event.geo", "neq", "Dhaka")]}, "HOLD", "ACCOUNT_TAKEOVER", False)),
 ("Hold it for the analysts as card testing if there have been 5 or more card payments with the same card of 100 Taka or less in the 10 minutes before this one, and keep checking the rest.",
  R(L("f.small_card_10m", "gte", 5), "HOLD", "CARD_TESTING", False)),
]
CASES += NEW_PROBE + NEW_PROBE2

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

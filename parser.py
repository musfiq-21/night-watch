"""Deterministic fallback: desk English -> compiled rule, following Rule Language §1.7 conventions.

Conservative by design: parse(text) returns None unless EVERY phrase maps to a known keyword.
Used only when the LLM compile fails; the LLM result replaces it once the background retry succeeds.
"""
import re
from engine import FEATURES, OUT

REASONS = [("account takeover", "ACCOUNT_TAKEOVER"), ("mule activity", "MULE_ACTIVITY"),
           ("social engineering scam", "SOCIAL_ENGINEERING_SCAM"), ("card testing", "CARD_TESTING"),
           ("dormant reactivation", "DORMANT_REACTIVATION"), ("no fraud reason", "NONE")]
NUM = r"(-?\d+)"
UNIT = r"(?:\s+(?:taka|minutes?|days?|percent|per ?cent|times?|hours?))?"


class Fail(Exception):
    pass


# ------------------------------------------------------------------ values
def value(s):
    s = s.strip().strip(".,").strip()
    m = re.fullmatch(r'the string\s+"(.*)"', s, re.S)
    if m: return m.group(1)
    m = re.fullmatch(r"the number\s+" + NUM, s)
    if m: return int(m.group(1))
    m = re.fullmatch(r'"(.*)"', s, re.S)
    if m: return m.group(1)
    if re.fullmatch(NUM + UNIT, s.lower()): return int(re.match(NUM, s).group(1))
    low = s.lower()
    if low in ("true", "false"): return low == "true"
    if low == "null": return None
    raise Fail(f"value {s!r}")


def items(s):
    s = s.strip().strip(".")
    if re.search(r"an empty list", s): return []
    vals = re.findall(r'the string\s+"[^"]*"|the number\s+-?\d+|"[^"]*"|-?\d+|\btrue\b|\bfalse\b', s)
    if not vals: raise Fail(f"list {s!r}")
    return [value(v) for v in vals]


# ------------------------------------------------------------------ outcome
def outcome(text):
    low = text.lower()
    m = re.search(r"\b(approve|hold|decline)\s+it\b", low)
    if not m: raise Fail("no decision")
    decision = {"approve": "APPROVE", "hold": "HOLD", "decline": "DECLINE"}[m.group(1)]
    spans = [m.span()]
    tail = low[m.end():]
    m2 = re.match(r"(\s+for the analysts)?\s*,?\s*(?:as(?: an?)?|with)\s+(" + "|".join(p for p, _ in REASONS) + r")", tail)
    if not m2: raise Fail("no reason")
    reason = dict(REASONS)[m2.group(2)]
    spans.append((m.end(), m.end() + m2.end()))
    freeze = False
    for fm in re.finditer(r"(?:,\s*)?(?:and\s+)?freeze the account", low):
        freeze = True; spans.append(fm.span())
    stop = None
    for pat, val in ((r"(?:,\s*)?(?:and\s+)?(?:once that matches,\s*)?(?:then\s+)?don'?t check any further rules", True),
                     (r"(?:,\s*)?(?:and\s+)?(?:then\s+)?keep checking the rest", False)):
        for sm in re.finditer(pat, low):
            stop = val; spans.append(sm.span())
    if stop is None: raise Fail("no stop")
    keep = [True] * len(text)
    for a, b in spans:
        for i in range(a, b): keep[i] = False
    rest = "".join(c if k else " " for c, k in zip(text, keep))
    return {"decision": decision, "reason": reason, "freeze": freeze and decision == "DECLINE", "stop": stop}, rest


# ------------------------------------------------------------------ grouping
def top_split(s, word):
    """Split on ' word ' outside parentheses/quotes."""
    parts, depth, q, cur, i = [], 0, False, "", 0
    w = f" {word} "
    while i < len(s):
        c = s[i]
        if c == '"': q = not q
        elif not q and c == "(": depth += 1
        elif not q and c == ")": depth -= 1
        if not q and depth == 0 and s[i:i + len(w)].lower() == w \
                and not (word == "or" and re.match(r"(?i)(more|less|older|fewer|younger|null)\b", s[i + len(w):])):
            parts.append(cur); cur = ""; i += len(w); continue
        cur += c; i += 1
    parts.append(cur)
    return [p for p in (x.strip(" ,;:.") for x in parts) if p]


def list_items(s):
    s = re.sub(r",?\s+(and|or)\s+(?=[^,]*$)", ", ", s.strip(" .:\u2014\u2013-"))  # final "and"/"or"
    out, depth, q, cur = [], 0, False, ""
    for c in s:
        if c == '"': q = not q
        elif not q and c == "(": depth += 1
        elif not q and c == ")": depth -= 1
        if c in ",;" and depth == 0 and not q:
            out.append(cur); cur = ""; continue
        cur += c
    out.append(cur)
    merged = []
    for x in (x.strip() for x in out if x.strip()):
        # a quoted value list or "ignoring case" continues the previous condition, not a new one
        if merged and re.match(r'(?i)("|the string\s+"|the number\s|ignoring case)', x):
            merged[-1] += ", " + x
        else:
            merged.append(x)
    return merged


def cond(s):
    s = s.strip(" ,;:.\u2014\u2013-")
    s = re.sub(r"^(?:if|when|then|and|so|that)\s+", "", s, flags=re.I).strip(" ,;:.")
    s = re.sub(r"^(?:on top of (?:both|all) of those,?\s*)", "", s, flags=re.I)
    low = s.lower()
    if low.startswith("it is not the case that "):
        return {"not": cond(s[24:])}
    if re.match(r"all of an empty list", low): return {"all": []}
    if re.match(r"(any|one) of an empty list", low): return {"any": []}
    m = re.match(r"(?:all of these(?: are true| are met| hold)?|(?:two|three|four|five|six) things(?: come together| are true| hold)?)\s*:\s*", low)
    if m: return {"all": [cond(x) for x in list_items(s[m.end():])]}
    m = re.match(r"(?:any one of these(?: is true| holds)?|at least one of these(?: is true)?)\s*:\s*", low)
    if m: return {"any": [cond(x) for x in list_items(s[m.end():])]}
    if low.startswith("either "):
        parts = top_split(s[7:], "or")
        if len(parts) >= 2: return {"any": [cond(p) for p in parts]}
    if low.startswith("both "):
        parts = top_split(s[5:], "and")
        if len(parts) >= 2: return {"all": [cond(p) for p in parts]}
    # "A, and B, and either C or D": split on top-level 'and' that is not inside an either/both group
    parts = split_and(s)
    if len(parts) > 1: return {"all": [cond(p) for p in parts]}
    parts = top_split(s, "or")
    if len(parts) > 1 and not low.startswith(("either", "both")):
        try:
            return leaf(s)  # e.g. "customers who logged in or sent transfers ..." is one phrase
        except Fail:
            return {"any": [cond(p) for p in parts]}
    return leaf(s)


def split_and(s):
    """Top-level ' and ' splits, but keep 'either X or Y' / 'both X and Y' tails whole."""
    raw = top_split(s, "and")
    out = []
    for p in raw:
        if out and re.match(r"(?i)^both\b", out[-1]) and out[-1].count(" and ") == 0:
            out[-1] += " and " + p  # "both X and Y"
        else:
            out.append(p)
    return out


# ------------------------------------------------------------------ leaves
KINDS = [("outgoing payment", OUT), ("transfer", {"TRANSFER"}), ("mfs cash-out", {"MFS_CASHOUT"}),
         ("cash-out", {"MFS_CASHOUT"}), ("card payment", {"CARD_TXN"}), ("bill payment", {"BILL_PAY"}),
         ("log in", {"LOGIN"}), ("logged in", {"LOGIN"}), ("login", {"LOGIN"}), ("sim", {"SIM_SWAP"}), ("device change", {"DEVICE_CHANGE"}),
         ("changed device", {"DEVICE_CHANGE"}), ("moved the account", {"DEVICE_CHANGE"}),
         ("password", {"PASSWORD_RESET"})]
FILTERS = {"f.dev_fail_30m": "failed", "f.mins_since_fail": "failed", "f.mins_since_login": "ok",
           "f.dev_big_60m": "big", "f.small_card_10m": "small", "f.out_new_sum_90m": "newpayee"}
for _n in FEATURES:
    if _n.startswith(("f.failed_",)): FILTERS[_n] = "failed"


def feature_for(subj):
    """Match a feature description against engine.FEATURES by its parts."""
    low = re.sub(r"\(.*?\)", lambda m: " outgoing payment " if "transfer" in m.group(0) and "bill" in m.group(0) else " ", subj.lower())
    types = set()
    if "outgoing payment" in low:
        types = set(OUT); low2 = low.replace("outgoing payment", "")
    else:
        low2 = low
    for word, ts in KINDS[1:]:
        if word in low2: types |= ts
    if not types: return None
    m = re.search(r"in the (\d+) minutes before", low)
    win = int(m.group(1)) if m else None
    inc = bool(re.search(r"including this one|counting this one|this one included|this one also counts|including this event", low))
    if re.search(r"\b(same card|this card|the card)\b", low): key = "card"
    elif re.search(r"\b(same device|this device|the device)\b", low): key = "device"
    elif re.search(r"\b(payee|recipient|receiving account)\b", low) and re.search(r"different|senders|payers|accounts sending|sending accounts", low): key = "payee"
    elif re.search(r"\b(customer|they|their|he|she)\b", low) and not re.search(r"\b(this|same) account\b", low): key = "customer"
    else: key = "account"
    if re.search(r"different (agents|mfs agents)", low): agg, field = "distinct", "agent_id"
    elif re.search(r"different (customers|people|users)", low): agg, field = "distinct", "customer.id"
    elif re.search(r"different (devices)", low): agg, field = "distinct", "device_id"
    elif re.search(r"different (accounts|senders|payers|sending accounts)", low): agg, field = "distinct", "account_id"
    elif re.search(r"\b(largest|biggest|highest|maximum)\b", low): agg, field = "max", "amount"
    elif re.search(r"\b(total|sum|added up|combined)\b", low): agg, field = "sum", "amount"
    elif re.search(r"\bmemo\b", low): agg, field = "latest", "memo"
    elif re.search(r"\bmethod\b", low): agg, field = "latest", "method"
    elif re.search(r"\bnew device\b", low) and "device change" in low: agg, field = "latest", "new_device_id"
    elif re.search(r"minutes? (ago|since|have passed|passed)|minutes? before this|minutes? from", low) and win is None: agg, field = "mins", None
    else: agg, field = "count", None
    filt = None
    if re.search(r"fail", low): filt = "failed"
    elif re.search(r"success", low): filt = "ok"
    elif re.search(r"10000 taka or more|at least 10000", low): filt = "big"
    elif re.search(r"100 taka or less|no more than 100\b", low): filt = "small"
    elif re.search(r"never paid|new payee|first time", low): filt = "newpayee"
    hits = [n for n, (t, k, w, i, a, f, _) in FEATURES.items()
            if t == types and k == key and w == win and a == agg and (f == field or agg in ("count", "mins"))
            and (i == inc or agg in ("latest", "mins")) and FILTERS.get(n) == filt]
    if len(hits) == 1: return hits[0]
    if len(hits) > 1:  # e.g. key ambiguity; prefer exact inc match already applied
        raise Fail(f"ambiguous feature {hits}")
    return None


ENUM_PHRASES = [
    (r"(?:the )?customer is (?:an? )?(student|salaried|business|elderly|general)(?: customer)?",
     lambda m: ("event.customer.segment", "eq", m.group(1).upper())),
    (r"(?:the )?customer is (?:an? )?expat famil(?:y|ies)(?: customer)?", lambda m: ("event.customer.segment", "eq", "EXPAT_FAMILY")),
    (r"(?:the )?customer is (?:aged )?60 or (?:more|older)|(?:the )?customer is aged 60\+", lambda m: ("event.customer.age_band", "eq", "60+")),
    (r"(?:the )?customer is aged (18-25|26-35|36-45|46-59)", lambda m: ("event.customer.age_band", "eq", m.group(1))),
    (r"(?:(?:it|the transfer|the payment|the money)(?:'s| is| was) )?sent (?:by|over|via|on|through) (npsb|beftn|rtgs)|the rail is (npsb|beftn|rtgs)",
     lambda m: ("event.rail", "eq", (m.group(1) or m.group(2)).upper())),
    (r"(?:it(?:'s| is| was) )?(?:an )?internal transfer|(?:it(?:'s| is| was) )?sent internally", lambda m: ("event.rail", "eq", "INTERNAL")),
    (r"(?:the card (?:was )?used |it(?:'s| is| was) (?:made |a card payment made )?)online", lambda m: ("event.entry_mode", "eq", "ONLINE")),
    (r"(?:the card (?:was )?used |it(?:'s| is| was) (?:made |a card payment made )?)at a point of sale", lambda m: ("event.entry_mode", "eq", "POS")),
    (r"(?:it(?:'s| is) )?(?:a )?transfer to a payee (?:this customer|they|the customer) (?:has|have) never paid before|the payee is new|(?:it(?:'s| is) )?(?:a )?(?:transfer to )?a new payee",
     lambda m: ("counterparty.is_new", "eq", True)),
    (r"(?:it(?:'s| is) )?(?:a )?transfer to a payee (?:this customer|they|the customer) (?:has|have) paid before",
     lambda m: ("counterparty.is_new", "eq", False)),
    (r"the payee (?:has been|was|is) confirmed (?:by the (?:bank's )?analysts )?as a fraudster|(?:the )?analysts (?:have )?confirmed (?:the|this) payee as a fraudster",
     lambda m: ("counterparty.confirmed_fraud", "eq", True)),
    (r"(?:it(?:'s| is| was) )?made (?:away from|outside) (?:the customer's|their) home(?: city| district)?",
     lambda m: ("txn.geo_is_home", "eq", False)),
    (r"(?:it(?:'s| is| was) )?made (?:in|from) (?:the customer's|their) home(?: city| district)?",
     lambda m: ("txn.geo_is_home", "eq", True)),
]

SUBJECTS = [  # subject phrase (regex on lower-case subject) -> fact; first hit wins
    (r"^(?:the )?(?:payment |transaction |transfer |bill |cash-out )?amount(?: of (?:this|the) (?:payment|transfer|event))?$", "event.amount"),
    (r"account (?:has|can still spend|balance)|available balance|balance", "account.balance"),
    (r"hour", "txn.hour"),
    (r"percent|per ?cent|% of", "txn.amount_pct_of_monthly_avg"),
    (r"days? (?:ago )?since (?:the customer|they) first paid|first paid this payee|days ago.*first paid", "counterparty.first_seen_days"),
    (r"beneficiary", "counterparty.mins_since_beneficiary_add"),
    (r"payee is new|new payee|never paid", "counterparty.is_new"),
    (r"segment", "event.customer.segment"),
    (r"age band|age group", "event.customer.age_band"),
    (r"account (?:was opened|age)|days since the account was opened|opened", "event.customer.account_age_days"),
    (r"last active|inactive|since the customer was last active", "event.customer.last_active_days"),
    (r"average monthly (?:outgoing|spend|out)", "event.customer.avg_monthly_out"),
    (r"usual (?:city|district)|home (?:city|district|geo)", "event.customer.home_geo"),
    (r"\bmemo\b", "event.memo"),
    (r"\brail\b", "event.rail"),
    (r"merchant(?:'s)? category|merchant sells|kind of merchant", "event.merchant.category"),
    (r"merchant(?:'s)? country|country of the merchant", "event.merchant.country"),
    (r"bill being paid|kind of bill|biller(?: category)?|bill category|type of bill", "event.biller_category"),
    (r"entry mode|how the card was used", "event.entry_mode"),
    (r"source country|remittance came from|country the remittance", "event.source_country"),
    (r"payee(?:'s)? bank", "event.counterparty.bank"),
    (r"payee(?:'s)? name|name of the payee", "event.counterparty.name"),
    (r"payee(?:'s)? account", "event.counterparty.account_id"),
    (r"\bagent\b", "event.agent_id"),
    (r"(?:city|district|place) (?:where|it was made|of this)|where (?:this|it) was made|\bgeo\b|location", "event.geo"),
    (r"device (?:used|id)|the device", "event.device_id"),
    (r"card (?:used|id)", "event.card_id"),
    (r"customer(?:'s)? (?:id|identifier)", "event.customer.id"),
]

COMPARATORS = [  # (regex, op); NUM group is the value
    (r"(?:is |was |were |are |has |have )?(?:already )?(?:made |sent |had )?" + NUM + UNIT + r"(?: ago)? or more", "gte"),
    (r"(?:is |was |are )?at least " + NUM + UNIT, "gte"),
    (r"(?:is |was |are )?" + NUM + UNIT + r"(?: ago)? or less", "lte"),
    (r"(?:is |was |are )?(?:no more than|at most) " + NUM + UNIT, "lte"),
    (r"(?:is |was |are )?more than " + NUM + UNIT, "gt"),
    (r"(?:is |was |are )?(?:less|fewer) than " + NUM + UNIT, "lt"),
]


def leaf(s):
    raw = s.strip(" ,;:.")
    low = raw.lower()
    for pat, fn in ENUM_PHRASES:
        m = re.fullmatch(pat, low)
        if m:
            f, op, v = fn(m)
            return {"fact": f, "op": op, "value": v}
    # list / string / missing operators: comparator at the end, subject before it
    for pat, op in ((r"\s+contains any of these,? ignoring case\s*:?\s*(.*)$", "contains_any"),
                    (r"\s+(?:is|are|was) none of (?:these|the following)?\s*:?\s*(.*)$", "not_in"),
                    (r"\s+(?:is|are|was) one of (?:these|the following)?\s*:?\s*(.*)$", "in"),
                    (r"\s+(?:is|was) one of an empty list.*$", "in_empty"),
                    (r"\s+(?:is|was) none of an empty list.*$", "not_in_empty"),
                    (r"\s+(?:is|are|was) missing or null$", "is_missing"),
                    (r"\s+(?:is not equal to|is something other than|does not equal)\s+(.*)$", "neq"),
                    (r"\s+(?:is equal to|equals|is exactly)\s+(.*)$", "eq"),
                    (r"^.*\s+is\s+(.*)$", "eq_last")):
        m = re.search(pat, raw, flags=re.I | re.S)
        if not m: continue
        if op == "eq_last":
            op = "eq"
            subj = raw[:m.start(1)].rstrip()[:-2].rstrip()  # greedy: split on the LAST " is "
        else:
            subj = raw[:m.start()]
        if op == "eq" and re.search(r"\d+" + UNIT + r"(?: ago)? or (?:more|less)|at least|no more than|more than|less than|fewer than", m.group(1).lower()):
            continue  # numeric comparison, handled below
        f = fact_of(subj)
        if op == "in_empty": return {"fact": f, "op": "in", "value": []}
        if op == "not_in_empty": return {"fact": f, "op": "not_in", "value": []}
        if op == "is_missing": return {"fact": f, "op": "is_missing", "value": None}
        v = list_value(f, m.group(1)) if op in ("in", "not_in", "contains_any") else value(enum_value(f, m.group(1)))
        return {"fact": f, "op": op, "value": v}
    # numeric comparator anywhere (features put it mid-phrase)
    for pat, op in COMPARATORS:
        for m in re.finditer(r"(?<![\w-])" + pat + r"(?![\w])", low):
            if re.match(r"\s*minutes before", low[m.end():]) and "in the" in low[max(0, m.start() - 8):m.start()]:
                continue  # that number is the window, not the comparison
            subj = (raw[:m.start()] + " " + raw[m.end():]).strip()
            return {"fact": fact_of(subj, numeric=True, comparator=low[m.start():m.end()]), "op": op, "value": int(m.group(1))}
    raise Fail(f"leaf {raw!r}")


ENUMS = {"event.customer.segment": {"student": "STUDENT", "salaried": "SALARIED", "business": "BUSINESS", "elderly": "ELDERLY",
                                    "expat family": "EXPAT_FAMILY", "general": "GENERAL"},
         "event.rail": {w.lower(): w for w in ("NPSB", "BEFTN", "RTGS", "INTERNAL")},
         "event.entry_mode": {"online": "ONLINE", "pos": "POS", "point of sale": "POS", "a point of sale": "POS"}}


def enum_value(fact, v):
    w = v.strip().strip(".").lower()
    if fact in ENUMS and w in ENUMS[fact]: return f'"{ENUMS[fact][w]}"'
    if fact in ENUMS and w.upper() in ENUMS[fact].values(): return f'"{w.upper()}"'
    return v


def list_value(fact, s):
    try:
        return items(s)
    except Fail:
        if fact not in ENUMS: raise
        words = [w.strip(" .") for w in re.split(r",|\bor\b|\band\b", s) if w.strip(" .")]
        return [value(enum_value(fact, re.sub(r"(?i)\s+customers?$|s$", "", w) if fact == "event.customer.segment" and w.lower() not in ENUMS[fact] else w)) for w in words]


def fact_of(subj, numeric=False, comparator=""):
    low = re.sub(r"\s+", " ", subj.lower()).strip(" ,;:.")
    low = re.sub(r"^(?:the customer's|the customer|their|they|its|it's|it is|the)\s+", "", low) if False else low
    if numeric or re.search(r"\b(latest|last|previous|earlier|most recent)\b", low):
        f = feature_for(subj + " " + comparator)
        if f: return f
        if re.search(r"sim", low) and re.search(r"swap", low): return "f.mins_since_sim_swap"
    for pat, f in SUBJECTS:
        if re.search(pat, low): return f
    raise Fail(f"subject {subj!r}")


def parse(text):
    try:
        out, rest = outcome(text)
        rest = re.sub(r"\s+", " ", rest)
        rest = re.sub(r"(?i)\b(?:if|when|then)\b\s*$", "", rest.strip(" ,.;:"))
        rest = re.sub(r"(?i)^\s*(?:,|\.)?\s*", "", rest)
        rest = re.sub(r"(?i)\s*\.\s*(?:once that matches)?\s*$", "", rest)
        rest = re.sub(r"(?i)\s*,?\s*then\s*$", "", rest)
        return {"when": cond(rest), **out}
    except Fail:
        return None
    except Exception:
        return None

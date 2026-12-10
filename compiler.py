"""English rule texts -> compiled rules, via the Gemini REST API (stdlib only). Cached by exact text.

A ruleset's uncached texts go in ONE request (the free tier limits requests, not rules). Rules that fail
are retried in the background and swapped into the live night when they compile.

Env: GEMINI_API_KEY, NW_MODEL (comma-separated fallback list; a model answering 429/503 is skipped for 60 s), NW_THINKING (default LOW; empty = model default),
NW_COMPILE_TIMEOUT seconds (default 6.5).
"""
import asyncio, collections, json, os, logging, pathlib, re, urllib.request, urllib.error
from parser import parse

log = logging.getLogger("nightwatch.compiler")
HERE = pathlib.Path(__file__).parent
SPEC = (HERE / "rule_language.txt").read_text()
CACHE_FILE = HERE / "rules_cache.json"
CACHE = json.loads(CACHE_FILE.read_text()) if CACHE_FILE.exists() else {}
MODELS = [m.strip() for m in os.environ.get(
    "NW_MODEL", "gemini-3.8-flash,gemini-3.6-flash,gemini-3.5-flash-lite").split(",") if m.strip()]
COOLDOWN = {}  # model -> loop time until which it is skipped
THINKING = os.environ.get("NW_THINKING", "LOW")
TIMEOUT = float(os.environ.get("NW_COMPILE_TIMEOUT", "6.5"))

OPS = {"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"}
DECISIONS = {"APPROVE", "HOLD", "DECLINE"}
REASONS = {"ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM", "CARD_TESTING",
           "DORMANT_REACTIVATION", "NONE"}

SYSTEM = f"""You compile fraud rules, spoken in English by a bank risk desk, into exact JSON rules.
The full rule language and keyword table follow. Obey them exactly.

<rule_language>
{SPEC}
</rule_language>

The input is one or more numbered rule texts. Each text is one independent rule.
Output ONLY one JSON object, no prose, no code fence, with exactly one rule per input text, in input order:
{{"rules": [<rule>, ...]}}  where each <rule> is
{{"when": <condition>, "decision": "APPROVE"|"HOLD"|"DECLINE", "reason": <reason enum>, "freeze": bool, "stop": bool}}

Instructions:
- condition is {{"fact","op","value"}} | {{"all":[...]}} | {{"any":[...]}} | {{"not": c}}. Keep the grouping the text says.
- Map every phrase to exactly one keyword of the table. Pick the feature whose definition matches every detail:
  event types counted, key (account / customer / card / device / payee), window minutes, whether the current
  event counts ("including this one" -> a feature where the current event also counts).
- If the text mentions something the keyword table does not define (a risk score, a window the table lacks),
  use the fact name "undefined.<short_name>" so it reads as missing. Never substitute a near match.
- Values keep their exact JSON type: numbers as integers, true/false as booleans, quoted strings exactly as quoted
  (case, spacing, Bangla kept). If the text names a type ("the number 1", "the string \\"7000\\""), use that type.
- Enum words: "sent by RTGS" -> "RTGS", "elderly customers" -> "ELDERLY", "aged 60 or more" -> "60+", etc.
- Boundaries: "X or more"/"at least X" gte; "X or less"/"no more than X" lte; "more than X" gt; "less than X" lt.
- "is not equal to"/"is something other than" -> neq. "it is not the case that ..." -> not over that group.
  "is missing or null" -> is_missing (value null). "is one of" -> in, "is none of" -> not_in.
  "contains any of these, ignoring case" -> contains_any.
- An empty list or group is kept empty ("one of an empty list" -> in with []; "all of an empty list" -> {{"all": []}}).
- freeze is true only when the text says to freeze the account. stop is true for "don't check any further rules",
  false for "keep checking the rest".
"""


def valid_cond(c, depth=0):
    if not isinstance(c, dict) or depth > 8: return False
    if "all" in c or "any" in c:
        xs = c.get("all", c.get("any"))
        return len(c) == 1 and isinstance(xs, list) and all(valid_cond(x, depth + 1) for x in xs)
    if "not" in c:
        return len(c) == 1 and valid_cond(c["not"], depth + 1)
    return isinstance(c.get("fact"), str) and c.get("op") in OPS and ("value" in c or c["op"] == "is_missing")


def normalize(r):
    """Accept the spec's {"then": {...}} shape too; freeze not said means false."""
    if isinstance(r, dict) and isinstance(r.get("then"), dict):
        r = {**{k: v for k, v in r.items() if k != "then"}, **r["then"]}
    if isinstance(r, dict):
        r.setdefault("freeze", False)
        r = {k: r[k] for k in ("when", "decision", "reason", "freeze", "stop") if k in r}  # drop e.g. a model-made "id"
    return r


def valid(r):
    return (isinstance(r, dict) and valid_cond(r.get("when")) and r.get("decision") in DECISIONS
            and r.get("reason") in REASONS and isinstance(r.get("freeze"), bool) and isinstance(r.get("stop"), bool))


KEY = os.environ.get("GEMINI_API_KEY", "")
log.warning("compiler: models=%s thinking=%s key set=%s", MODELS, THINKING or "default", bool(KEY))


def call_gemini(model, texts, timeout):
    gen = {"responseMimeType": "application/json"}
    if THINKING:
        gen["thinkingConfig"] = {"thinkingLevel": THINKING}
    body = {"systemInstruction": {"parts": [{"text": SYSTEM}]},
            "contents": [{"role": "user", "parts": [{"text": "\n\n".join(f"Rule {i + 1}:\n{t}" for i, t in enumerate(texts))}]}],
            "generationConfig": gen}
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "x-goog-api-key": KEY})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            resp = json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code}: {e.read()[:300]!r}") from None
    parts = resp["candidates"][0]["content"]["parts"]
    out = "".join(p.get("text", "") for p in parts if not p.get("thought"))
    m = re.search(r"[\[{].*[\]}]", out, re.S)
    got = json.loads(m.group(0)) if m else None
    if isinstance(got, dict) and isinstance(got.get("rules"), list):
        got = got["rules"]
    if isinstance(got, dict) and len(texts) == 1:
        got = [got]
    if not isinstance(got, list) or len(got) != len(texts):
        raise ValueError(f"expected {len(texts)} rules, got {json.dumps(got)[:300]}")
    return got


async def llm(texts):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + TIMEOUT
    err = None
    while deadline - loop.time() > 1.5:  # free tier: on 429/503 fall back to the next model
        ready = [m for m in MODELS if COOLDOWN.get(m, 0) <= loop.time()] or MODELS
        model = ready[0]
        try:
            return await asyncio.to_thread(call_gemini, model, texts, max(0.5, deadline - loop.time()))
        except RuntimeError as e:
            if "HTTP 429" not in str(e) and "HTTP 503" not in str(e):
                raise
            err = RuntimeError(f"{model}: {e}")
            COOLDOWN[model] = loop.time() + 60
            if len(ready) == 1:
                await asyncio.sleep(0.5)
    raise err or TimeoutError("no time left")


PARSED = {}  # text -> rule from the deterministic parser, used until the LLM compiles it
INFLIGHT = {}  # text -> future; a text arriving in several nights at once is compiled once
ERRORS = collections.deque(maxlen=5)  # shown on GET /debug; never contains the key
RECENT = collections.deque(maxlen=8)  # last compiled rules, to eyeball translations


def debug():
    now = asyncio.get_event_loop().time()
    return {"models": MODELS, "cooling_down": [m for m, t in COOLDOWN.items() if t > now], "thinking": THINKING,
            "key_set": bool(KEY), "cached_rules": len(CACHE), "parser_fallbacks": len(PARSED), "inflight": len(INFLIGHT),
            "last_errors": list(ERRORS), "recent_compiles": list(RECENT)}


async def compile_texts(texts):
    """Compile several texts with at most one LLM request. Returns {text: rule or None}."""
    texts = list(dict.fromkeys(texts))
    todo = [t for t in texts if t not in CACHE and t not in INFLIGHT]
    if todo:
        loop = asyncio.get_running_loop()
        futs = {t: loop.create_future() for t in todo}
        INFLIGHT.update(futs)
        asyncio.ensure_future(_compile_batch(todo, futs))
    out = {}
    for t in texts:
        out[t] = CACHE[t] if t in CACHE else await asyncio.shield(INFLIGHT[t]) if t in INFLIGHT else CACHE.get(t)
    return out


async def _compile_batch(texts, futs):
    try:
        try:
            if not KEY:
                raise RuntimeError("no GEMINI_API_KEY")
            got = await asyncio.wait_for(llm(texts), TIMEOUT + 0.5)
        except Exception as e:
            log.error("compile failed (%s: %s): %d text(s), first: %s", type(e).__name__, e, len(texts), texts[0][:100])
            ERRORS.append(f"{type(e).__name__}: {e}"[:600])
            got = [None] * len(texts)
        for text, r in zip(texts, got):
            r = normalize(r)
            if r is None:
                continue
            if not valid(r):
                log.error("compile produced invalid rule %r for: %s", r, text[:120])
                ERRORS.append(f"invalid rule {json.dumps(r)[:400]} for: {text[:150]}")
                continue
            if r["decision"] != "DECLINE":
                r["freeze"] = False
            CACHE[text] = r
            RECENT.append({"text": text, "rule": r})
            log.info("compiled: %s -> %s", text[:80], json.dumps(r))
        for text in texts:  # LLM failed on these: fall back to the parser (it refuses anything it can't map)
            if text not in CACHE and text not in PARSED:
                r = parse(text)
                if r is not None and valid(r):
                    PARSED[text] = r
                    log.warning("parser fallback used for: %s", text[:100])
    finally:
        for t in texts:
            INFLIGHT.pop(t, None)
            if not futs[t].done():
                futs[t].set_result(CACHE.get(t))


def assemble(rules):
    return [{"id": r["id"], **(CACHE.get(r["text"]) or PARSED[r["text"]])} for r in rules
            if r["text"] in CACHE or r["text"] in PARSED]


async def compile_ruleset(rs, on_update=None):
    """Enabled rules sorted by (priority, id); a rule that has not compiled yet is left out (never matches).

    If some rules failed and on_update is given, keep retrying them in the background (backoff, ~5 min) and call
    on_update(new_rules) each time more of them compile; on_update returns False when the night no longer needs it.
    """
    rules = sorted((r for r in rs.get("rules", []) if r.get("enabled")), key=lambda r: (r["priority"], r["id"]))
    await compile_texts([r["text"] for r in rules])
    if on_update and any(r["text"] not in CACHE for r in rules):
        asyncio.ensure_future(_retry(rules, on_update))
    return assemble(rules)


async def _retry(rules, on_update):
    for delay in (2, 4, 8, 15, 30, 30, 30, 30, 30, 30, 30, 30):
        await asyncio.sleep(delay)
        missing = [r["text"] for r in rules if r["text"] not in CACHE]
        if not missing:
            return
        before = len(missing)
        await compile_texts(missing)
        if sum(r["text"] not in CACHE for r in rules) < before:
            log.info("background compile recovered %d rule(s)", before - sum(r["text"] not in CACHE for r in rules))
            if on_update(assemble(rules)) is False:
                return
        elif on_update(None) is False:
            return

# Night Watch

Real-time rule engine for BYTE CITY Mission 01. Standard-library Python only (no dependencies). English rules are compiled with the Gemini REST API.

## Run
    GEMINI_API_KEY=... PORT=8000 python3 server.py

Must run as **one process** (state is in memory). Env: `NW_MODEL` (default `gemini-3.8-flash`), `NW_THINKING` (default `LOW`), `NW_COMPILE_TIMEOUT` (default 6.5 s).

## Test
    bash ci.sh                      # everything (also runs in GitHub Actions on every push)
    python3 live_compile.py URL     # real LLM compiles against a deployed service

`GET /debug` shows models, cooldowns, last compile errors and recent translations.

## Files
- `server.py`: HTTP server, validation, per-night ordering (gap timeout), idempotency, ledger and decision pipeline (§10.2)
- `engine.py`: features, built-in facts, condition evaluation (Rule Language §1.3-§2)
- `compiler.py`: English to compiled rule via Gemini, cached by text. `rules_cache.json` is seeded with the Night 0 rules.
- `parser.py`: deterministic fallback when the LLM is down; refuses anything it can't map fully
- `rule_language.txt`: the rule-language spec, used as the compiler prompt

RULES_UPDATE is ACKed at once and compiled in the background; the next event that needs rules waits for the compile.
A ruleset's new texts go to the LLM in one request. If the LLM fails, the parser's version is used and the LLM is
retried in the background (about 5 minutes); late compiles are swapped into the live night.

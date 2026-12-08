# Error Log

## Phase 1 & Phase 2 Recorded Errors

- **2026-12-08 17:12 IST — Pip package installation failed in sandbox**
  - **Symptom:** `pip install` failed with `[Errno 11001] getaddrinfo failed` while resolving PyPI packages.
  - **Root Cause:** Standard terminal sandbox blocks outbound network access.
  - **Fix:** Ran `.\.venv\Scripts\python.exe -m pip install ...` with `BypassSandbox: true`.
  - **Verification:** Confirmed `fastapi`, `uvicorn`, `pydantic`, `google-genai`, `mcp`, `sqlglot`, `psycopg[binary]`, `pytest`, and `httpx` installed in `.venv`.

- **2026-12-08 17:38 IST — `TestClient` / `anyio` hung in Windows sandbox**
  - **Symptom:** `pytest` hung indefinitely inside `TestClient.get("/health")` at `socket.py:_fallback_socketpair` (`ProactorEventLoop._make_self_pipe`).
  - **Root Cause:** Windows sandbox restricts loopback `socket.accept()` needed by Python's `asyncio` self-pipe on Windows.
  - **Fix:** Executed `pytest` and local HTTP server verification commands outside the sandbox (`BypassSandbox: true`).
  - **Verification:** `.\.venv\Scripts\python.exe -m pytest -v` completed in `3.24s` with all 24 tests passing.

- **2026-12-08 17:50 IST — SQLGlot 30.38.0 policy denied valid `AND` operator**
  - **Symptom:** `inspect_sql_policy` rejected valid queries with `POLICY_DENIED: SQL function 'AND' is not permitted.`
  - **Root Cause:** In SQLGlot 30.x, `exp.And` and `exp.Or` inherit from `exp.Connector -> exp.Binary -> exp.Func`.
  - **Fix:** Added `exp.Connector`, `exp.Case`, and `exp.If` to `_ALLOWED_FUNC_TYPES` in `app/sql_policy.py`.
  - **Verification:** `test_policy_allows_valid_select_cte_and_subquery` and all 24 tests pass.

- **2026-12-08 17:53 IST — Live Gemini `group_by` validation error and upstream 503**
  - **Symptom:** Live `POST /api/v1/analyze` initially returned `502 invalid_model_response` (`Phase 1 planned outcome supports only group_by=['month'].`); a later live probe returned `502 gemini_upstream_error` due to Gemini `503 UNAVAILABLE` high-demand error.
  - **Root Cause:** `GeminiPlanOutput.group_by` lacked an explicit schema description requiring `['month']`; the later failure was a transient upstream Gemini capacity 503.
  - **Fix:** Added explicit `Field(description=...)` on `GeminiPlanOutput.group_by` in `app/schemas.py`, updated `build_gemini_prompt_context` in `app/semantic_context.py`, and normalized `group_by` casing in `app/gemini_service.py`.
  - **Verification:** Verified safe `502` handling and zero secret leakage in server logs; live Gemini `200 OK` re-verification remains subject to upstream model availability.

- **2026-12-08 17:40 IST — Local PostgreSQL unavailable on host**
  - **Symptom:** Neither `psql`, `pg_ctl`, `C:\Program Files\PostgreSQL`, nor `docker` exists on the machine, and no `DATABASE_URL` is configured.
  - **Root Cause:** PostgreSQL server has not been provisioned locally yet.
  - **Fix / Status:** Implemented PostgreSQL schema, idempotent seed script, and Psycopg 3 read-only executor per `prj-desc.txt` and user confirmation; live DB seeding and live DB-backed execution checks remain blocked until PostgreSQL is available.

# prox_core_unused — dead modular files, kept for reference only

These five files are **not imported by the running app**. `backend/app.py`
never imports `config`, `database`, `models`, `security` or `otp_extractor`
(it inlines its own copies of all of them). They were moved here from the
flat zip root so they stop looking like the live code path.

- `config.py` — env vars, CORS origins, `DB_PATH`, and a
  `require_dashboard_auth` that raises 503 when `DASHBOARD_TOKEN` is
  unset (stricter than `app.py`'s version, which returns `True` — i.e.
  open — when the token is unset; see the main report).
- `database.py` — SQLite WAL factory + schema (19 tables) + audit writer.
  `app.py`'s `_ensure_db_schema` is a near-copy with 12 extra tables.
- `models.py` — Pydantic request models. `app.py` redefines the same
  models inline (with small differences, e.g. `CheckRequest` gains a
  `force` field and 91/0-prefix stripping in `app.py`).
- `security.py` — Fernet key loading (`PROX_CREDENTIAL_ENCRYPTION_KEY`
  or auto-generated `.prox_credential.key`). `app.py`'s `_fernet()` is
  the same logic, inlined.
- `otp_extractor.py` — regex OTP extractor returning `(code, confidence)`.
  `app.py` has three more OTP extractors (`extract_otp`,
  `_dev_extract_otp`, `_extract_otp`) with different patterns.

Do **not** add this folder to `sys.path` and do **not** import from it
as-is: `database.py` / `security.py` do `from config import DB_PATH`,
which only works if this folder itself is on the path. Rewiring
`app.py` onto these modules is a real refactor — it was deliberately
not attempted in the clean copy, because it cannot be verified without
running the app. If you do it later, fix those imports to relative
(`from .config import …`) or package imports first, then delete the
duplicated inline code in `app.py` in the same change, and run the
full test suite.

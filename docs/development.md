# Development

Tallyport is developed on Windows 10 or 11 with Python 3.14 (64-bit). Everything runs against Plaid Sandbox; never use real bank data or Production keys.

## Setup

```powershell
py -3.14 -m venv .venv
.venv\Scripts\python -m pip install --require-hashes --no-deps -r requirements/runtime.txt -r requirements/dev.txt
```

Sandbox keys come from the user environment variables `PLAID_CLIENT_ID` and `PLAID_SECRET` until M2 moves them into Windows Credential Manager. Use the **Sandbox** secret from the Plaid Dashboard's Keys page. Never put keys in a file, a command line or a chat.

## Checks (the same as CI)

```powershell
.venv\Scripts\ruff check . ; .venv\Scripts\ruff format --check .
.venv\Scripts\mypy
.venv\Scripts\coverage run -m pytest -m "not sandbox" ; .venv\Scripts\coverage report
.venv\Scripts\python tools/licenses.py check
.venv\Scripts\python tools/licenses.py notices --check
.venv\Scripts\python tools/repo_checks.py all
```

Live Sandbox tests (`-m sandbox`) create and then remove a Sandbox Item, and compare Plaid's response fields with the recordings in `tests/fixtures/recorded/`:

```powershell
.venv\Scripts\python -m pytest -m sandbox
```

## Dependencies

Edit `requirements/runtime.in` (shipped) or `requirements/dev.in` (build and test only). Then re-lock with `pip-compile --generate-hashes --allow-unsafe --strip-extras --no-emit-index-url --output-file requirements/<name>.txt requirements/<name>.in`. Regenerate the notices with `python tools/licenses.py notices`. A new dependency needs the owner's approval and a license on the allowlist in `docs/PLAN.md`.

## Tests

- `tests/baseline/` runs upstream plaid-sync's code, unchanged, against recorded Sandbox responses, and pins today's behaviour. Tests named `test_quirk_*` capture behaviour the plan replaces; the lane that replaces one updates it in the same change.
- Fixtures never contain a Plaid token; `tests/test_repository.py` enforces this.

## Spikes (M0)

`spikes/` holds the M0 experiments, kept for reference: the new Plaid SDK (`plaid_sdk_spike.py`), SQLCipher (`sqlcipher_spike.py`), wxPython (`wx_spike.py`) and the local Link page (`link_spike.py`). They are not shipped.

## Lanes

The parallel lanes, worktrees and review points are described in `CLAUDE.md` and `docs/PLAN.md` (Parallel execution).

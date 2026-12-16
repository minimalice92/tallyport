<p align="center"><img src="../assets/icons/tallyport.svg" alt="Tallyport logo" width="64" height="64"></p>

<h1 align="center">Development</h1>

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

## Logging

Every process calls `tallyport.secrets.logsetup.setup_logging(<process>)` as the first thing in its `main`, before anything that could log, print or raise. `<process>` is `"tray"`, `"worker"` or `"cli"`.

```python
from tallyport.secrets.logsetup import setup_logging


def main() -> int:
    setup_logging("worker", level=settings_level)  # first line
    ...
```

What it does (CLAUDE.md rules 4 and 19):

- Logs go to `%LOCALAPPDATA%\<app-id>\logs\<process>.log`, UTF-8, rotated at 1 MB with 5 old copies. The root logger gets this one handler only.
- Every record is scrubbed twice: where it is created and again when formatted, traceback included. The scrubber removes every secret the process has read from or written to the secret store, anything shaped like a Plaid token or key, values of secret-named fields, and amounts, balances, account numbers and transaction text in dumped Plaid responses. Error codes and request IDs stay.
- Windowed builds have `sys.stdout` and `sys.stderr` set to `None`; they are replaced with streams that write to the log, so a stray `print` can't crash the tray or the worker. The console CLI keeps its real streams: in MCP stdio mode, stdout carries protocol messages only.
- `sys.excepthook`, `threading.excepthook` and `sys.unraisablehook` write crashes to the log; Python warnings are captured too.

Rules for new code: use `logging.getLogger(__name__)`; never add another handler (it would bypass the scrubber); log error codes and request IDs, never response bodies, amounts or account numbers; and start child processes with `DEVNULL` pipes and `CREATE_NO_WINDOW`. A new log path that doesn't go through this setup is a bug.

## Spikes (M0)

`spikes/` holds the M0 experiments, kept for reference: the new Plaid SDK (`plaid_sdk_spike.py`), SQLCipher (`sqlcipher_spike.py`), wxPython (`wx_spike.py`) and the local Link page (`link_spike.py`). They are not shipped.

## Lanes

The parallel lanes, worktrees and review points are described in `CLAUDE.md` and `docs/PLAN.md` (Parallel execution).

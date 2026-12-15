> **Never paste real data.** No logs, amounts, balances, account numbers, Plaid keys or access tokens. Help → Export diagnostics produces a scrubbed file; describe the problem with Plaid Sandbox data where you can.

## What and why

## Checklist

- [ ] Every commit is signed off (`git commit -s`)
- [ ] Plaid Sandbox only: no real bank data, Production keys or real connections anywhere in this change
- [ ] Tests added or updated; `ruff`, `mypy`, `pytest` and `tools/repo_checks.py all` pass locally
- [ ] User-facing docs and `CHANGELOG.md` updated for any visible change
- [ ] New source files start with `SPDX-License-Identifier: Apache-2.0`
- [ ] No new dependency, or it is approved, on the license allowlist, and `THIRD-PARTY-NOTICES.txt` is regenerated

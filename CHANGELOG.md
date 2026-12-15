# Changelog

All notable changes to Tallyport are recorded here, in [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) format.

## [Unreleased]

### M0 Foundation

- **License:** Apache-2.0 for new code, with plaid-sync's MIT notice kept in NOTICE and on the files that came from it.
- **Repository files:** TRADEMARKS, CONTRIBUTING (DCO sign-off), CODE_OF_CONDUCT, SECURITY, PRIVACY, issue and pull request templates, CODEOWNERS and Dependabot.
- **Dependencies:** a Python 3.14 project layout, with dependencies locked with hashes, a license allowlist check and a generated THIRD-PARTY-NOTICES.txt.
- **CI:** runs on a Windows runner (lint, strict types, tests with an 85% coverage floor, license and notices checks, repository checks, DCO). A weekly live Sandbox job checks for response drift.
- **Baseline tests:** they capture upstream plaid-sync's sync behaviour on recorded Sandbox responses.
- **Spikes:** the plaid-python 48 SDK on Sandbox, SQLCipher on Windows (packed one-file), wxPython packed without numpy, and a hardened local Link page: an OAuth bank linked in Sandbox through a pop-up with no `redirect_uri`, and a Trial session reached a real bank's login screen and was cancelled, with no Item created. Results are recorded in docs/PLAN.md, Implementation notes.

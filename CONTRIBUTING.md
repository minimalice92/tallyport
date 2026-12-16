<p align="center"><img src="assets/icons/tallyport.svg" alt="Tallyport logo" width="64" height="64"></p>

<h1 align="center">Contributing to Tallyport</h1>

Thanks for helping. Please read this first. Everything in this repository is public.

## Ground rules

- **Plaid Sandbox only.** Develop and test against Plaid Sandbox. Never use real bank data, Production keys or a real bank connection in code, tests, fixtures, screenshots, issues or pull requests.
- **Never paste real data.** That means logs, amounts, account numbers, Plaid keys and access tokens. Reproduce a problem with Sandbox data instead.
- **Read-only.** Tallyport only reads data. Pull requests that move money or request write products are declined.
- **Secrets never touch disk.** Keys and tokens live only in Windows Credential Manager. Every log path goes through the scrubber.

## Sign your commits (DCO)

Every commit needs a Developer Certificate of Origin sign-off (<https://developercertificate.org>):

```
git commit -s
```

This adds `Signed-off-by: Your Name <you@example.com>`. Your GitHub username and your GitHub no-reply address are enough; you don't need your legal name. CI fails a pull request that has a commit without a sign-off.

New source files start with `SPDX-License-Identifier: Apache-2.0`. Files that came from plaid-sync keep their MIT notice.

## Workflow

1. Open an issue first for anything larger than a small fix.
2. Branch from the default branch and keep each pull request to one change.
3. Run the checks locally (`docs/development.md`): lint, types, tests and repository checks.
4. Update the user-facing docs and `CHANGELOG.md` in the same pull request as a visible change.
5. CI must be green. The maintainers review, and the project owner approves.

Adding a dependency needs approval. Its license must be on the allowlist in `docs/PLAN.md` (Dependencies and licenses), and `THIRD-PARTY-NOTICES.txt` is regenerated in the same pull request.

Small, generic fixes to the sync engine may also be offered upstream to plaid-sync.

## Conduct

This project follows the [Code of Conduct](CODE_OF_CONDUCT.md).

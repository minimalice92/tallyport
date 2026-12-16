<p align="center"><img src="assets/icons/tallyport.svg" alt="Tallyport logo" width="64" height="64"></p>

<h1 align="center">Security policy</h1>

## Reporting a vulnerability

Report vulnerabilities privately through GitHub. Open the repository's **Security** tab and choose **Report a vulnerability**. Don't open a public issue for a security problem.

Never include real bank data, Plaid keys, access tokens, logs or account details in a report. Reproduce the problem with Plaid Sandbox data.

You'll get an acknowledgement within 7 days. Fixed issues are credited in the changelog unless you ask otherwise.

## Supported versions

Before 1.0, only the latest commit on the default branch is supported. From 1.0 on, the latest released version is supported.

## Scope

The threat model and controls are in the project plan (`docs/PLAN.md`, Security and privacy), with more detail in `docs/security.md` once that is written. Reports are especially welcome on any path where a Plaid secret, access token or database key could reach disk, a log, an export or another program.

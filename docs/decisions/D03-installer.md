<p align="center"><img src="../../assets/icons/tallyport.svg" alt="Tallyport logo" width="64" height="64"></p>

<h1 align="center">D3: Installer</h1>

Status: settled, 2026-12-14

## Context

A per-user install with no admin rights must register the scheduled task, shortcuts and startup entry, and must uninstall cleanly.

## Decision

Inno Setup, with `PrivilegesRequired=lowest`.

## Consequences

Free, scriptable and mature. A small helper DLL writes the installer's Plaid keys straight to Credential Manager. Its authors ask commercial users to buy a license, so a paid edition would buy one.

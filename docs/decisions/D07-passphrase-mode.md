<img src="../../assets/icons/tallyport.svg" alt="Tallyport logo" width="48" height="48">

# D7: Passphrase mode

Status: settled, 2026-12-14

## Context

An unattended app can't ask for a passphrase at every scheduled sync.

## Decision

Dropped. The database key is a random 256-bit key held only in Credential Manager.

## Consequences

Malware running as the same Windows user is not fully preventable (plan, Security and privacy). Backups use a separate backup passphrase, kept in Credential Manager so backups run unattended.

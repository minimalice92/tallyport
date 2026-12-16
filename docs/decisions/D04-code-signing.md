<p align="center"><img src="../../assets/icons/tallyport.svg" alt="Tallyport logo" width="64" height="64"></p>

<h1 align="center">D4: Code signing</h1>

Status: settled, 2026-12-14

## Context

Unsigned executables trigger SmartScreen and antivirus attention. Free signing (SignPath Foundation) needs an earlier release.

## Decision

1.0 ships unsigned, with the SmartScreen warning documented. After the first release, apply to SignPath Foundation for community builds. A paid edition signs under its own identity.

## Consequences

The release workflow has one signing step that runs only when signing secrets exist. Every release carries checksums, an SBOM and provenance attestations.

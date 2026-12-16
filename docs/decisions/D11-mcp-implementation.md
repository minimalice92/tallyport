<p align="center"><img src="../../assets/icons/tallyport.svg" alt="Tallyport logo" width="64" height="64"></p>

<h1 align="center">D11: MCP implementation</h1>

Status: settled, 2026-12-14

## Context

AI access must add no runtime dependencies and stay small and safe.

## Decision

A minimal MCP server on the standard library. The official MCP Python SDK is used only as the CI conformance client.

## Consequences

The app owns protocol negotiation for three revisions, and CI checks conformance.

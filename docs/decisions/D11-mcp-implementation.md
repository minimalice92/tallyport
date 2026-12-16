# <img src="../../assets/icons/tallyport.svg" alt="" width="32" height="32" align="top"> D11: MCP implementation

Status: settled, 2026-12-14

## Context

AI access must add no runtime dependencies and stay small and safe.

## Decision

A minimal MCP server on the standard library. The official MCP Python SDK is used only as the CI conformance client.

## Consequences

The app owns protocol negotiation for three revisions, and CI checks conformance.

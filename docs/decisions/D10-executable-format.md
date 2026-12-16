<p align="center"><img src="../../assets/icons/tallyport.svg" alt="Tallyport logo" width="64" height="64"></p>

<h1 align="center">D10: Executable format</h1>

Status: settled, 2026-12-14

## Context

Users need simple executables, and the CLI needs a console for MCP over stdio.

## Decision

One packed .exe per program (PyInstaller one-file): the tray app and the worker built windowed, and `tallyport-cli` built as a console program.

## Consequences

Start-up is slower and antivirus pays more attention. M0 measured about 1.3 to 1.8 s per worker launch, under the 3 s threshold, so no warm worker is needed.

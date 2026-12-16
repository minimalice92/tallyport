<p align="center"><img src="../../assets/icons/tallyport.svg" alt="Tallyport logo" width="64" height="64"></p>

<h1 align="center">D2: GUI toolkit</h1>

Status: settled, 2026-12-14

## Context

The app needs a tray icon and one settings window that look and behave like Windows itself, including accessibility (N10).

## Decision

wxPython, with one Properties-style tabbed window (General, Connections, Activity, Options).

## Consequences

Native Win32 controls give keyboard access, scaling, screen readers and high contrast for free. wxPython 4.3 is 64-bit only. It declares numpy, but the M0 spike showed the app runs and packs without it, so builds exclude it.

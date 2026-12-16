<p align="center"><img src="../../assets/icons/tallyport.svg" alt="Tallyport logo" width="64" height="64"></p>

<h1 align="center">D5: Sync schedule</h1>

Status: settled, 2026-12-14

## Context

Data should be fresh without wasting calls, on a PC that is sometimes asleep.

## Decision

Every 6 hours at 00:00, 06:00, 12:00 and 18:00 local time, plus at logon and on wake. Times and frequency are configurable in Options.

## Consequences

Each product has its own due-schedule (Sync performance and progress). Bank refresh is never scheduled, only manual.

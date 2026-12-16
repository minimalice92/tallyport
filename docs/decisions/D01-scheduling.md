<p align="center"><img src="../../assets/icons/tallyport.svg" alt="Tallyport logo" width="64" height="64"></p>

<h1 align="center">D1: Scheduling</h1>

Status: settled, 2026-12-14

## Context

Syncs must survive the tray app closing or crashing, and catch up after sleep, reboot or missed runs. Options compared in the plan: a timer in the tray, Task Scheduler with a worker, a Windows service.

## Decision

Windows Task Scheduler runs a headless worker (`worker.exe sync`); the tray app is its controller and starts the same worker for Sync now (option B).

## Consequences

Two executables, and the installer registers a per-user task. Windows handles missed starts ("run as soon as possible after a missed start"). A service was rejected because it runs as a system account and can't read the user's Credential Manager.

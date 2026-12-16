# SPDX-License-Identifier: Apache-2.0
"""The tray app (lane E, M5): tray icon, the one Properties-style window, first-run
wizard, Help and About, notifications and power events.

Logic lives in plain modules (presenters and models) with unit tests that need no
display; the wx widgets in `ui.wxui` stay thin. All user-visible text is in
`ui.glossary` (rule 22). The tray never calls Plaid: it starts the worker (rule 5).
"""

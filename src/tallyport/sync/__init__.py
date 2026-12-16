# SPDX-License-Identifier: Apache-2.0
"""The sync engine (lane C): plans a run, syncs banks in parallel through the
connection provider and the product modules, and hands each bank's update to the
single writer (rules 5, 18, 21, 23)."""

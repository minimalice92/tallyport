# SPDX-License-Identifier: Apache-2.0
"""The headless worker (lane D, M4): the only process that calls Plaid (rule 5).

Commands, exit codes and file formats are in `tallyport.contracts.worker`. The
entry point is `tallyport.worker.main`; the packed build is windowed, so nothing
here writes to a console (rule 19).
"""

# SPDX-License-Identifier: Apache-2.0
"""`python -m tallyport.worker <command>` and the PyInstaller entry point."""

import sys

from tallyport.worker.main import main

if __name__ == "__main__":
    sys.exit(main())

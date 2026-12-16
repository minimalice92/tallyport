# SPDX-License-Identifier: Apache-2.0
"""`python -m tallyport.ui`: the tray app (packed as `<app-id>.exe`)."""

import sys

from tallyport.ui.app import main

if __name__ == "__main__":
    sys.exit(main())

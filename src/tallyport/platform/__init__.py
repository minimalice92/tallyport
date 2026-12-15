# SPDX-License-Identifier: Apache-2.0
"""Windows platform seams owned by the worker lane (rule 14).

`task_xml` builds and reads the Task Scheduler definition (pure Python, testable
anywhere). `windows` holds the only code that calls schtasks.exe, the Win32 mutex
API and the process clock; everything else uses the `contracts.platform` Protocols.
"""

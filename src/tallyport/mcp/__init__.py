# SPDX-License-Identifier: Apache-2.0
"""The built-in, read-only MCP server (F35, D11; plan: AI access).

Written on the standard library only (rule 24): the official MCP SDK is a CI test
dependency, never a runtime one. Layers:

- `protocol`: JSON-RPC 2.0 and the MCP methods (initialize with version
  negotiation, ping, tools, resources), independent of any transport.
- `data`, `results` and `tools`: the ten tools, reading views only through
  `tallyport.reader`, with hidden account groups filtered inside the server.
- `stdio` and `http`: the two transports. stdio writes nothing but protocol
  messages to standard output; the HTTP transport is hosted by the tray.
"""

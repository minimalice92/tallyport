# SPDX-License-Identifier: Apache-2.0
"""Builds the MCP server both transports share."""

from __future__ import annotations

from pathlib import Path

from tallyport import __version__
from tallyport.branding import Identity, identity
from tallyport.contracts.platform import SecretStore
from tallyport.mcp.data import ReaderOpener
from tallyport.mcp.protocol import Server
from tallyport.mcp.tools import INSTRUCTIONS, Clock, Toolbox, utc_now
from tallyport.reader import SqlReader, open_reader


def reader_opener(
    store: SecretStore, *, path: Path | None = None, ident: Identity | None = None
) -> ReaderOpener:
    """Opens the app's database read-only with the key from `store`, once per request."""

    def open_() -> SqlReader:
        return open_reader(store, path=path, ident=ident)

    return open_


def build_server(
    opener: ReaderOpener, *, ident: Identity | None = None, clock: Clock = utc_now
) -> Server:
    ident = ident or identity()
    return Server(
        Toolbox(opener, clock=clock, ident=ident),
        name=ident.app_id,
        version=__version__,
        instructions=INSTRUCTIONS,
    )

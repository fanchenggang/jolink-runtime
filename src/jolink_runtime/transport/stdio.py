"""stdio entry point for the joLink Runtime MCP server."""

from __future__ import annotations

import logging
import sys

from ..core.diagnostic_logging import (
    configure_private_diagnostic_logging,
    diagnostic_log_level,
)


def _configure_stderr_logging() -> None:
    """Keep stdout exclusively reserved for MCP protocol messages."""
    level = diagnostic_log_level()
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        stream=sys.stderr,
        force=True,
    )
    for handler in logging.getLogger().handlers:
        handler.setLevel(level)
    # HTTP trigger URLs and headers may contain application-specific data.
    for name in ("httpx", "httpcore", "mcp"):
        logging.getLogger(name).setLevel(max(level, logging.WARNING))
    diagnostics = configure_private_diagnostic_logging()
    logging.getLogger(__name__).info(
        "jolink.stdio.logging.ready private_log_status=%s private_log=%s",
        diagnostics.get("status"),
        diagnostics.get("log_file") or "-",
    )


class _RequestStream:
    """Reject unsupported discovery before SDK validation expands the entire request union."""

    def __init__(self, incoming, outgoing):
        self.incoming, self.outgoing = incoming, outgoing

    async def __aenter__(self):
        await self.incoming.__aenter__()
        return self

    async def __aexit__(self, *args):
        return await self.incoming.__aexit__(*args)

    async def __aiter__(self):
        from mcp import types
        from mcp.shared.message import SessionMessage
        from .process_observer import trace_stage

        async for item in self.incoming:
            message = item.message.root if isinstance(item, SessionMessage) else None
            if getattr(message, "method", None) == "server/discover":
                if isinstance(message, types.JSONRPCRequest):
                    error = types.JSONRPCError(
                        jsonrpc="2.0", id=message.id,
                        error=types.ErrorData(code=-32601, message="Method not found: server/discover"),
                    )
                    await self.outgoing.send(SessionMessage(types.JSONRPCMessage(error)))
                continue
            if getattr(message, "method", None) == "notifications/initialized":
                trace_stage("idle")
            yield item
        trace_stage("client_eof")


async def run_stdio() -> None:
    import mcp.server.stdio
    from mcp.server.lowlevel import NotificationOptions
    from ..launch.runtime_preparation import RuntimePreparation
    from ..server.mcp_server import create_mcp_server

    from ..discovery_hook import sync_installed_hooks
    sync_installed_hooks()
    server = create_mcp_server(preparation=RuntimePreparation())
    async with mcp.server.stdio.stdio_server() as (
        read_stream,
        write_stream,
    ):
        await server.run(
            _RequestStream(read_stream, write_stream),
            write_stream,
            server.create_initialization_options(
                notification_options=NotificationOptions(),
                experimental_capabilities={},
            ),
        )


def serve() -> None:
    import anyio

    _configure_stderr_logging()
    anyio.run(run_stdio)


def main() -> int:
    from .process_observer import observe_server
    return observe_server()


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["main", "run_stdio"]

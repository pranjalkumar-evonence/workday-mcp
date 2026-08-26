"""
Workday MCP server.

Exposes read-only Workday REST API v1.0 tools over the MCP Streamable HTTP
transport, suitable for deployment on Google Cloud Run.

Run locally:
    export WORKDAY_TENANT=...
    export WORKDAY_HOST=...
    export WORKDAY_CLIENT_ID=...
    export WORKDAY_CLIENT_SECRET=...
    python server.py

The server listens on 0.0.0.0:$PORT (default 8080) at the /mcp path.
"""

from __future__ import annotations

import logging
import os
import sys
from dotenv import load_dotenv

from mcp.server.fastmcp import FastMCP

from tools import register_tools
from workday_client import WorkdayClient, WorkdayConfigError

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("workday-mcp")

REQUIRED_ENV_VARS = ("WORKDAY_TENANT", "WORKDAY_HOST", "WORKDAY_CLIENT_ID", "WORKDAY_CLIENT_SECRET")


def _validate_startup_env() -> None:
    """Fail fast with a clear message if required Workday config is missing."""
    missing = [name for name in REQUIRED_ENV_VARS if not os.environ.get(name)]
    if missing:
        logger.error(
            "Missing required environment variable(s): %s. "
            "Set them before starting the server (see README.md).",
            ", ".join(missing),
        )
        sys.exit(1)


# --------------------------------------------------------------------------
# Workday client: created lazily (once) and shared across all tool calls.
# --------------------------------------------------------------------------
_client: WorkdayClient | None = None


def get_client() -> WorkdayClient:
    global _client
    if _client is None:
        try:
            _client = WorkdayClient()
        except WorkdayConfigError as exc:
            # Surfaced to the caller as a clean MCP tool error rather than a
            # stack trace (see tools.py / mcp's built-in exception handling).
            raise exc
    return _client


# --------------------------------------------------------------------------
# MCP server setup
# --------------------------------------------------------------------------
PORT = int(os.environ.get("PORT", 8080))

mcp = FastMCP(
    name="workday-mcp",
    instructions=(
        "Read-only tools for querying Workday HCM data (workers, "
        "organizations, supervisory organizations, locations, job "
        "profiles, and cost centers) via the Workday REST API v1.0."
    ),
    host="0.0.0.0",
    port=PORT,
)

register_tools(mcp, get_client)


if __name__ == "__main__":
    load_dotenv()
    _validate_startup_env()
    logger.info("Starting Workday MCP server on 0.0.0.0:%s (streamable-http, path=/mcp)", PORT)
    mcp.run(transport="streamable-http")

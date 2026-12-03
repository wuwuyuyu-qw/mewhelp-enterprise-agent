"""Expose the existing synthetic MCP server only on the private Compose network."""
import sys


if __name__ == "__main__":
    service, = sys.argv[1:]
    if service == "logistics":
        from mcp_servers.logistics_server import mcp
    elif service == "aftersales":
        from mcp_servers.aftersales_server import mcp
    else:
        raise SystemExit("Expected logistics or aftersales")
    mcp.settings.host = "0.0.0.0"
    mcp.run(transport="streamable-http")

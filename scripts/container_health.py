"""Require a bearer challenge on the local MCP route without sending credentials."""

import os
import sys
from http.client import HTTPConnection

port = int(os.environ.get("OPENPROJECT_MCP_HTTP_PORT", "8000"))
connection = HTTPConnection("127.0.0.1", port, timeout=3)
connection.request("HEAD", "/mcp")
response = connection.getresponse()
if response.status != 401 or not response.getheader("WWW-Authenticate", "").startswith("Bearer"):
    sys.exit(f"Expected a bearer challenge from /mcp, got HTTP {response.status}")

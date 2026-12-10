"""Web UI HTTP/SSE server adapter boundary.

Serves ui/ static assets and JSON/SSE pipeline endpoints backed directly by
the Python pipeline engine, isolated from the 100% stdlib core.
"""

from __future__ import annotations

from onboard.server.http_server import OnboardHTTPServer, create_server, run_server
from onboard.server.multipart import MultipartParseError, UploadParseResult, parse_and_store_upload
from onboard.server.sse import build_run_sse_frames, classify_sse_event_type, format_sse_frame

__all__ = [
    "MultipartParseError",
    "OnboardHTTPServer",
    "UploadParseResult",
    "build_run_sse_frames",
    "classify_sse_event_type",
    "create_server",
    "format_sse_frame",
    "parse_and_store_upload",
    "run_server",
]

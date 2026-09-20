"""Bound request bodies before multipart parsing, including chunked requests."""
from tempfile import SpooledTemporaryFile

from starlette.responses import JSONResponse


class BodyLimitMiddleware:
    def __init__(self, app, max_bytes=17 * 1024 * 1024):
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] not in {"POST", "PUT", "PATCH"}:
            return await self.app(scope, receive, send)
        # Buffer to a bounded spool before invoking FastAPI's multipart parser.
        # Content-Length alone is insufficient for chunked or dishonest clients.
        headers = dict(scope.get("headers", []))
        try:
            declared = int(headers.get(b"content-length", b"0"))
        except ValueError:
            declared = self.max_bytes + 1
        if declared > self.max_bytes or declared < 0:
            return await JSONResponse({"detail": "Request body too large"}, 413)(scope, receive, send)
        with SpooledTemporaryFile(max_size=512 * 1024) as body:
            size = 0
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    return
                chunk = message.get("body", b"")
                size += len(chunk)
                if size > self.max_bytes:
                    return await JSONResponse({"detail": "Request body too large"}, 413)(scope, receive, send)
                body.write(chunk)
                if not message.get("more_body", False):
                    break
            body.seek(0)
            remaining = size

            async def bounded_receive():
                nonlocal remaining
                chunk = body.read(min(65536, remaining))
                remaining -= len(chunk)
                return {"type": "http.request", "body": chunk, "more_body": remaining > 0}

            await self.app(scope, bounded_receive, send)

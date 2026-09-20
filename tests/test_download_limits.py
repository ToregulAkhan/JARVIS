import pytest

from app import safe_http
from app.api.body_limit import BodyLimitMiddleware


@pytest.mark.parametrize("address", ["127.0.0.1", "10.0.0.1", "169.254.169.254", "::1", "::ffff:127.0.0.1"])
def test_private_resolved_addresses_rejected(monkeypatch, address):
    monkeypatch.setattr(safe_http.socket, "getaddrinfo", lambda *a, **k: [(None, None, None, None, (address, 443))])
    with pytest.raises(ValueError):
        safe_http.public_target("https://example.com/article")


def test_redirect_checked_before_second_connection(monkeypatch):
    def resolve(host, *a, **k):
        address = "8.8.8.8" if host == "public.example" else "127.0.0.1"
        return [(None, None, None, None, (address, 443))]
    monkeypatch.setattr(safe_http.socket, "getaddrinfo", resolve)
    connected = []

    class Response:
        status = 302
        headers = {"Location": "http://private.example/admin"}
        def close(self):
            pass

    class Pool:
        def __init__(self, address, *a, **k):
            connected.append(address)
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def urlopen(self, *a, **k):
            assert k["preload_content"] is False
            return Response()

    monkeypatch.setattr(safe_http.urllib3, "HTTPSConnectionPool", Pool)
    with pytest.raises(ValueError):
        safe_http.download_html("https://public.example", timeout=5, max_bytes=20, headers={})
    assert connected == ["8.8.8.8"]


def test_stream_aborts_before_reading_rest(monkeypatch):
    monkeypatch.setattr(safe_http.socket, "getaddrinfo", lambda *a, **k: [(None, None, None, None, ("8.8.8.8", 443))])
    closed = []

    class Response:
        status = 200
        headers = {"Content-Type": "text/html"}
        def stream(self, **kwargs):
            yield b"a" * 11
            pytest.fail("Downloader continued after reaching limit")
        def close(self):
            closed.append(True)

    class Pool:
        def __init__(self, *a, **k):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def urlopen(self, *a, **k):
            return Response()

    monkeypatch.setattr(safe_http.urllib3, "HTTPSConnectionPool", Pool)
    with pytest.raises(ValueError, match="size limit"):
        safe_http.download_html("https://public.example", timeout=5, max_bytes=10, headers={})
    assert closed == [True]


@pytest.mark.asyncio
async def test_chunked_body_rejected_before_parser():
    async def app(*args):
        pytest.fail("Multipart parser must not run on oversized body")
    messages = iter([
        {"type": "http.request", "body": b"123", "more_body": True},
        {"type": "http.request", "body": b"456", "more_body": False},
    ])
    async def receive():
        return next(messages)
    responses = []
    async def send(message):
        responses.append(message)
    await BodyLimitMiddleware(app, max_bytes=5)({"type": "http", "method": "POST", "headers": []}, receive, send)
    assert responses[0]["status"] == 413

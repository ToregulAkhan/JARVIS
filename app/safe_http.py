"""Size-limited public HTTP downloads with DNS pinning on every redirect."""
import ipaddress
import socket
import time
from urllib.parse import urljoin, urlsplit

import urllib3


def public_target(url):
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Only public HTTP(S) URLs without credentials are allowed")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    addresses = {item[4][0] for item in socket.getaddrinfo(parsed.hostname, port, type=socket.SOCK_STREAM)}
    if not addresses or any(not ipaddress.ip_address(address).is_global for address in addresses):
        raise ValueError("Private, local and reserved addresses are forbidden")
    return parsed, port, sorted(addresses)[0]


def download_html(url, *, timeout, max_bytes, headers):
    deadline = time.monotonic() + timeout
    for _ in range(6):
        parsed, port, address = public_target(url)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Download deadline exceeded")
        hostname = parsed.hostname.encode("idna").decode("ascii")
        host_header = f"[{hostname}]" if ":" in hostname else hostname
        if port != (443 if parsed.scheme == "https" else 80):
            host_header += f":{port}"
        pool_class = urllib3.HTTPSConnectionPool if parsed.scheme == "https" else urllib3.HTTPConnectionPool
        tls = {"server_hostname": hostname, "assert_hostname": hostname, "cert_reqs": "CERT_REQUIRED"} if parsed.scheme == "https" else {}
        # Connect to the validated IP; retain the original TLS identity and Host.
        # Resolving the hostname again here would permit DNS rebinding.
        with pool_class(address, port, timeout=urllib3.Timeout(total=remaining), retries=False, **tls) as pool:
            path = parsed.path or "/"
            if parsed.query:
                path += "?" + parsed.query
            response = pool.urlopen("GET", path, headers={**headers, "Host": host_header, "Accept-Encoding": "identity"}, redirect=False, preload_content=False)
            try:
                if response.status in {301, 302, 303, 307, 308}:
                    location = response.headers.get("Location")
                    if not location:
                        raise ValueError("Redirect without Location")
                    url = urljoin(url, location)
                    continue
                if response.status >= 400:
                    raise ValueError(f"HTTP status {response.status}")
                content_type = response.headers.get("Content-Type", "").lower()
                if content_type and "html" not in content_type and "xml" not in content_type:
                    raise ValueError("Not HTML")
                if int(response.headers.get("Content-Length", "0")) > max_bytes:
                    raise ValueError("HTML exceeds size limit")
                body = bytearray()
                for chunk in response.stream(amt=65536, decode_content=True):
                    if len(body) + len(chunk) > max_bytes:
                        raise ValueError("HTML exceeds size limit")
                    if time.monotonic() > deadline:
                        raise TimeoutError("Download deadline exceeded")
                    body.extend(chunk)
                return bytes(body)
            finally:
                response.close()
    raise ValueError("Too many redirects")

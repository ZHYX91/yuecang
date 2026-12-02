"""Validation shared by provider settings and the HTTP transport."""
from urllib.parse import urlsplit


LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def provider_endpoint(value):
    if not isinstance(value, str) or not value or len(value) > 4096 or any(
        c.isspace() or ord(c) < 32 or c == "\\" for c in value
    ):
        raise ValueError("invalid endpoint")
    endpoint = urlsplit(value)
    if (not endpoint.hostname or endpoint.port == 0 or endpoint.username is not None
            or endpoint.password is not None or "#" in value
            or (endpoint.scheme != "https" and
                (endpoint.scheme != "http" or endpoint.hostname not in LOOPBACK_HOSTS))):
        raise ValueError("invalid endpoint")
    return endpoint

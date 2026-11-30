"""Accept client addresses only from explicitly configured reverse proxies."""
from __future__ import annotations

import ipaddress


def proxy_client(scope, trusted_ips):
    peer = scope.get("client")
    if not peer or not trusted_ips:
        return peer
    try:
        trusted = {ipaddress.ip_address(value.strip()) for value in trusted_ips.split(",") if value.strip()}
        address = ipaddress.ip_address(peer[0])
    except ValueError:
        return peer
    if address not in trusted:
        return peer
    values = [v for k, v in scope.get("headers", []) if k.lower() == b"x-forwarded-for"]
    if len(values) != 1 or len(values[0]) > 2048:
        return peer
    try:
        hops = [ipaddress.ip_address(value.strip()) for value in values[0].decode("ascii").split(",")]
    except (UnicodeError, ValueError):
        return peer
    # Walk from our trusted proxy toward the client; never trust an arbitrary
    # left-most address sent by a client through an untrusted upstream proxy.
    for hop in reversed(hops):
        address = hop
        if hop not in trusted:
            break
    return (str(address), 0) if hops else peer

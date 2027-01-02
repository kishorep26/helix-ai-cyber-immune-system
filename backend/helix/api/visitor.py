"""Who is asking: the one place that knows which header to believe."""

from __future__ import annotations

import ipaddress

from fastapi import Request

#: Vercel replaces this header with the address that connected to it, so a visitor cannot choose
#: it: https://vercel.com/docs/headers/request-headers
PLATFORM_HEADER = "x-forwarded-for"


def visitor_network(request: Request, production: bool) -> str | None:
    """The network a visitor is counted by, or None when it is not known.

    Of an IPv6 address only the first 48 bits count. One home or office gets up to that many
    networks, and a free tunnel does too, so anything narrower would give one person the checks of
    65,536 visitors. Some phone networks are counted together this way, as they are over IPv4.
    """
    if production:
        # More than one value means that the platform does not do what its documentation says.
        # Then nobody knows which one to believe, and the caller refuses.
        values = request.headers.getlist(PLATFORM_HEADER)
        text = values[0].strip() if len(values) == 1 else ""
    else:
        text = request.client.host if request.client else ""
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is None:
            return str(ipaddress.ip_network((int(ip), 48), strict=False))
        ip = ip.ipv4_mapped
    return str(ip)

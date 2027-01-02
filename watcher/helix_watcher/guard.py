"""Decide which addresses Helix may open.

Helix fetches whatever a settings file, a stranger or a redirect names. Without this, any of them
could make it read from the network it runs in: a router, a database, or the address where cloud
machines hand out their own credentials.
"""

from __future__ import annotations

import ipaddress
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from urllib.parse import urlsplit

from helix_watcher.config import Host, guess_host, valid_hostname

#: Written out instead of trusting `is_global` alone, which changes between Python versions and
#: accepts multicast, IPv4 addresses inside IPv6 ones, and Azure's internal service address.
#: https://www.iana.org/assignments/iana-ipv4-special-registry
_NOT_PUBLIC = tuple(
    ipaddress.ip_network(network)
    for network in (
        "0.0.0.0/8",  # "this machine"
        "10.0.0.0/8",  # private
        "100.64.0.0/10",  # shared by providers; Alibaba's machine credentials
        "127.0.0.0/8",  # this machine
        "168.63.129.16/32",  # Azure's internal services
        "169.254.0.0/16",  # link-local; machine credentials on most clouds
        "172.16.0.0/12",  # private
        "192.0.0.0/24",  # protocol use; Oracle's machine credentials
        "192.0.2.0/24",  # documentation
        "192.88.99.0/24",  # retired IPv6 relays
        "192.168.0.0/16",  # private
        "198.18.0.0/15",  # test networks
        "198.51.100.0/24",  # documentation
        "203.0.113.0/24",  # documentation
        "224.0.0.0/4",  # multicast
        "240.0.0.0/4",  # reserved, and broadcast
        "2001::/23",  # protocol use, among them Teredo, which carries an IPv4 address
        "2001:db8::/32",  # documentation
        "2002::/16",  # 6to4, which carries an IPv4 address
        "3fff::/20",  # documentation
    )
)
#: The only part of IPv6 from which public addresses are given out.
_PUBLIC_IPV6 = ipaddress.IPv6Network("2000::/3")
#: How a network with only IPv6 shows an IPv4 address: in the last 32 bits.
_NAT64 = ipaddress.IPv6Network("64:ff9b::/96")


def is_public(address: str) -> bool:
    """Whether a numeric address belongs to a public server."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if ip in _NAT64:
        ip = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    if isinstance(ip, ipaddress.IPv6Address) and ip not in _PUBLIC_IPV6:
        return False
    return ip.is_global and not any(ip in network for network in _NOT_PUBLIC)


#: Names that only mean something inside one network. The first group is reserved or blocked on
#: the public internet; none of them can be a public site.
_INSIDE_NAMES = (
    "localhost", "local", "internal", "invalid", "test", "onion", "home.arpa",
    "localdomain", "lan", "home", "corp", "intranet", "private",
)  # fmt: skip
MAX_URL_CHARS = 4096
#: A name whose last part is a number is read as an IPv4 address: 127.1, 2130706433, 0x7f.1.
_NUMERIC_END = re.compile(r"(?:[0-9]+|0x[0-9a-f]*)", re.I)

NOT_AN_ADDRESS = "this is not a complete web address, such as https://example.com"
TOO_LONG = "the address is too long"
OTHER_SCHEME = "Helix only opens addresses that start with https:// or http://"
HAS_LOGIN = "the address contains a user name or password. Remove it and try again"
IP_ADDRESS = "Helix finds sites by name, not by IP address. Use the site's domain name"
OTHER_PORT = "Helix only uses the standard ports, 443 for https and 80 for http"
INSIDE_NAME = "this name only works inside a private network. Helix checks public sites"
OWN_HOST = "Helix does not check itself"
NOT_PUBLIC = "this name does not lead to a public server, so Helix did not connect to it"


class NotAllowed(Exception):
    """Helix will not open an address. The message is fixed text that never quotes the address."""


@dataclass(frozen=True)
class Hosted:
    """Settings for a public website, where strangers say what to fetch.

    What cannot be changed here is part of the mode: GET only, the standard ports, names instead
    of IP addresses, connections over IPv4, and no way to permit a private address.
    """

    #: The page that explains the checks. Every checked site sees it in the User-Agent.
    contact: str
    #: Hosts that lead to Helix itself. They and everything below them are refused, like the host
    #: of `contact`. A `*` stands for any part of a label.
    own_hosts: tuple[str, ...] = ()
    max_redirects: int = 5
    seconds_per_try: float = 10
    seconds_in_total: float = 25
    #: Between two tries. Nothing is called broken after one.
    retry_pause: float = 3
    #: For each address that shows whether Helix's own network works.
    seconds_per_control: float = 1.5
    #: A free Render service that is asleep takes about a minute to answer (63 s observed).
    wake_seconds_per_try: float = 90
    wake_seconds_in_total: float = 120
    #: How much of a page is read at most. It can only lower the limit that `probe` has of its own.
    max_body_bytes: int = 256 * 1024

    def __post_init__(self) -> None:
        if not re.fullmatch(r"https?://[A-Za-z0-9][!-'*-~]*", self.contact):
            raise ValueError("contact must be the full address of the page about the checks")
        if isinstance(self.own_hosts, str):
            raise ValueError("own_hosts must be a tuple of host names")

    def try_seconds(self, url: str) -> float:
        asleep = guess_host(url) is Host.RENDER
        return self.wake_seconds_per_try if asleep else self.seconds_per_try

    def total_seconds(self, url: str) -> float:
        asleep = guess_host(url) is Host.RENDER
        return self.wake_seconds_in_total if asleep else self.seconds_in_total

    def vet_url(self, url: str) -> None:
        """Raise NotAllowed unless a stranger may have this address opened.

        Where its name leads is checked later, by `is_public` and `vet_addresses`.
        """
        if len(url) > MAX_URL_CHARS:
            raise NotAllowed(TOO_LONG)
        try:
            parts = urlsplit(url)
            host, port = (parts.hostname or "").removesuffix("."), parts.port
        except ValueError:
            raise NotAllowed(NOT_AN_ADDRESS) from None
        if parts.scheme not in ("http", "https"):
            raise NotAllowed(OTHER_SCHEME)
        if "@" in parts.netloc:
            raise NotAllowed(HAS_LOGIN)
        if ":" in host or _NUMERIC_END.fullmatch(host.rpartition(".")[2]):
            raise NotAllowed(IP_ADDRESS)
        if not valid_hostname(host):
            raise NotAllowed(NOT_AN_ADDRESS)
        if "." not in host or _is_below(host, _INSIDE_NAMES):
            raise NotAllowed(INSIDE_NAME)
        if port not in (None, 443 if parts.scheme == "https" else 80):
            raise NotAllowed(OTHER_PORT)
        if _is_below(host, (urlsplit(self.contact).hostname or "", *self.own_hosts)):
            raise NotAllowed(OWN_HOST)

    def vet_addresses(self, url: str, addresses: tuple[str, ...]) -> None:
        """Called before each connection, with the only addresses it may go to. All are public.

        For a caller that limits how often one server is asked. It may raise anything to stop the
        check. A second lookup of its own could be answered differently.
        """


#: Dots that browsers accept in a name.
_DOTS = re.compile("[.\u3002\uff0e\uff61]")


def ascii_name(name: str) -> str:
    """A name, perhaps with a port, as browsers write it in plain ASCII, or ValueError.

    Also turns look-alikes of digits and dots into plain ones, before they are vetted.
    """
    if name.isascii():
        return name
    start, colon, port = name.rpartition(":")
    if colon and port.isdecimal():
        return f"{ascii_name(start)}:{port}"
    return ".".join(_ascii_label(label) for label in _DOTS.split(name))


def _ascii_label(label: str) -> str:
    # The work grows with the square of the length, and a longer one is never valid.
    if len(label) > 63:
        raise ValueError("label too long")
    if not any(letter in label for letter in "\u00df\u1e9e\u03c2"):
        return label.encode("idna").decode("ascii")
    # The library follows the rules of 2003, which turn these letters into "ss" and another sigma.
    # Browsers follow those of 2008. There the name belongs to somebody else.
    for letter in label:
        letter.encode("idna")  # refuses what no name may contain
    plain = unicodedata.normalize("NFKC", "".join(letter.lower() for letter in label))
    if "." in plain:
        raise ValueError("a dot in disguise")
    return "xn--" + plain.encode("punycode").decode("ascii")


def _is_below(host: str, names: tuple[str, ...]) -> bool:
    return any(_pattern(name).fullmatch(host.lower()) for name in names if name)


@lru_cache(maxsize=256)
def _pattern(name: str) -> re.Pattern[str]:
    return re.compile(r"(?:.*\.)?" + re.escape(name.lower().strip(".")).replace(r"\*", "[^.]*"))

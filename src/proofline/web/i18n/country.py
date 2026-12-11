"""Which country an internet address is registered in, without asking anyone.

``countries.csv.gz`` is made by ``scripts/build_country_table.py`` from the public
statistics of the five regional internet registries. It holds only the countries
whose visitors see another language than English; any other address gives None.
"""

from __future__ import annotations

import gzip
from bisect import bisect_right
from functools import cache
from ipaddress import IPv6Address, ip_address
from pathlib import Path

TABLE = Path(__file__).parent / "countries.csv.gz"
Ranges = tuple[list[int], list[int], list[str]]


@cache
def _table() -> dict[int, Ranges]:
    """First and last address and country of each range, sorted, per IP version."""
    found: dict[int, Ranges] = {4: ([], [], []), 6: ([], [], [])}
    for line in gzip.decompress(TABLE.read_bytes()).decode("ascii").splitlines():
        version, first, size, country = line.split(",")
        starts, ends, countries = found[int(version)]
        starts.append(int(first, 16))
        ends.append(int(first, 16) + int(size, 16) - 1)
        countries.append(country)
    return found


def country_of(address: str) -> str | None:
    address = address.strip()
    if address.count(":") == 1:  # IPv4 with a port, as some proxies write it
        address = address.partition(":")[0]
    try:
        ip = ip_address(address.strip("[]"))
    except ValueError:
        return None
    if isinstance(ip, IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if not ip.is_global:
        return None
    value = int(ip) >> 64 if ip.version == 6 else int(ip)  # an IPv6 network is 64 bits
    starts, ends, countries = _table()[ip.version]
    at = bisect_right(starts, value) - 1
    return countries[at] if at >= 0 and value <= ends[at] else None

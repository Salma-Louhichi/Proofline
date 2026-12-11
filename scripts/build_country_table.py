"""Rebuild src/proofline/web/i18n/countries.csv.gz from the registries' statistics.

    curl https://ftp.ripe.net/pub/stats/ripencc/nro-stats/latest/nro-delegated-stats \\
      | python scripts/build_country_table.py

Each line of the table: IP version, first address, number of addresses (hex; for
IPv6, of /64 networks), country. Neighbouring ranges of one country are joined.
"""

from __future__ import annotations

import gzip
import sys
from ipaddress import ip_address
from typing import TYPE_CHECKING

from proofline.web.i18n import COUNTRY_LANGUAGE
from proofline.web.i18n.country import TABLE

if TYPE_CHECKING:
    from collections.abc import Iterable

Range = tuple[int, int, str]  # first address, how many, country


def read(line: str) -> tuple[int, Range] | None:
    """The IP version and the range of one line, if Proofline needs its country."""
    fields = line.strip().split("|")
    if len(fields) < 7 or fields[6] not in ("allocated", "assigned"):
        return None
    _, country, kind, first, size = fields[:5]
    if country not in COUNTRY_LANGUAGE or kind not in ("ipv4", "ipv6"):
        return None
    if kind == "ipv4":
        return 4, (int(ip_address(first)), int(size), country)
    return 6, (int(ip_address(first)) >> 64, 1 << max(0, 64 - int(size)), country)


def join(ranges: list[Range]) -> list[Range]:
    joined: list[Range] = []
    for first, size, country in sorted(ranges):
        if joined and joined[-1][2] == country and sum(joined[-1][:2]) == first:
            joined[-1] = (joined[-1][0], joined[-1][1] + size, country)
        else:
            joined.append((first, size, country))
    return joined


def build(lines: Iterable[str]) -> str:
    ranges: dict[int, list[Range]] = {4: [], 6: []}
    for found in filter(None, map(read, lines)):
        ranges[found[0]].append(found[1])
    return "".join(
        f"{version},{first:x},{size:x},{country}\n"
        for version, some in ranges.items()
        for first, size, country in join(some)
    )


if __name__ == "__main__":
    table = build(sys.stdin)
    TABLE.write_bytes(gzip.compress(table.encode("ascii"), 9, mtime=0))
    print(f"{table.count(chr(10))} ranges, {TABLE.stat().st_size // 1024} KB")

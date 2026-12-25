"""What a package's declared licence asks of someone who hands the package on."""

import re
from collections.abc import Iterable
from enum import IntEnum
from typing import ClassVar, Self

from pydantic import BaseModel, ConfigDict


class Asks(IntEnum):
    """From the least asked to the most; `UNKNOWN` is a name nobody judged yet."""

    NOTICE = 0
    #: Weak copyleft: the package's own source (at this version) stays available, unmodified or with its changes.
    SOURCE = 1
    #: Strong copyleft: the source of the whole program. Never handed out.
    WHOLE = 2
    UNKNOWN = 3


class Terms(BaseModel):
    """One licence expression (SPDX, or the older names packages still write) and what it asks."""

    model_config = ConfigDict(frozen=True)
    expression: str
    asks: Asks

    known: ClassVar[dict[Asks, frozenset[str]]] = {
        Asks.NOTICE: frozenset({"0BSD", "Apache-2.0", "Bitstream-Vera", "BSD", "BSD-2-Clause", "BSD-3-Clause", "BSL-1.0", "bzip2-1.0.6", "CC0-1.0", "CDLA-Permissive-2.0",
                                "CNRI-Python", "ISC", "MIT", "MIT-0", "MIT-CMU", "NCSA", "OFL-1.1", "PSF-2.0", "Python-2.0", "Unicode-3.0", "Unlicense", "Zlib"}),
        Asks.SOURCE: frozenset({"CDDL-1.0", "CDDL-1.1", "EPL-1.0", "EPL-2.0", "LGPL-2.0", "LGPL-2.1", "LGPL-3.0", "MPL-1.1", "MPL-2.0"}),
        Asks.WHOLE: frozenset({"AGPL-3.0", "EUPL-1.2", "GPL-1.0", "GPL-2.0", "GPL-3.0", "OSL-3.0", "Sleepycat", "SSPL-1.0"}),
    }
    #: Names from before SPDX, as packages of our lock files write them (a Python classifier's last part included).
    older: ClassVar[dict[str, str]] = {
        "apache 2.0": "Apache-2.0", "apache license 2.0": "Apache-2.0", "apache license, version 2.0": "Apache-2.0", "apache software license": "Apache-2.0",
        "bsd license": "BSD", "mit license": "MIT", "isc license": "ISC", "isc license (iscl)": "ISC", "psf": "PSF-2.0",
        "python software foundation license": "PSF-2.0", "mozilla public license 2.0 (mpl 2.0)": "MPL-2.0", "lgplv2+": "LGPL-2.0-or-later", "lgplv3": "LGPL-3.0",
        "gnu lesser general public license v2 or later (lgplv2+)": "LGPL-2.0-or-later", "gnu lesser general public license v3 (lgplv3)": "LGPL-3.0",
    }

    @classmethod
    def one(cls, name: str) -> Asks:
        plain = re.sub(r"(-only|-or-later|\+)$", "", name.split(" WITH ")[0].strip())
        return next((asks for asks, names in cls.known.items() if plain in names), Asks.UNKNOWN)

    @classmethod
    def read(cls, declared: str) -> Self:
        """The terms used: of « A OR B » the one that asks least, of « A AND B » the one that asks most. AND binds tighter."""
        expression = " ".join(declared.split())
        expression = cls.older.get(expression.lower(), expression)
        parts = re.findall(r"\(|\)|[^()\s]+", re.sub(r"\s*/\s*", " OR ", expression))

        def either(at: int) -> tuple[Asks, int]:
            asks, at = both(at)
            while at < len(parts) and parts[at] == "OR":
                other, at = both(at + 1)
                asks = min(asks, other)
            return asks, at

        def both(at: int) -> tuple[Asks, int]:
            asks, at = single(at)
            while at < len(parts) and parts[at] == "AND":
                other, at = single(at + 1)
                asks = max(asks, other)
            return asks, at

        def single(at: int) -> tuple[Asks, int]:
            if at < len(parts) and parts[at] == "(":
                asks, at = either(at + 1)
                return asks, at + 1
            name = parts[at] if at < len(parts) else ""
            return cls.one(name), at + (3 if parts[at + 1 : at + 2] == ["WITH"] else 1)

        asks, end = either(0)
        return cls(expression=expression, asks=asks if end == len(parts) else Asks.UNKNOWN)

    @classmethod
    def first(cls, declared: Iterable[str]) -> Self:
        """The first of what a package declares that is a licence we know; else the first said at all, unknown."""
        said = [cls.read(name) for name in declared if name and name.strip()]
        return next((terms for terms in said if terms.asks is not Asks.UNKNOWN), said[0] if said else cls(expression="none declared", asks=Asks.UNKNOWN))

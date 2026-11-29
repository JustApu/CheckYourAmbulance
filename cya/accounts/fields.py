"""Contract UUID representation shared by identity and future evidence rows.

Same representation as the identity anchors drafted for issue 22 (https://github.com/JustApu/CheckYourAmbulance-archive/issues/22) (PR 42 (https://github.com/JustApu/CheckYourAmbulance-archive/pull/42)),
so both issues share one schema: MariaDB CHAR(36) in the ASCII character set
with binary collation, holding a canonical lowercase UUID string
(docs/data-model-contracts.md section 1).
"""

import os
import time
from uuid import UUID, uuid4

from django.core.validators import RegexValidator
from django.db import models

UUID_PATTERN = "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"


def new_id():
    return str(uuid4())


def new_ordered_id():
    """A time-ordered UUID, version 7 (RFC 9562 section 5.7), for rows written on the save path.

    Issue #278 option C. The first 48 bits are Unix time in milliseconds, so ids created close
    together sort next to each other: consecutive new rows go to the same few recently used pages
    of each index that holds the id, instead of each to a random page that must first be read from
    disk. Where every id in the index is time-ordered, that is the end of the index; where older
    rows keep random version 4 ids, it is the narrow range the recent ids occupy, which is not
    necessarily the end. The other 74 bits (12 rand_a, 62 rand_b) are
    random, so ids stay unguessable; the id reveals its creation time, which every row using it
    already records (recorded_at). Python 3.14 has uuid.uuid7(), but the project supports 3.12.
    """
    millis = time.time_ns() // 1_000_000
    rand = int.from_bytes(os.urandom(10), "big")  # 80 bits; 74 are used
    value = (
        (millis & 0xFFFF_FFFF_FFFF) << 80  # unix_ts_ms
        | 0x7 << 76  # version 7
        | ((rand >> 62) & 0xFFF) << 64  # rand_a
        | 0b10 << 62  # RFC 9562 variant
        | rand & 0x3FFF_FFFF_FFFF_FFFF  # rand_b
    )
    return str(UUID(int=value))


class IdentityIDField(models.CharField):
    """MariaDB CHAR(36), ASCII binary, canonical lowercase UUID on the wire."""

    def __init__(self, *args, **kwargs):
        kwargs["max_length"] = 36
        kwargs["db_collation"] = "ascii_bin"
        super().__init__(*args, **kwargs)
        self.validators.append(
            RegexValidator(
                r"\A[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z",
                "A canonical lowercase UUID is required.",
            )
        )

    def db_type(self, connection):
        if connection.vendor != "mysql":
            raise NotImplementedError("Identity schema requires MariaDB (10.11 or 11.8).")
        return "char(36) CHARACTER SET ascii"

"""Page text for absence checks (issue #681).

A page shows timestamps with microseconds and UUIDs whose digits can contain a short number by
chance, such as a cost of 7.25 inside 20:23:57.252407. ``page_text`` returns the decoded page with
those replaced, so an assertion that a value is absent cannot match them.
"""

import re

_TIMESTAMP = re.compile(
    r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?"
)
_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def page_text(response):
    """The response body (or any text, such as a snapshot) with every UUID and ISO date or timestamp replaced by a placeholder."""
    body = response.content.decode() if hasattr(response, "content") else str(response)
    return _TIMESTAMP.sub("<timestamp>", _UUID.sub("<uuid>", body))

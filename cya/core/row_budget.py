"""How many stored rows the reads of one answer may take together (issue #844)."""


class TooManyRows(Exception):
    """More would have to be read than one answer may take; without some of it, it could be wrong."""


class RowBudget:
    """Every read of one answer takes its rows from here, so that they share one limit.

    A read takes at most one row more than what is left, and then ``TooManyRows`` ends it. Without
    a limit everything is read.
    """

    def __init__(self, limit=None):
        self.left = limit

    def take(self, rows):
        """The rows of this queryset, as a list."""
        if self.left is None:
            return list(rows)
        found = list(rows[: self.left + 1])
        if len(found) > self.left:
            raise TooManyRows
        self.left -= len(found)
        return found

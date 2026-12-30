"""How pages say what a checklist item expects (SPEC §11.12 EQC-3)."""

from decimal import Decimal


def limit_words(low, high):
    """``at least 20 and at most 100``; empty where the item has no limit."""
    limits = (("at least", low), ("at most", high))
    return " and ".join(
        f"{words} {format(Decimal(value).normalize(), 'f')}"
        for words, value in limits
        if value is not None
    )

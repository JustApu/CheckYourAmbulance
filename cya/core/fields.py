"""Model-field helpers shared by every module's models.

cya.checklists.models re-exports both names permanently: historical migrations import them
from there.
"""

from django.db import models


def organization_fk():
    return models.ForeignKey(
        "cya_accounts.Organization", on_delete=models.PROTECT, related_name="+"
    )


def non_blank(column):
    return models.Q(**{f"{column}__regex": r"\S"})

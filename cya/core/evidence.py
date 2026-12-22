"""The abstract evidence base and the text limit every module's historical rows share.

cya.operations.models re-exports both names permanently: other modules import them from there.
"""

from django.db import models

MAX_TEXT = 4000


class Evidence(models.Model):
    """Receipt, recorded time and actor shared by every historical row (contracts section 2)."""

    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    recorded_at = models.DateTimeField()
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)

    class Meta:
        abstract = True

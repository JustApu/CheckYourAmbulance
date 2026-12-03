"""Routing database models (SPEC 9.0.0 TEN-2). They live only in the routing database.

An agency's id equals the id of the one organization row in its own database (TEN-3).
Domains, the identity-provider configuration, modules and system administrators are added by
later issues (#365, #366, #367).
"""

from django.db import models

from cya.accounts.fields import IdentityIDField, new_id

# A synthetic agency holds only synthetic data and test accounts (SPEC 10.0.0 TEN-12), and its
# name says so. It does not count as a production agency for the launch gate (#372).
SYNTHETIC_NAME_PREFIX = "Synthetic test agency"


class Agency(models.Model):
    ACTIVE, SUSPENDED, CLOSED = "ACTIVE", "SUSPENDED", "CLOSED"
    STATES = [(ACTIVE, "Active"), (SUSPENDED, "Suspended"), (CLOSED, "Closed")]

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    name = models.CharField(max_length=200)
    state = models.CharField(max_length=10, choices=STATES, default=ACTIVE)
    database_name = models.CharField(max_length=64, unique=True, db_collation="ascii_bin")
    # TEN-11 fence, seen by every worker: while on, the agency is refused (migration or restore in
    # progress). Every change bumps schema_generation, which keys the per-process "schema current"
    # cache, so no worker keeps serving from a check made before the change.
    maintenance = models.BooleanField(default=False)
    # Who holds the raised fence (cya.routing.schema): MIGRATE (a migration, lowered when it
    # succeeds), MANUAL (an operator; lowered only by agency_maintenance --off) or RESTORE (a restore
    # is writing the database; no migration runs). Empty while the fence is down (issue #392).
    maintenance_reason = models.CharField(max_length=8, blank=True, default="", editable=False)
    schema_generation = models.PositiveIntegerField(default=0)
    # The migrations applied in the agency's database, [[app_label, name], ...], read there by the
    # schema owner and written when the fence is lowered or the agency is provisioned. The TEN-11
    # check compares the code's migrations with it, so the runtime never reads django_migrations
    # (issue #392). Null (no record yet) counts as behind.
    applied_migrations = models.JSONField(null=True, default=None, editable=False)
    synthetic = models.BooleanField(default=False)

    class Meta:
        db_table = "routing_agency"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(state__in=["ACTIVE", "SUSPENDED", "CLOSED"]),
                name="routing_agency_state",
            ),
            models.CheckConstraint(
                condition=models.Q(database_name__regex=r"^cyaa[0-9a-f]{32}$"),
                name="routing_agency_database_name",
            ),
            models.CheckConstraint(
                condition=models.Q(maintenance_reason__in=["", "MIGRATE", "MANUAL", "RESTORE"]),
                name="routing_agency_maintenance_reason",
            ),
            # The name marks a synthetic agency, and only a synthetic one.
            models.CheckConstraint(
                condition=(
                    models.Q(synthetic=True, name__startswith=SYNTHETIC_NAME_PREFIX)
                    | (
                        models.Q(synthetic=False)
                        & ~models.Q(name__startswith=SYNTHETIC_NAME_PREFIX)
                    )
                ),
                name="routing_agency_synthetic_name",
            ),
        ]

    def __str__(self):
        return self.name

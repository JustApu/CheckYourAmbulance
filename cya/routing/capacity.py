"""The supported capacity of one database host (issue #370; SPEC 11.0.0 DEP-8, TEN-14).

Binary logs are pruned by an hourly job whose run time is sized for at most these limits (the
prune rehearsal in #370). Past them, the 30-day deletion bound for binary logs (TEN-14) is no
longer shown to hold, so:

- provisioning refuses a new agency once MAX_SUPPORTED_AGENCIES agencies that are not CLOSED
  exist, synthetic ones included (cya.routing.provisioning);
- the hourly retention check (deploy/backup/cya-backup-retention-check) fails when either limit
  is passed. It carries the same two numbers, and cya.tests.test_backup_retention fails if they
  differ from these.

Raising either limit is a reviewed change to this module, made only after a new prune rehearsal
at the new ceiling (owner decision 2026-12-03, issue #370).
"""

from cya.routing.models import Agency

MAX_SUPPORTED_AGENCIES = 50
# Binary-log volume written per day, in GiB. Each GiB is one size-triggered rotation
# (max_binlog_size = 1 GiB in deploy/rocky9/mariadb-cya.cnf).
MAX_BINLOG_GIB_PER_DAY = 50


class CapacityReached(RuntimeError):
    """A new agency would take the host past MAX_SUPPORTED_AGENCIES."""


def counted_agencies():
    """Agencies that count toward the cap: every one that is not CLOSED, synthetic included."""
    return Agency.objects.exclude(state=Agency.CLOSED).count()


def check_new_agency():
    """Raise CapacityReached if one more agency would pass the supported maximum."""
    if counted_agencies() >= MAX_SUPPORTED_AGENCIES:
        raise CapacityReached(
            f"this database host already holds {MAX_SUPPORTED_AGENCIES} agencies that are not "
            "closed, the supported maximum; raising it needs a new prune rehearsal (issue #370)"
        )

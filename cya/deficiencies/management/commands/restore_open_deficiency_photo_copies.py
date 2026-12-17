"""Restore archived server copies for active deficiencies (SPEC FS-4, issue #343), then run
every registered restore job, such as property incident files' (FS-8, issue #617)."""

from uuid import UUID

from django.core.management.base import BaseCommand, CommandError

from cya.deficiencies.photo_lifecycle import restore_open_server_copies
from cya.deficiencies.stored_file_owners import registered_restore_jobs
from cya.routing.context import use_agency
from cya.routing.names import database_name


class Command(BaseCommand):
    help = (
        "Restore archived deficiency photos, and other registered owners' files such as "
        "property incident files, to the private server store."
    )

    def add_arguments(self, parser):
        parser.add_argument("--organization-id", required=True)
        parser.add_argument("--limit", type=int, default=100)

    def handle(self, *args, **options):
        organization_id = options["organization_id"]
        try:
            if str(UUID(organization_id)) != organization_id:
                raise ValueError
        except (ValueError, TypeError, AttributeError) as exc:
            raise CommandError("--organization-id must be a canonical UUID") from exc
        try:
            with use_agency(organization_id, database_name(organization_id)):
                report = restore_open_server_copies(
                    organization_id,
                    limit=options["limit"],
                )
                for job in registered_restore_jobs():
                    more = job(organization_id, limit=options["limit"])
                    report.restored += more.restored
                    report.already += more.already
                    report.skipped += more.skipped
                    report.errors += more.errors
        except (RuntimeError, ValueError) as exc:
            raise CommandError("photo restore job could not select the agency") from exc
        self.stdout.write(
            f"{organization_id}: restored={report.restored} already={report.already} "
            f"skipped={report.skipped} errors={report.errors}"
        )
        if report.errors:
            raise CommandError("one or more server photo copies could not be restored safely")

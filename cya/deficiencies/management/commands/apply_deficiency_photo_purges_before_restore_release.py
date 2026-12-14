"""Apply routing-exported photo purges while the agency remains under its restore fence."""

from uuid import UUID

from django.core.management.base import BaseCommand, CommandError

from cya.deficiencies.photo_purge import apply_photo_purges_before_restore_release
from cya.routing.context import use_agency
from cya.routing.names import database_name


class Command(BaseCommand):
    help = "Apply all exported routing photo purges to one fenced agency database."

    def add_arguments(self, parser):
        parser.add_argument("--organization-id", required=True)
        parser.add_argument("--limit", type=int, default=10000)

    def handle(self, *args, **options):
        organization_id = options["organization_id"]
        try:
            if str(UUID(organization_id)) != organization_id:
                raise ValueError
            with use_agency(organization_id, database_name(organization_id)):
                applied = apply_photo_purges_before_restore_release(
                    organization_id, limit=options["limit"]
                )
        except (OSError, RuntimeError, ValueError) as exc:
            raise CommandError("restore photo purge replay failed; keep the agency fenced") from exc
        self.stdout.write(f"agency={organization_id} purges_applied={applied}")

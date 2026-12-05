"""Write the host copy of the outgoing-mail relay for the host alerts (SPEC DEP-13, issue #8).

Run as root by cya-mail-relay-export.timer (at least hourly) and after each change. The file is
written mode 0600 through a temporary file in the same directory and an atomic rename, so the host
alerts always read either the previous good copy or the new one, never a partial file. On any
failure the previous copy is left in place and the command exits nonzero, which the timer's
failure hook alerts on.

The agency designated for host alerts supplies the relay. The command prints only the revision
written, never the settings.
"""

import os
import tempfile

from django.core.management.base import BaseCommand, CommandError

from cya.notifications.models import MailRelay
from cya.notifications.relay import SendFailure, host_copy
from cya.routing.context import ROUTING_ALIAS, use_agency
from cya.routing.models import Agency, HostAlertRelayAgency
from cya.routing.schema import SchemaBehind, require_current_schema


class Command(BaseCommand):
    help = "Write the outgoing-mail relay host copy (root-owned, mode 0600) for host alerts."

    def add_arguments(self, parser):
        parser.add_argument(
            "--organization", help="Deprecated check against the routing selection."
        )
        parser.add_argument("--output", required=True)

    def handle(self, *args, output, organization=None, **options):
        selection = (
            HostAlertRelayAgency.objects.using(ROUTING_ALIAS)
            .select_related("agency")
            .filter(pk=1)
            .first()
        )
        if selection is None:
            raise CommandError("no host-alert relay organization is designated; nothing written")
        agency = selection.agency
        agency_id = str(agency.pk)
        if organization is not None and organization != agency_id:
            raise CommandError(
                "--organization does not match the routing selection; nothing written"
            )
        if agency.state != Agency.ACTIVE:
            raise CommandError("the designated organization is not active; nothing written")
        try:
            with use_agency(agency_id, agency.database_name):
                require_current_schema(agency_id, agency.maintenance, agency.schema_generation)
                relay = MailRelay.objects.filter(organization_id=agency_id).first()
                if relay is None:
                    raise CommandError(
                        "no relay is configured for the designated organization; nothing written"
                    )
                document = host_copy(relay, agency_id)
                revision = relay.revision
        except SchemaBehind:
            raise CommandError(
                "the designated organization is in maintenance or behind schema; "
                "the previous host copy is unchanged"
            ) from None
        except SendFailure:
            raise CommandError(
                "the relay password cannot be decrypted (CYA_MAIL_RELAY_KEY missing or wrong); "
                "the previous host copy is unchanged"
            ) from None
        directory = os.path.dirname(os.path.abspath(output))
        descriptor, temporary = tempfile.mkstemp(prefix=".mail-relay.", dir=directory)
        try:
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "w") as handle:
                handle.write(document + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, output)
        except BaseException:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass
            raise
        self.stdout.write(f"mail relay host copy written: revision {revision}")

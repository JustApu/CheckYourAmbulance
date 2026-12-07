"""Write the host copy of the server relay for the host alerts (SPEC 13.0.0 DEP-13; #8, #445).

Run as root by cya-mail-relay-export.timer (at least hourly) and after each change. It reads only
the routing database: the server relay and alert recipients that system administrators set in the
system-administration console (cya.routing.server_relay). No agency database is read, so
suspending, closing or moving an agency never changes the host copy.

The file is written mode 0600 through a temporary file in the same directory and an atomic rename,
so the host alerts always read either the previous good copy or the new one, never a partial file.
On any failure the previous copy is left in place and the command exits nonzero, which the
timer's failure hook alerts on. The command prints only the revision written, never the settings.
"""

import os
import tempfile

from django.core.management.base import BaseCommand, CommandError

from cya.notifications.relay import SendFailure, host_copy
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import ServerRelay


class Command(BaseCommand):
    help = "Write the server relay host copy (root-owned, mode 0600) for host alerts."

    def add_arguments(self, parser):
        parser.add_argument("--output", required=True)

    def handle(self, *args, output, **options):
        relay = ServerRelay.objects.using(ROUTING_ALIAS).filter(pk=1).first()
        if relay is None:
            raise CommandError(
                "no server relay is set in the system-administration console; nothing written"
            )
        try:
            document = host_copy(relay)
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
        self.stdout.write(f"mail relay host copy written: revision {relay.revision}")

"""Django's migrate, which first moves a database's record off the old chain (issue #501).

See cya.routing.migration_reset, which also moves or refuses a record for a later registered reset
(issue #720). With --plan or --check it only says that it would, and stops
there: Django would otherwise plan against the old record and list the reset migrations as work
(--check exits 1, since migrate has the record to move). With no agency selected on "default" it
does nothing, and the pre_migrate check then refuses the run.
"""

import sys

from django.core.management.commands.migrate import Command as DjangoMigrate
from django.db import DEFAULT_DB_ALIAS, connections

from cya.routing.context import selected
from cya.routing.migration_reset import switch_record


class Command(DjangoMigrate):
    def handle(self, *args, **options):
        database = options["database"]
        if database != DEFAULT_DB_ALIAS or selected() is not None:
            read_only = options["plan"] or options["check_unapplied"]
            done = switch_record(connections[database], dry_run=read_only)
            if done:
                self.stdout.write(done)
                if read_only:
                    if options["check_unapplied"]:
                        sys.exit(1)
                    return
        return super().handle(*args, **options)

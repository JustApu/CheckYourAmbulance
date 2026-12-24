"""The test agency (issue #363).

The test settings name the test agency's database as "default" (and a separate routing test
database as "routing"). The runner selects that agency for the whole run, in the main process and
in every parallel worker, so existing tests work unchanged. Tests of agency selection itself clear
it with cya.routing.context.no_agency or switch with use_agency.

Another agency's database in a test is named after the current "default" test database plus the
logical name, so it stays inside the test-database grant (for example test_cya_claude_%).
"""

from django.db import DEFAULT_DB_ALIAS, connections

from cya.routing import context, names

TEST_AGENCY_ID = "00000000-0000-4000-8000-000000000363"
TEST_SELECTION = context.Selection(TEST_AGENCY_ID, names.database_name(TEST_AGENCY_ID))


def _physical(name):
    base = connections.settings[DEFAULT_DB_ALIAS]["NAME"]
    if names.checked(name) == TEST_SELECTION.database_name:
        # The test agency's database is the "default" test database itself, so a new
        # connection to it (use_agency(..., read_only=True), issue #369) reaches the same data.
        return base
    return f"{base}_{names.checked(name)}"


def allow_routing_in_tests():
    """Let every database test read the routing database as well as the test agency's.

    Code that reads routing rows on its way to agency data (the TEN-11 fence in live-update
    callbacks, for example) then works in any test. A class that names its own databases keeps
    them.
    """
    from django.test import TestCase, TransactionTestCase

    for case in (TestCase, TransactionTestCase):
        if case.databases == {"default"}:
            case.databases = {"default", "routing"}


def install_test_selection():
    context._test_selection = TEST_SELECTION
    context._test_physical_name = _physical
    # Tests connect to every agency test database with the test settings' own account.
    context._test_shared_credentials = True
    # Imported here: the runner loads this module in a worker before the apps are ready.
    from cya.routing import modules
    from cya.testing.installed import test_modules_default

    modules._test_modules.set(test_modules_default())
    allow_routing_in_tests()

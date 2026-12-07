"""The test databases can be created for any run, whichever aliases it needs (#443)."""

from itertools import combinations

from django.conf import settings
from django.db import DEFAULT_DB_ALIAS
from django.test import SimpleTestCase
from django.test.utils import dependency_ordered


def _dependencies(aliases):
    # As django.test.utils.get_unique_databases_and_mirrors builds them: an alias other than
    # "default" depends on "default" unless its TEST["DEPENDENCIES"] says otherwise.
    return {
        alias: settings.DATABASES[alias].get("TEST", {}).get("DEPENDENCIES", [DEFAULT_DB_ALIAS])
        for alias in aliases
        if alias != DEFAULT_DB_ALIAS
    }


class TestDatabaseDependencyTests(SimpleTestCase):
    def test_every_run_can_order_its_test_databases(self):
        aliases = list(settings.DATABASES)
        for size in range(1, len(aliases) + 1):
            for needed in combinations(aliases, size):
                with self.subTest(aliases=needed):
                    # One test database per alias here; dependency_ordered raises
                    # ImproperlyConfigured ("Circular dependency") if it cannot order them.
                    test_databases = [((alias,), (alias, {alias})) for alias in needed]
                    ordered = dependency_ordered(test_databases, _dependencies(needed))
                    created = sorted(alias for _, (alias, _) in ordered)
                    self.assertEqual(created, sorted(needed))

    def test_the_routing_database_needs_no_other_database_first(self):
        self.assertEqual(settings.DATABASES["routing"]["TEST"]["DEPENDENCIES"], [])

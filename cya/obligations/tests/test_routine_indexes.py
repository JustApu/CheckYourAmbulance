"""The routine-scope indexes (issue #74) lead with the scope columns, in order."""

from django.db import connection
from django.test import TestCase

INDEXES = {
    "obligation": ("obligation_vehicle_routine", ["organization_id", "vehicle_id", "routine"]),
    "obligation_projection": (
        "projection_vehicle_routine",
        ["organization_id", "vehicle_id", "routine"],
    ),
}


def index_columns(table, name):
    with connection.cursor() as cursor:
        found = connection.introspection.get_constraints(cursor, table).get(name)
    return None if found is None else found["columns"]


class RoutineIndexTests(TestCase):
    def test_indexes_exist_with_the_scope_columns_in_order(self):
        for table, (name, columns) in INDEXES.items():
            with self.subTest(table=table):
                self.assertEqual(index_columns(table, name), columns)

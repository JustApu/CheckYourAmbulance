"""The route-mark rule of tools/check_vehicle_checks_equivalence.py (issue #805)."""

import unittest

from tools.check_vehicle_checks_equivalence import route_marks_kept

SHARED = {
    "vehicle-records": ["equipment_maintenance", "vehicle_checks", "vehicle_maintenance"],
    "supplier-directory": ["inventory", "vehicle_maintenance"],
}


class RouteMarksKeptTests(unittest.TestCase):
    def kept(self, before, after, shared=SHARED):
        return route_marks_kept({"route": before}, after, shared)

    def test_the_same_mark_and_an_added_route_are_no_difference(self):
        self.assertTrue(self.kept("inventory", {"route": "inventory", "new": "core"}))

    def test_a_shared_mark_with_the_former_module_is_no_difference(self):
        self.assertTrue(self.kept("vehicle_checks", {"route": "vehicle-records"}))
        self.assertTrue(self.kept("inventory", {"route": "supplier-directory"}))

    def test_a_mark_the_former_module_does_not_have_is_a_difference(self):
        self.assertFalse(self.kept("vehicle_checks", {"route": "supplier-directory"}))
        self.assertFalse(self.kept("core", {"route": "vehicle-records"}))
        self.assertFalse(self.kept("vehicle_checks", {"route": "inventory"}))
        self.assertFalse(self.kept("vehicle_checks", {"route": "core"}))
        self.assertFalse(self.kept("vehicle_checks", {"route": "unknown"}))

    def test_a_shared_mark_taken_back_to_one_module_is_a_difference(self):
        self.assertFalse(self.kept("vehicle-records", {"route": "vehicle_checks"}))

    def test_a_lost_route_is_a_difference(self):
        self.assertFalse(self.kept("vehicle_checks", {}))
        self.assertFalse(self.kept("vehicle_checks", {"route": "vehicle-records"}, {}))


if __name__ == "__main__":
    unittest.main()

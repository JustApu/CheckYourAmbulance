from django.test import SimpleTestCase
from django.urls import URLPattern, URLResolver

from cya.vehicle_checks import registry, urls


def _named_routes(patterns):
    names = set()
    for pattern in patterns:
        if isinstance(pattern, URLResolver):
            names.update(_named_routes(pattern.url_patterns))
        elif isinstance(pattern, URLPattern) and pattern.name:
            names.add(pattern.name)
    return names


class VehicleChecksRegistryTests(SimpleTestCase):
    def test_module_urlconf_matches_its_declared_http_names(self):
        self.assertEqual(_named_routes(urls.urlpatterns), set(registry.URL_NAMES))

    def test_view_as_marks_cover_only_module_routes_and_refuse_writes(self):
        routes = set(registry.ROUTES)
        readable = set(registry.VIEW_AS_READABLE)
        offboarding = set(registry.READABLE_WHILE_OFFBOARDING)

        self.assertTrue(readable <= routes)
        self.assertIn("vehicle-live-updates", readable)
        self.assertNotIn("vehicle-live-updates", registry.URL_NAMES)
        self.assertTrue(offboarding <= routes)
        self.assertTrue({"inspection-vehicle-print", "vehicle-crew"}.isdisjoint(readable))
        self.assertTrue(
            {"api-deficiency-photo-removals", "api-deficiency-photo-purges"}.isdisjoint(offboarding)
        )

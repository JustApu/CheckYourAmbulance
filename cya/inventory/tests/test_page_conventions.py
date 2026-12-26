"""Every Inventory page uses the app's own table and form styles (issue #797)."""

import re
from pathlib import Path

from django.test import SimpleTestCase

TEMPLATES = Path(__file__).parents[1] / "templates" / "inventory"
# The one Inventory page whose template belongs to authorization.
ACCESS = Path(__file__).parents[2] / "authorization/templates/authorization/inventory_access.html"
# These forms have a layout of their own.
OWN_LAYOUT = {"stock-filters", "import-filters"}


class PageConventionTests(SimpleTestCase):
    def sources(self):
        found = {
            path.name: path.read_text(encoding="utf-8")
            for path in [*TEMPLATES.glob("*.html"), ACCESS]
        }
        self.assertTrue(found)
        return found

    def test_every_table_scrolls_in_a_named_region(self):
        opening = re.compile(
            r'<div class="table-scroll"(?=[^>]* role="region")(?=[^>]* tabindex="0")'
            r"(?=[^>]* aria-label(?:ledby)?=).*?>\s*$",
        )
        for name, source in self.sources().items():
            for table in re.finditer(r"<table", source):
                before = source[: table.start()].rstrip().rsplit("\n", 1)[-1]
                with self.subTest(template=name, at=source.count("\n", 0, table.start()) + 1):
                    self.assertRegex(before, opening)

    def test_every_button_has_the_button_style(self):
        for name, source in self.sources().items():
            for button in re.finditer(r"<button([^>]*)>", source):
                with self.subTest(template=name, button=button[1].strip()):
                    self.assertRegex(button[1], r'class="[^"]*\bbutton\b')

    def test_every_form_with_fields_uses_the_form_style(self):
        fields = re.compile(r'<select|<textarea|<input (?![^>]*type="hidden")')
        for name, source in self.sources().items():
            for form in re.finditer(r"<form([^>]*)>(.*?)</form>", source, re.DOTALL):
                if name == "dashboard.html" or not fields.search(form[2]):
                    continue
                classes = re.search(r'class="([^"]*)"', form[1])
                with self.subTest(template=name, form=form[1].strip()):
                    self.assertTrue(
                        ({"inventory-form"} | OWN_LAYOUT)
                        & set(classes[1].split() if classes else ())
                    )

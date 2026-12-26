from types import SimpleNamespace

from django.test import SimpleTestCase

from cya.inventory.item_labels import (
    ItemChoice,
    choice_options,
    item_label,
    preserve_ambiguous_draft_choices,
    safe_choice_options,
)


def item(name="Exam glove", *, category="", unit="pair", alternate_names=None, description=""):
    return SimpleNamespace(
        name=name,
        category=category,
        base_unit=unit,
        alternate_names=alternate_names or [],
        description=description,
    )


def variant(parent, **attributes):
    return SimpleNamespace(item=parent, attributes=attributes)


class ItemLabelTests(SimpleTestCase):
    def test_variant_label_uses_named_attributes_and_unit_without_internal_ids(self):
        subject = item()
        choice = variant(subject, Size="M", Color="Blue")

        label = item_label(choice)

        self.assertEqual(label, "Exam glove · Color: Blue · Size: M · per pair")
        self.assertNotIn("internal_id", label)

    def test_item_label_uses_name_and_meaningful_unit(self):
        self.assertEqual(
            item_label(item("Cardiac monitor", unit="each")),
            "Cardiac monitor · each",
        )

    def test_variantless_choice_uses_item_name_and_unit(self):
        self.assertEqual(
            item_label(item("Bandage")),
            "Bandage · per pair",
        )

    def test_record_mapping_uses_its_item_and_variant(self):
        subject = item("Protective gown")
        record = {"item": subject, "variant": variant(subject, Size="L")}

        self.assertEqual(
            item_label(record),
            "Protective gown · Size: L · per pair",
        )

    def test_duplicate_names_use_existing_human_context(self):
        first = item(category="Sterile", alternate_names=["Small glove"])
        second = item(category="Non-sterile", alternate_names=["Utility glove"])

        options, _ambiguous, labels = choice_options(
            [ItemChoice("one", first), ItemChoice("two", second)]
        )
        labels = dict(options) | labels

        self.assertIn("category: Sterile", labels["one"])
        self.assertIn("category: Non-sterile", labels["two"])
        self.assertNotIn("internal_id", labels["one"])

    def test_duplicate_names_can_be_disambiguated_by_variant_attributes(self):
        first, second = item("Exam glove"), item("Exam glove")
        options, _ambiguous, labels = choice_options(
            [
                ItemChoice("one", first, variant(first, Size="S")),
                ItemChoice("two", second, variant(second, Size="M")),
            ]
        )

        labels = dict(options) | labels
        self.assertIn("Size: S", labels["one"])
        self.assertIn("Size: M", labels["two"])

    def test_exact_duplicate_human_choices_fail_closed(self):
        _options, ambiguous, labels = choice_options(
            [ItemChoice("first-id", item()), ItemChoice("second-id", item())]
        )
        self.assertTrue(ambiguous)
        self.assertEqual(set(labels), {"first-id", "second-id"})

    def test_safe_options_omit_both_ambiguous_ids_and_report_it(self):
        options, ambiguous = safe_choice_options(
            [ItemChoice("first-id", item()), ItemChoice("second-id", item())]
        )

        self.assertEqual(options, [])
        self.assertTrue(ambiguous)

    def test_ambiguous_saved_target_is_preserved_without_a_line_id(self):
        lines = [SimpleNamespace(pk=10, item_id=1, variant_id=None)]
        rows = [{"target": "1"}, {"target": "2"}]

        shown = preserve_ambiguous_draft_choices(rows, lines, {"1": "Exam glove"})

        self.assertIn(
            "current draft item with an ambiguous label", shown[0]["preserved_target_label"]
        )
        self.assertNotIn("preserved_target_label", shown[1])

    def test_ambiguous_variant_target_is_preserved_only_if_already_in_the_draft(self):
        lines = [{"item_id": "1", "variant_id": "7"}]
        rows = [{"target": "1/7"}, {"target": "1/8"}]

        shown = preserve_ambiguous_draft_choices(rows, lines, {"1/7": "Exam glove"})

        self.assertIn("preserved_target_label", shown[0])
        self.assertNotIn("preserved_target_label", shown[1])

    def test_safe_options_preserve_stable_values_for_distinct_labels(self):
        subject = item()
        options, ambiguous = safe_choice_options(
            [ItemChoice("small-id", subject, variant(subject, Size="S"))]
        )

        self.assertEqual(options, [("small-id", "Exam glove · Size: S · per pair")])
        self.assertFalse(ambiguous)

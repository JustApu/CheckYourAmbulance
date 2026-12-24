"""Inventory's reads from Vehicle checks stay behind ID based facade calls (issue #768)."""

import ast
from pathlib import Path

from django.test import SimpleTestCase


class VehicleChecksRelationBoundaryTests(SimpleTestCase):
    def test_runtime_does_not_follow_vehicle_checks_relations(self):
        inventory = Path(__file__).resolve().parents[1]
        relation_names = {"vehicle", "deficiency", "inspection_item", "found_vehicle"}
        query_methods = {
            "filter",
            "exclude",
            "get",
            "get_or_create",
            "update_or_create",
            "order_by",
            "values",
            "values_list",
            "only",
            "defer",
            "alias",
            "annotate",
            "select_related",
            "prefetch_related",
            "Q",
            "F",
            "OuterRef",
        }
        findings = []

        for path in inventory.rglob("*.py"):
            if "migrations" in path.parts or "tests" in path.parts or path.name == "models.py":
                continue
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute) and node.attr in relation_names:
                    findings.append(f"{path.relative_to(inventory)}:{node.lineno}: .{node.attr}")
                if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                    continue
                if node.func.attr not in query_methods:
                    continue
                query_values = [*node.args, *(keyword.value for keyword in node.keywords)]
                for keyword in node.keywords:
                    if keyword.arg and relation_names & set(keyword.arg.split("__")):
                        findings.append(
                            f"{path.relative_to(inventory)}:{keyword.value.lineno}: "
                            f"query path {keyword.arg}"
                        )
                for value in query_values:
                    for literal in ast.walk(value):
                        if not isinstance(literal, ast.Constant) or not isinstance(
                            literal.value, str
                        ):
                            continue
                        parts = set(literal.value.split("__"))
                        if not relation_names & parts:
                            continue
                        if "__" not in literal.value and node.func.attr not in {
                            "select_related",
                            "prefetch_related",
                        }:
                            continue
                        findings.append(
                            f"{path.relative_to(inventory)}:{literal.lineno}: "
                            f"query path {literal.value}"
                        )

        self.assertEqual(findings, [], "Use vehicle/item/problem IDs and vehicle_checks.facade")

    def test_templates_render_plain_vehicle_labels(self):
        inventory = Path(__file__).resolve().parents[1]
        template = (inventory / "templates/inventory/property_audit.html").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("finding.found_vehicle.", template)

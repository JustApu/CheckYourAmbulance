"""Management command to generate and compare schema fingerprints.

Usage:
  python manage.py schema_fingerprint [alias] [--compare FINGERPRINT_FILE]
  python manage.py schema_fingerprint --agency <agency_id> [--compare FINGERPRINT_FILE]
  python manage.py schema_fingerprint --routing [--compare FINGERPRINT_FILE]

Options:
  alias                 Database alias (default: default)
  --agency <id>         Generate fingerprint for an agency database by agency ID
  --routing             Generate fingerprint for the routing database
  --compare <file>      Compare with a previously saved fingerprint file

Output:
  Prints the fingerprint as sorted JSON and the SHA-256 hash.
  With --compare, prints differences between the current and saved fingerprint.
"""

from __future__ import annotations

import argparse
import json
from typing import TYPE_CHECKING

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connections

from tools.schema_fingerprint import compare_fingerprints, generate_fingerprint

if TYPE_CHECKING:
    pass


class Command(BaseCommand):
    help = "Generate a read-only, deterministic fingerprint of a database's schema."

    def add_arguments(self, parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "alias",
            nargs="?",
            default="default",
            help="Database alias (default: default)",
        )
        parser.add_argument(
            "--agency",
            type=int,
            help="Generate fingerprint for an agency database by agency ID",
        )
        parser.add_argument(
            "--routing",
            action="store_true",
            help="Generate fingerprint for the routing database",
        )
        parser.add_argument(
            "--compare",
            type=str,
            help="Compare with a previously saved fingerprint file",
        )
        parser.add_argument(
            "--json",
            action="store_true",
            help="Output only the JSON fingerprint (no hash or comparison)",
        )
        parser.add_argument(
            "--hash-only",
            action="store_true",
            help="Output only the hash value",
        )

    def handle(self, *args: object, **options: object) -> None:
        alias = options.get("alias")
        agency_id = options.get("agency")
        routing = options.get("routing")
        compare_file = options.get("compare")
        json_only = options.get("json")
        hash_only = options.get("hash_only")

        # Validate options
        if agency_id is not None and routing:
            raise CommandError("--agency and --routing cannot be used together")
        if agency_id is not None and alias != "default":
            raise CommandError("--agency and an explicit alias cannot be used together")
        if routing and alias != "default":
            raise CommandError("--routing and an explicit alias cannot be used together")

        # Determine the database to use
        using = alias
        if routing:
            using = "routing"
        elif agency_id is not None:
            # Get the agency database alias for the given agency ID
            using = self._get_agency_database_alias(agency_id)

        # Connect to the database
        try:
            connection = connections[using]
        except KeyError:
            raise CommandError(f"Unknown database alias: {using}") from None

        # Generate the fingerprint
        try:
            with connection.cursor() as cursor:
                result = generate_fingerprint(cursor)
        except Exception as exc:
            raise CommandError(f"Failed to generate fingerprint: {exc}") from exc

        # Output based on flags
        if hash_only:
            self.stdout.write(result["hash"])
        elif json_only:
            self.stdout.write(json.dumps(result["schema"], sort_keys=True, indent=2))
        else:
            # Print full output
            self.stdout.write(json.dumps(result["schema"], sort_keys=True, indent=2))
            self.stdout.write("")
            self.stdout.write(f"# SHA-256: {result['hash']}")

        # Compare with saved fingerprint if requested
        if compare_file:
            try:
                with open(compare_file, encoding="utf-8") as f:
                    saved = json.load(f)
            except FileNotFoundError:
                raise CommandError(f"File not found: {compare_file}") from None
            except json.JSONDecodeError as exc:
                raise CommandError(f"Invalid JSON in compare file: {exc}") from exc

            # Ensure saved has the expected structure
            if not isinstance(saved, dict) or "schema" not in saved or "hash" not in saved:
                raise CommandError(
                    "Compare file must be a fingerprint JSON with 'schema' and 'hash' keys"
                )

            differences = compare_fingerprints(result, saved)

            if differences:
                self.stdout.write("")
                self.stdout.write("# Differences:")
                for diff in differences:
                    self.stdout.write(f"  - {diff}")
            else:
                self.stdout.write("")
                self.stdout.write("# Fingerprints match.")

    def _get_agency_database_alias(self, agency_id: int) -> str:
        """Get the database alias for an agency from the routing database.

        This uses the agency's stored configuration to determine which database
        alias to use.
        """
        # Use the routing database to look up the agency
        routing = connections["routing"]

        try:
            with routing.cursor() as cursor:
                # Get the agency's database alias from routing_agency
                cursor.execute(
                    "SELECT database_alias FROM routing_agency WHERE id = %s",
                    [agency_id],
                )
                row = cursor.fetchone()

                if row is None:
                    raise CommandError(f"Agency with ID {agency_id} not found")

                alias = row[0]

                # Verify the alias exists in settings
                if alias not in settings.DATABASES:
                    raise CommandError(
                        f"Database alias '{alias}' for agency {agency_id} not found in settings"
                    )

                return alias
        except Exception as exc:
            raise CommandError(f"Failed to lookup agency database: {exc}") from exc

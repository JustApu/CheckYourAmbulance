"""Seed the first system-administrator invitation (SPEC TEN-8)."""

from django.core.management.base import BaseCommand, CommandError

from cya.routing.admin_lifecycle import AdminLifecycleRefused, bootstrap_system_administrator


class Command(BaseCommand):
    help = "Create the first system-administrator invitation. Refuses once any entry exists."

    def add_arguments(self, parser):
        parser.add_argument("--email", required=True)

    def handle(self, *args, **options):
        try:
            administrator = bootstrap_system_administrator(
                options["email"], operator_label=_operator_label()
            )
        except AdminLifecycleRefused as exc:
            raise CommandError(str(exc)) from None
        self.stdout.write(
            self.style.SUCCESS(f"Created system-administrator invitation {administrator.pk}.")
        )


def _operator_label():
    import getpass
    import os

    name = os.environ.get("SUDO_USER") or os.environ.get("USER") or getpass.getuser()
    name = "".join(character for character in name if character.isprintable()).strip()[:38]
    return f"bootstrap_system_administrator by {name or 'unknown operator'}"

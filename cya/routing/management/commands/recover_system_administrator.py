"""Recover system-administrator access through an audited operator command (SPEC TEN-8)."""

import getpass
import os

from django.core.management.base import BaseCommand, CommandError

from cya.routing.admin_lifecycle import AdminLifecycleRefused, recover_system_administrator


class Command(BaseCommand):
    help = "Add a system administrator with an operator identity and mandatory recovery reason."

    def add_arguments(self, parser):
        parser.add_argument("--email", required=True)
        parser.add_argument("--reason", required=True)

    def handle(self, *args, **options):
        reason = _clean(options["reason"])
        if not reason or len(reason) > 120:
            raise CommandError("--reason must contain 1 to 120 printable characters.")
        name = os.environ.get("SUDO_USER") or os.environ.get("USER") or getpass.getuser()
        name = _clean(name)[:38] or "unknown operator"
        label = f"recover_system_administrator by {name}; reason: {reason}"
        try:
            administrator = recover_system_administrator(options["email"], operator_label=label)
        except AdminLifecycleRefused as exc:
            raise CommandError(str(exc)) from None
        self.stdout.write(
            self.style.SUCCESS(f"Recovered system-administrator invitation {administrator.pk}.")
        )


def _clean(value):
    if not isinstance(value, str):
        return ""
    return " ".join("".join(ch for ch in value if ch.isprintable()).split())

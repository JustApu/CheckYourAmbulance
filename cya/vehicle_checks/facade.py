"""Public integration hooks for the Vehicle checks module."""

from __future__ import annotations


def seed_organization(organization_id, now):
    """Create the deficiency defaults needed by new vehicle checks organizations."""
    from cya.deficiencies.categories import ensure_default_categories
    from cya.deficiencies.severity import ensure_default_severities

    ensure_default_severities(organization_id, now)
    ensure_default_categories(organization_id, now)


def after_command(receipt):
    """Run after every audited command's domain effects, before the success audit and COMMIT."""
    from cya.obligations import refresh

    refresh.refresh_for_receipt(receipt)

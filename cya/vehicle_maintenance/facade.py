"""Public integration hooks for the Vehicle maintenance module (docs/modules.md)."""


def still_visible(row, user):
    """Recheck a due-rule alert through the shared maintenance implementation."""
    from cya.maintenance.alerts import still_visible as maintenance_alert_still_visible

    return maintenance_alert_still_visible(row, user)


def still_visible_many(rows, user):
    """Recheck a digest batch through the shared maintenance implementation."""
    from cya.maintenance.alerts import still_visible_many as maintenance_alerts_visible_many

    return maintenance_alerts_visible_many(rows, user)


def home_attention(user, now):
    """Show maintenance due states from core Home without requiring Vehicle checks."""
    from cya.maintenance.home_panels import vehicle_attention

    return vehicle_attention(user, now)

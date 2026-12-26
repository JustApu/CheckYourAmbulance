from django.apps import AppConfig


class MaintenanceConfig(AppConfig):
    """Core records that Vehicle and Equipment maintenance share (SPEC 19.0.0 §11, TEN-7)."""

    name = "cya.maintenance"
    label = "cya_maintenance"

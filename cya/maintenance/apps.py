from django.apps import AppConfig


class MaintenanceConfig(AppConfig):
    """Core records that Vehicle and Equipment maintenance share (SPEC 19.0.0 §11, TEN-7)."""

    name = "cya.maintenance"
    label = "cya_maintenance"

    def ready(self):
        # Work owns stored files (PHO-11): the shared archive, retention, restore and purge jobs
        # find them through this registration.
        from cya.deficiencies.stored_file_owners import register_files
        from cya.maintenance.files import FILES

        register_files(FILES)

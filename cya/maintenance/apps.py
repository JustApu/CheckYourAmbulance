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
        # Issue #831: route, action and command marks share the single Equipment-checks release
        # gate. This branch can precede issue #832, so absence of that gate leaves the mark closed.
        try:
            from cya.maintenance.check_gate import equipment_checks_open
        except ModuleNotFoundError as error:
            if error.name != "cya.maintenance.check_gate":
                raise
        else:
            from cya.routing.modules import set_check_settings_gate

            set_check_settings_gate(equipment_checks_open)

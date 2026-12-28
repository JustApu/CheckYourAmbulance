from django.apps import AppConfig


class MaintenanceConfig(AppConfig):
    """Core records that Vehicle and Equipment maintenance share (SPEC 19.0.0 §11, TEN-7)."""

    name = "cya.maintenance"
    label = "cya_maintenance"

    def ready(self):
        # Work owns stored files (PHO-11): the shared archive, retention, restore and purge jobs
        # find them through this registration.
        from cya.deficiencies.stored_file_owners import register_files
        from cya.maintenance.check_gate import equipment_checks_open
        from cya.maintenance.files import FILES
        from cya.routing.modules import set_check_settings_gate

        register_files(FILES)
        # The settings that both kinds of check share (EQC-17): an agency with only Equipment
        # maintenance has them once equipment checks are open (§2.1d).
        set_check_settings_gate(equipment_checks_open)

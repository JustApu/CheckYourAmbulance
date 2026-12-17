from django.apps import AppConfig


class InventoryConfig(AppConfig):
    name = "cya.inventory"
    label = "cya_inventory"

    def ready(self):
        # Property incidents own stored files (SPEC PHO-10): the archive job locks the incident
        # while it archives one of its files, the retention command also removes expired
        # server copies of incident files, and the restore command fetches theirs again (FS-8).
        from cya.deficiencies.stored_file_owners import (
            register,
            register_restore,
            register_retention,
        )
        from cya.inventory.incident_file_lifecycle import (
            remove_expired_incident_copies,
            restore_incident_copies,
        )
        from cya.inventory.incident_files import lock_file_owner

        register(lock_file_owner)
        register_retention(remove_expired_incident_copies)
        register_restore(restore_incident_copies)

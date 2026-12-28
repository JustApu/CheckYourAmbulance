from django.apps import AppConfig


class InventoryConfig(AppConfig):
    name = "cya.inventory"
    label = "cya_inventory"

    def ready(self):
        # Property incidents own stored files (SPEC PHO-10): the shared archive, retention, restore
        # and purge jobs find them through this registration (FS-4, FS-6, FS-8).
        from cya.deficiencies.stored_file_owners import register_files
        from cya.inventory.incident_file_lifecycle import FILES

        register_files(FILES)

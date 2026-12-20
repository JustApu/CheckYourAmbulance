"""Django-free catalogue of subscribable agency modules."""

MODULE_VEHICLE_CHECKS = "vehicle_checks"
MODULE_INVENTORY = "inventory"

MODULES = ((MODULE_VEHICLE_CHECKS, "Ambulance checks"), (MODULE_INVENTORY, "Inventory"))
MODULE_KEYS = tuple(key for key, _label in MODULES)

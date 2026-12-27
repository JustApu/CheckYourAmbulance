"""Django-free catalogue of subscribable agency modules."""

MODULE_VEHICLE_CHECKS = "vehicle_checks"
MODULE_INVENTORY = "inventory"
# SPEC 19.0.0 §11 (issue #806).
MODULE_VEHICLE_MAINTENANCE = "vehicle_maintenance"
MODULE_EQUIPMENT_MAINTENANCE = "equipment_maintenance"
# SPEC 20.0.0 §11a (issue #622).
MODULE_PURCHASING = "purchasing"

MODULES = (
    (MODULE_VEHICLE_CHECKS, "Ambulance checks"),
    (MODULE_INVENTORY, "Inventory"),
    (MODULE_VEHICLE_MAINTENANCE, "Vehicle maintenance"),
    (MODULE_EQUIPMENT_MAINTENANCE, "Equipment maintenance"),
    (MODULE_PURCHASING, "Purchasing"),
)
MODULE_KEYS = tuple(key for key, _label in MODULES)

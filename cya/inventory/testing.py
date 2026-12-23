"""Public test-support surface for the inventory module.

This module re-exports test fixtures and helpers that other modules' tests may import.
It is the public interface for test support; test files should not import from
cya.inventory.tests directly (except for specific fixtures documented here).

For production code, use cya.inventory.facade for public APIs and cya.inventory.registry
for module discovery. The testing module is only for test code.
"""

# Exports for cross-module test imports
from cya.inventory.tests.test_allocation import AllocationCase
from cya.inventory.tests.test_catalog import GLOVES as CATALOG_GLOVES
from cya.inventory.tests.test_catalog import CatalogCase
from cya.inventory.tests.test_corrections import WHY, CorrectionCase, CorrectionPageTests
from cya.inventory.tests.test_counts import BLIND, CountCase
from cya.inventory.tests.test_dispositions import DispositionCase
from cya.inventory.tests.test_entries import NOW as ENTRY_NOW
from cya.inventory.tests.test_entries_affecting_property import (
    PropertyCase as PropertyAffectingCase,
)
from cya.inventory.tests.test_incoming import IncomingCase
from cya.inventory.tests.test_inventory import InventoryCase
from cya.inventory.tests.test_ledger import LATER as LEDGER_LATER
from cya.inventory.tests.test_ledger import PLAIN, SERVICE, LedgerCase
from cya.inventory.tests.test_limits import LimitCase
from cya.inventory.tests.test_lots import NOW as LOT_NOW
from cya.inventory.tests.test_migration_ledger import MigrationLedgerCase
from cya.inventory.tests.test_property import PropertyCase
from cya.inventory.tests.test_receiving import ReceivingCase
from cya.inventory.tests.test_restocking import GLOVES, GOWNS, RestockingCase
from cya.inventory.tests.test_returns import ReturnCase
from cya.inventory.tests.test_transfers import TransferCase
from cya.inventory.tests.test_units import UnitCase

__all__ = (
    "AllocationCase",
    "BLIND",
    "CATALOG_GLOVES",
    "CatalogCase",
    "CorrectionCase",
    "CorrectionPageTests",
    "CountCase",
    "DispositionCase",
    "GLOVES",
    "GOWNS",
    "IncomingCase",
    "InventoryCase",
    "LedgerCase",
    "LimitCase",
    "LOT_NOW",
    "LEDGER_LATER",
    "MigrationLedgerCase",
    "ENTRY_NOW",
    "PLAIN",
    "PropertyAffectingCase",
    "PropertyCase",
    "ReceivingCase",
    "RestockingCase",
    "ReturnCase",
    "SERVICE",
    "TransferCase",
    "UnitCase",
    "WHY",
)

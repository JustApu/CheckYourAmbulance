"""Public test-support surface for the inventory module.

This module re-exports test fixtures and helpers that other modules' tests may import.
It is the public interface for test support; test files should not import from
cya.inventory.tests directly (except for specific fixtures documented here).

For production code, use cya.inventory.facade for public APIs and cya.inventory.registry
for module discovery. The testing module is only for test code.
"""

# Exports for cross-module test imports
from cya.inventory.tests.test_restocking import RestockingCase, BOTH_MODULES, LATER, GLOVES, GOWNS
from cya.inventory.tests.test_catalog import CatalogCase, GLOVES as CATALOG_GLOVES
from cya.inventory.tests.test_ledger import LedgerCase, LATER, PLAIN, NO_POLICIES, SERVICE
from cya.inventory.tests.test_allocation import AllocationCase
from cya.inventory.tests.test_corrections import CorrectionCase, CorrectionPageTests, WHY
from cya.inventory.tests.test_counts import CountCase, BLIND
from cya.inventory.tests.test_dispositions import DispositionCase
from cya.inventory.tests.test_holds import HoldCase
from cya.inventory.tests.test_imports import ImportCase
from cya.inventory.tests.test_receiving import ReceivingCase
from cya.inventory.tests.test_returns import ReturnCase, TRAINING, OTHER_DATE
from cya.inventory.tests.test_suppliers import ACME
from cya.inventory.tests.test_transfers import TransferCase
from cya.inventory.tests.test_two_stage_transfers import TwoStagePageCase
from cya.inventory.tests.test_units import UnitCase
from cya.inventory.tests.test_withdrawals import WithdrawalCase

__all__ = (
    "RestockingCase",
    "BOTH_MODULES",
    "LATER",
    "GLOVES",
    "GOWNS",
    "CatalogCase",
    "CATALOG_GLOVES",
    "LedgerCase",
    "PLAIN",
    "NO_POLICIES",
    "SERVICE",
    "AllocationCase",
    "CorrectionCase",
    "CorrectionPageTests",
    "WHY",
    "CountCase",
    "BLIND",
    "DispositionCase",
    "HoldCase",
    "ImportCase",
    "ReceivingCase",
    "ReturnCase",
    "TRAINING",
    "OTHER_DATE",
    "ACME",
    "TransferCase",
    "TwoStagePageCase",
    "UnitCase",
    "WithdrawalCase",
)

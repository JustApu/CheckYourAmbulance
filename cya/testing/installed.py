"""Which modules this test run installs (issue #720).

A module's lane also runs with only core, the shared stored files and that module installed
(``cya.testing.scoped_settings``). Tests that need the other module's tables say so here: they are
skipped in that run and still run in the full install.
"""

import unittest

from django.conf import settings

from cya.routing import registries
from cya.routing.catalog import MODULE_KEYS

_INSTALLED = frozenset(key for key, _ in registries.REGISTRIES)
# The module of a module-alone run, or None in a run of the whole product.
_ALONE = getattr(settings, "SCOPED_MODULE", None)


def installed(module_key):
    return module_key in _INSTALLED


def _usable(module_key):
    """Whether tests of the module can run here. A maintenance module's run keeps every app
    installed, but its test agency has that module only (cya.testing.scoped_settings)."""
    return installed(module_key) and _ALONE in (None, module_key)


def test_modules_default():
    """What a test agency subscribes to unless a test says otherwise: Ambulance checks, or in an
    module-alone run, that module. No agency has a module that is not installed."""
    return frozenset({_ALONE or "vehicle_checks"})


def requires_module(module_key):
    """Skip a test class or method when the test agency cannot have the module."""
    return unittest.skipUnless(_usable(module_key), f"needs the {module_key} module")


_EVERY_MODULE = frozenset(MODULE_KEYS)

# For tests of the whole product (its route list, navigation, audit manifest and migration
# history): they hold only where every module is installed.
requires_full_install = unittest.skipUnless(
    _ALONE is None and _EVERY_MODULE <= _INSTALLED, "needs every module installed"
)


def require_full_install_for_tests():
    """Call before a test module's imports; skips the whole module without every module."""
    if _ALONE is not None or not _EVERY_MODULE <= _INSTALLED:
        raise unittest.SkipTest("needs every module installed")


def require_module_for_tests(module_key):
    """Call before a test module's imports that need the other module; skips the whole module."""
    if not _usable(module_key):
        raise unittest.SkipTest(f"needs the {module_key} module")

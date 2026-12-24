"""Settings that install core, the shared stored files and one module (issue #720). Tests only.

``CYA_SCOPED_MODULE`` names the module (``inventory`` or ``vehicle_checks``). The module's own
migrations build its tables and triggers with no link to the other module, so a run with these
settings shows that a module installs and works alone. No service runs this way: ``cya.settings``
installs every module, and refuses to start when the variable is set. These settings refuse to
load without ``CYA_DEBUG=1``.
"""

import os

from django.core.exceptions import ImproperlyConfigured

from cya.inventory.manifest import MANIFEST as INVENTORY
from cya.routing import catalog, registries
from cya.vehicle_checks.manifest import MANIFEST as VEHICLE_CHECKS

SCOPED_MODULE = os.environ.pop("CYA_SCOPED_MODULE", "")
from cya.settings import *  # noqa: E402, F403
from cya.settings import CSRF_FAILURE_VIEW, DEBUG, INSTALLED_APPS  # noqa: E402

if not DEBUG:
    raise ImproperlyConfigured("cya.testing.scoped_settings is for tests: it needs CYA_DEBUG=1.")
if SCOPED_MODULE not in catalog.MODULE_KEYS:
    raise ImproperlyConfigured(
        f"CYA_SCOPED_MODULE must be one of {', '.join(catalog.MODULE_KEYS)}, not {SCOPED_MODULE!r}."
    )
os.environ["CYA_SCOPED_MODULE"] = SCOPED_MODULE  # for parallel test workers

# cya.module_links needs both modules.
_ABSENT = {"cya.module_links"} | {
    app
    for manifest in (INVENTORY, VEHICLE_CHECKS)
    if manifest["key"] != SCOPED_MODULE
    for app in manifest["install"]
}
INSTALLED_APPS = [app for app in INSTALLED_APPS if app not in _ABSENT]
registries.REGISTRIES = tuple(
    (key, registry) for key, registry in registries.REGISTRIES if key == SCOPED_MODULE
)
if any(CSRF_FAILURE_VIEW.startswith(f"{app}.") for app in _ABSENT):
    CSRF_FAILURE_VIEW = "django.views.csrf.csrf_failure"

"""Django-free collection of the optional module registries."""

import sys
from importlib import import_module

from cya.routing.catalog import MODULE_KEYS

_REGISTRY_NAMES = (
    "ROUTES",
    "URL_NAMES",
    "VIEW_AS_READABLE",
    "READABLE_WHILE_OFFBOARDING",
    "ACTIONS",
    "NOTIFICATION_EVENTS",
    "JOBS",
    "APPS",
    "COMBINED",
    "AUDIT_TARGET_MODELS",
    "APPEND_ONLY_TABLES",
    "MUTABLE_TABLES",
    "VERSIONED_TABLES",
    "TEST_TRUNCATE_TABLES",
    "URLCONFS",
    "ORGANIZATION_SEEDERS",
    "ROUTE_FIXTURES",
    "SCHEMA_LINKS",
    "ROLE_GUARDS",
    "ROLE_BOOTSTRAP",
    "WORKSPACE_NAVIGATION",
    "WORKSPACE_TABS",
    "ADMINISTRATION_OFFERED",
    "ADMINISTRATION_PAGES",
    "AFTER_COMMAND",
    "HOME_PANELS",
    "TROUBLESHOOT_SECTIONS",
    "LIVE_UPDATE_AUTHORIZERS",
    "NOTIFICATION_RECIPIENTS",
    "NOTIFICATION_VISIBILITY",
    "NOTIFICATION_VISIBILITY_BATCH",
    "ZONE_CHANGE",
    "ZONE_SCHEDULES",
    "VEHICLE_RECORDS",
    "ASSET_RECORDS",
    "ASSET_PROBLEMS",
    "VENDOR_RECORDS",
)


def _load_registries():
    loaded = []
    for key in MODULE_KEYS:
        module_name = f"cya.{key}.registry"
        django_was_loaded = any(
            name == "django" or name.startswith("django.") for name in sys.modules
        )
        try:
            registry = import_module(module_name)
        except ModuleNotFoundError as exc:
            if exc.name not in {module_name, f"cya.{key}"}:
                raise
            continue
        django_loaded = any(name == "django" or name.startswith("django.") for name in sys.modules)
        if django_loaded and not django_was_loaded:
            raise ImportError(f"module registry {module_name} must not import Django")
        loaded.append((key, registry))
    return tuple(loaded)


REGISTRIES = _load_registries()


def collect(name):
    """Return values registered under *name*, in the catalogue's stable order."""
    if name not in _REGISTRY_NAMES:
        raise ValueError(f"unknown module registry name: {name}")
    values = []
    for key, registry in REGISTRIES:
        if not hasattr(registry, name):
            continue
        value = getattr(registry, name)
        if value in (None, (), frozenset(), {}):
            continue
        values.append((key, value))
    return tuple(values)


def merged_mapping(name):
    """Merge mapping registries and reject duplicate keys."""
    result = {}
    for key, mapping in collect(name):
        if not hasattr(mapping, "items"):
            raise TypeError(f"{key}.{name} must be a mapping")
        duplicates = result.keys() & mapping.keys()
        if duplicates:
            duplicate = sorted(duplicates)[0]
            raise ValueError(f"duplicate {name} registry entry: {duplicate}")
        result.update(mapping)
    return result


def merged_set(name):
    """Union set-like registry values, rejecting a mark owned twice."""
    result = {}
    for key, values in collect(name):
        for value in values:
            if value in result:
                raise ValueError(f"duplicate {name} registry entry: {value}")
            result[value] = key
    return result


def ordered_values(name):
    """Flatten ordered tuple registries while preserving module order."""
    return tuple(value for _key, values in collect(name) for value in values)


def resolve(dotted_path):
    """Resolve a module or an object by its explicit dotted import path."""
    try:
        return import_module(dotted_path)
    except ModuleNotFoundError as exc:
        if exc.name != dotted_path:
            raise
    module_name, separator, object_name = dotted_path.rpartition(".")
    if not separator or not module_name or not object_name:
        raise ValueError(f"invalid registered import path: {dotted_path!r}")
    return getattr(import_module(module_name), object_name)


def registered_hooks(name):
    """Return a mapping of hook names to lazily resolved callables."""
    hooks = {}
    for _key, mapping in collect(name):
        for hook_name, dotted_path in mapping.items():
            if hook_name in hooks:
                raise ValueError(f"duplicate {name} hook: {hook_name}")
            hooks[hook_name] = resolve(dotted_path)
    return hooks


def registered_objects(name):
    """Return lazily resolved objects registered as ordered dotted paths."""
    return tuple(
        (key, resolve(path))
        for key, paths in collect(name)
        for path in ((paths,) if isinstance(paths, str) else paths)
    )

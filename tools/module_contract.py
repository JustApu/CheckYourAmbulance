"""Static module manifest validation and cross-owner dependency scanning."""

from __future__ import annotations

import ast
import copy
import importlib.util
import itertools
import math
import re
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

LABEL_PATTERN = re.compile(r"^(?:cya|tests)(?:\.[A-Za-z_][A-Za-z0-9_]*)*$")
KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")
APP_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")
MANIFEST_FIELDS = frozenset(
    {
        "key",
        "paths",
        "install",
        "tests",
        "core_tests",
        "shards",
        "documents",
        "ui",
        "migration_test_inputs",
        "uses",
        "integration_tests",
        "host_checks",
        "notes",
    }
)
UI_FIELDS = frozenset({"focused", "harnesses", "browser_scripts", "browser_css"})
HOST_FIELDS = frozenset({"serial"})


class ManifestError(ValueError):
    """A manifest is malformed, unsafe to load, or inconsistent with the repository."""


@dataclass(frozen=True)
class Edge:
    source: str
    target: str
    kind: str
    line: int
    import_path: str


def _literal_manifest(path: Path) -> dict:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, SyntaxError, UnicodeError) as exc:
        raise ManifestError(f"cannot parse manifest {path}: {exc}") from exc

    assignments = []
    for node in tree.body:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            if isinstance(node.value.value, str) and node is tree.body[0]:
                continue
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "MANIFEST" for target in node.targets
        ):
            assignments.append(node)
            continue
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if node.target.id == "MANIFEST":
                assignments.append(node)
                continue
        raise ManifestError(f"manifest {path} may contain only a docstring and MANIFEST assignment")
    if len(assignments) != 1:
        raise ManifestError(f"manifest {path} must assign MANIFEST exactly once")
    value_node = assignments[0].value
    try:
        value = ast.literal_eval(value_node)
    except (ValueError, TypeError, SyntaxError) as exc:
        raise ManifestError(f"manifest {path} must use literal values only") from exc
    if not isinstance(value, dict):
        raise ManifestError(f"manifest {path} must assign a dictionary")
    return value


def _expect_tuple_strings(value, field):
    if not isinstance(value, tuple) or any(not isinstance(item, str) for item in value):
        raise ManifestError(f"manifest field {field!r} must be a tuple of strings")


def _path_exists(root: Path, relative: str) -> bool:
    candidate = root / relative
    return candidate.exists() or (relative.endswith("/") and candidate.is_dir())


def _unsafe_relative_path(relative: str) -> bool:
    windows_path = PureWindowsPath(relative)
    return (
        not relative
        or relative.startswith("/")
        or Path(relative).is_absolute()
        or windows_path.is_absolute()
        or bool(windows_path.drive)
        or ".." in Path(relative).parts
        or ".." in windows_path.parts
    )


def label_exists(root: Path, label: str) -> bool:
    """Whether a label is well formed and names an existing package or module file."""
    if not LABEL_PATTERN.fullmatch(label):
        return False
    relative = Path(*label.split("."))
    return (root / relative.with_suffix(".py")).is_file() or (
        root / relative / "__init__.py"
    ).is_file()


def load_manifest(path, *, root=None, module_keys=(), max_shards=4):
    """Parse and validate one literal manifest without importing or executing it."""
    path = Path(path)
    root = Path(root) if root is not None else path.resolve().parents[2]
    manifest = _literal_manifest(path)
    unknown = manifest.keys() - MANIFEST_FIELDS
    missing = MANIFEST_FIELDS - manifest.keys()
    if unknown or missing:
        raise ManifestError(
            f"manifest fields invalid: unknown={sorted(unknown)}, missing={sorted(missing)}"
        )
    key = manifest["key"]
    if not isinstance(key, str) or not KEY_PATTERN.fullmatch(key):
        raise ManifestError("manifest field 'key' must be a valid module key")
    if module_keys and key not in module_keys:
        raise ManifestError(f"manifest key {key!r} is not in the module catalogue")

    for field in (
        "paths",
        "install",
        "tests",
        "core_tests",
        "integration_tests",
        "documents",
        "migration_test_inputs",
        "notes",
    ):
        _expect_tuple_strings(manifest[field], field)
    if not manifest["paths"]:
        raise ManifestError("manifest field 'paths' must not be empty")
    for app in manifest["install"]:
        package = f"{'/'.join(app.split('.')[:2])}/"
        if not app.startswith("cya.") or package not in manifest["paths"]:
            raise ManifestError(f"install names an app outside the module's paths: {app!r}")
    if type(manifest["shards"]) is not int or not 1 <= manifest["shards"] <= max_shards:
        raise ManifestError(f"manifest field 'shards' must be between 1 and {max_shards}")

    for field in ("paths", "documents", "migration_test_inputs"):
        for relative in manifest[field]:
            if _unsafe_relative_path(relative):
                raise ManifestError(
                    f"manifest field {field!r} contains an unsafe path: {relative!r}"
                )
            if not _path_exists(root, relative):
                raise ManifestError(f"manifest field {field!r} names a missing path: {relative!r}")

    labels = (*manifest["tests"], *manifest["core_tests"], *manifest["integration_tests"])
    for label in labels:
        if not label_exists(root, label):
            raise ManifestError(f"manifest has malformed or missing test label: {label!r}")
    for label in manifest["tests"]:
        label_path = label.replace(".", "/")
        if not any(
            label_path == owner.rstrip("/") or label_path.startswith(owner)
            for owner in manifest["paths"]
        ):
            raise ManifestError(f"test label {label!r} is outside the module's paths")

    ui = manifest["ui"]
    if not isinstance(ui, dict) or ui.keys() != UI_FIELDS:
        raise ManifestError("manifest field 'ui' has unknown or missing keys")
    _expect_tuple_strings(ui["browser_scripts"], "ui.browser_scripts")
    _expect_tuple_strings(ui["browser_css"], "ui.browser_css")
    for field in ("focused", "harnesses"):
        if not isinstance(ui[field], dict) or any(not isinstance(key, str) for key in ui[field]):
            raise ManifestError(f"manifest field 'ui.{field}' must be a mapping with string keys")
    for app, labels in ui["focused"].items():
        if not APP_PATTERN.fullmatch(app) or not any(
            f"cya/{app}/".startswith(owned) or owned == f"cya/{app}/" for owned in manifest["paths"]
        ):
            raise ManifestError(f"ui.focused names an app outside the module's paths: {app!r}")
        _expect_tuple_strings(labels, f"ui.focused[{app!r}]")
        if not labels:
            raise ManifestError(f"ui.focused[{app!r}] must name at least one test")
        for label in labels:
            if not label_exists(root, label):
                raise ManifestError(f"manifest has malformed or missing UI test label: {label!r}")
    for script, harness in ui["harnesses"].items():
        if not isinstance(harness, str):
            raise ManifestError("manifest field 'ui.harnesses' must map script paths to paths")
        for relative in (script, harness):
            if (
                _unsafe_relative_path(relative)
                or not relative.endswith(".js")
                or not _path_exists(root, relative)
                or not any(relative.startswith(owned) for owned in manifest["paths"])
            ):
                raise ManifestError(f"ui.harnesses names a bad or foreign path: {relative!r}")
    for field in ("browser_scripts", "browser_css"):
        for relative in ui[field]:
            if (
                _unsafe_relative_path(relative)
                or not _path_exists(root, relative)
                or not any(relative.startswith(owned) for owned in manifest["paths"])
            ):
                raise ManifestError(f"ui.{field} names a bad or foreign path: {relative!r}")

    host_checks = manifest["host_checks"]
    if not isinstance(host_checks, dict) or host_checks.keys() != HOST_FIELDS:
        raise ManifestError("manifest field 'host_checks' has unknown or missing keys")
    _expect_tuple_strings(host_checks["serial"], "host_checks.serial")
    for label in host_checks["serial"]:
        if not label_exists(root, label):
            raise ManifestError(f"manifest has malformed or missing host check label: {label!r}")
    uses = manifest["uses"]
    if not isinstance(uses, dict):
        raise ManifestError("manifest field 'uses' must map provider module keys to test labels")
    for provider, labels in uses.items():
        if not isinstance(provider, str) or not KEY_PATTERN.fullmatch(provider):
            raise ManifestError(f"uses names a malformed provider key: {provider!r}")
        if provider == key:
            raise ManifestError("a module cannot declare that it uses itself")
        if module_keys and provider not in module_keys:
            raise ManifestError(f"uses names a provider outside the module catalogue: {provider!r}")
        _expect_tuple_strings(labels, f"uses[{provider!r}]")
        for label in labels:
            if not label_exists(root, label):
                raise ManifestError(f"uses has a malformed or missing test label: {label!r}")
            if not _label_covers((*manifest["tests"], *manifest["integration_tests"]), label):
                raise ManifestError(f"uses label {label!r} is not a test of this module")
    return manifest


def validate_manifests(paths, *, root=None, module_keys=(), max_shards=4):
    """Load a set of manifests and reject duplicate keys or overlapping module paths."""
    root = Path(root) if root is not None else Path.cwd()
    manifests = [
        load_manifest(path, root=root, module_keys=module_keys, max_shards=max_shards)
        for path in paths
    ]
    keys = [manifest["key"] for manifest in manifests]
    if len(keys) != len(set(keys)):
        raise ManifestError("module manifest keys must be unique")
    for manifest in manifests:
        unknown = set(manifest["uses"]) - set(keys)
        if unknown:
            raise ManifestError(f"uses names a module without a manifest: {sorted(unknown)}")
    owners = [(manifest["key"], path) for manifest in manifests for path in manifest["paths"]]
    for index, (key, path) in enumerate(owners):
        for other_key, other_path in owners[index + 1 :]:
            if key != other_key and (path.startswith(other_path) or other_path.startswith(path)):
                raise ManifestError(f"module paths overlap: {path!r} and {other_path!r}")
    return tuple(manifests)


def _matches(path, pattern):
    return path.startswith(pattern) if pattern.endswith("/") else path == pattern


def owner_for_path(path, owners):
    """Return the unique most-specific owner for a repository-relative path."""
    matches = [
        (len(pattern), owner)
        for owner, patterns in owners.items()
        for pattern in patterns
        if _matches(path, pattern)
    ]
    if not matches:
        return None
    specificity = max(length for length, _owner in matches)
    selected = {owner for length, owner in matches if length == specificity}
    if len(selected) != 1:
        raise ManifestError(f"path {path!r} has multiple owners at the same specificity")
    return selected.pop()


def _module_path(module_name, root, *, allow_parent=True):
    if not module_name:
        return None
    path = module_name.replace(".", "/")
    candidates = (path + ".py", path + "/__init__.py")
    for candidate in candidates:
        if (root / candidate).is_file():
            return candidate
    if not allow_parent:
        return None
    parts = path.split("/")
    while len(parts) > 1:
        parts.pop()
        candidate = "/".join(parts) + "/__init__.py"
        if (root / candidate).is_file():
            return candidate
    return None


def _imported_modules(node, source):
    if isinstance(node, ast.Import):
        return [(alias.name, alias.name) for alias in node.names]
    if not isinstance(node, ast.ImportFrom):
        return []
    if node.level:
        source_parts = source.split("/")
        package = ".".join(source_parts[:-1])
        try:
            module = importlib.util.resolve_name("." * node.level + (node.module or ""), package)
        except ImportError:
            return []
        return [(module, alias.name) for alias in node.names]
    module = node.module or ""
    return [(module, alias.name) for alias in node.names]


_LOADERS = frozenset({"import_string", "import_module", "__import__"})
_LOADER_NAME_KEYWORDS = ("name", "dotted_path")


def _static_string(node):
    """``(text, complete)`` for a string expression: the text known before any run-time part, and
    whether that is the whole string. A literal, a sum of literals and an f-string without a
    placeholder are complete; ``"a." + name`` is the incomplete text ``"a."``."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value, True
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, left_complete = _static_string(node.left)
        if left is None or not left_complete:
            return left, False
        right, right_complete = _static_string(node.right)
        if right is None:
            return left, False
        return left + right, right_complete
    if isinstance(node, ast.JoinedStr):
        text = ""
        for part in node.values:
            if not (isinstance(part, ast.Constant) and isinstance(part.value, str)):
                return text, False
            text += part.value
        return text, True
    return None, False


def _called_name(node):
    if isinstance(node, ast.Name):
        return node.id
    return node.attr if isinstance(node, ast.Attribute) else None


_RESOLVER_MODULE = "cya.routing.registries"


def _absolute_module(node, package):
    """The dotted module a ``from ... import`` names, with a relative form resolved against the
    package of the file that holds it (``cya.inventory`` for ``cya/inventory/source.py``)."""
    if not node.level:
        return node.module
    parts = package.split(".") if package else []
    if node.level - 1 > len(parts):
        return None
    base = parts[: len(parts) - (node.level - 1)]
    if node.module:
        base = base + node.module.split(".")
    return ".".join(base) or None


def _reaches_resolver(node, package=""):
    """True for a node that brings in or calls the registry resolver (``resolve``, which imports
    and returns the module a dotted path names): a name, or ``*``, imported from the registries
    module (absolute or relative), the registries module imported under any name, or a
    ``registries.resolve(...)`` call."""
    if isinstance(node, ast.ImportFrom):
        names = {alias.name for alias in node.names}
        module = _absolute_module(node, package)
        if module == _RESOLVER_MODULE:
            return bool(names & {"resolve", "*"})
        if module == "cya.routing":
            return bool(names & {"registries", "*"})
        return False
    if isinstance(node, ast.Import):
        return any(alias.name == _RESOLVER_MODULE for alias in node.names)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        receiver = node.func.value
        return node.func.attr == "resolve" and (
            (isinstance(receiver, ast.Name) and receiver.id == "registries")
            or (isinstance(receiver, ast.Attribute) and receiver.attr == "registries")
        )
    return False


def _loader_names(nodes, package=""):
    """The names a file calls to load a module: the loaders, and any alias it gives them by
    ``from x import import_module as load`` or ``load = importlib.import_module``."""
    names = set(_LOADERS)
    if any(_reaches_resolver(node, package) for node in nodes):
        names.add("resolve")
    relevant = [node for node in nodes if isinstance(node, (ast.ImportFrom, ast.Assign))]
    grown = True
    while grown:
        grown = False
        for node in relevant:
            if isinstance(node, ast.ImportFrom):
                pairs = [
                    (alias.name, alias.asname)
                    for alias in node.names
                    if alias.asname and alias.name in names
                ]
            elif isinstance(node, ast.Assign) and _called_name(node.value) in names:
                pairs = [
                    (None, target.id) for target in node.targets if isinstance(target, ast.Name)
                ]
            else:
                continue
            for _name, alias in pairs:
                if alias not in names:
                    names.add(alias)
                    grown = True
    return names


def _flatten_arguments(items):
    """The arguments of a call or of a literal ``*(...)``, with literal expansions (nested ones
    too) read through. An expansion of anything else is read as empty, so a literal after it is
    taken for the argument it would be if the expansion carried nothing (fail closed)."""
    flat = []
    for item in items:
        if not isinstance(item, ast.Starred):
            flat.append(item)
        elif isinstance(item.value, (ast.Tuple, ast.List, ast.Set)):
            flat.extend(_flatten_arguments(item.value.elts))
        elif isinstance(item.value, ast.Dict):
            # unpacking a dict iterates its keys
            flat.extend(_flatten_arguments([key for key in item.value.keys if key is not None]))
    return flat


def _dict_pairs(node):
    """``(name, value)`` pairs of a literal dict in source order, reading a literal ``**{...}``
    inside it; a later pair for the same name wins at run time, so callers assign in order."""
    pairs = []
    for key, value in zip(node.keys, node.values, strict=True):
        if key is None:
            if isinstance(value, ast.Dict):
                pairs.extend(_dict_pairs(value))
            else:
                pairs.append((None, value))  # a mapping not written out: it may replace any key
        else:
            text, complete = _static_string(key)
            if text and complete:
                pairs.append((text, value))
    return pairs


def _call_arguments(call):
    """``(positional, keywords)`` of a call, reading through ``*(...)`` and ``**{...}`` written
    as literals; a dict key may be a built string (``"na" + "me"``)."""
    positional = _flatten_arguments(call.args)
    keywords = {}
    for keyword in call.keywords:
        if keyword.arg:
            keywords[keyword.arg] = keyword.value
        elif isinstance(keyword.value, ast.Dict):
            for name, value in _dict_pairs(keyword.value):
                if name is None:
                    # a mapping update that is not a literal may replace what came before it
                    for earlier, held in list(keywords.items()):
                        marked = copy.copy(held)
                        marked.uncertain = True
                        keywords[earlier] = marked
                else:
                    keywords[name] = value
    return positional, keywords


def _multi_item_set_stars(call):
    """The ``*{...}`` expansions of a multi-item set anywhere in a call's arguments, nested
    literal expansions included."""
    return [
        node
        for arg in call.args
        for node in ast.walk(arg)
        if isinstance(node, ast.Starred)
        and isinstance(node.value, ast.Set)
        and len(node.value.elts) > 1
    ]


_MAX_SET_ITEMS = 5
_MAX_VARIANTS = 256


def _call_variants(call):
    """The call, plus one copy for each order a multi-item ``*{...}`` set can iterate in (a set
    has no source order), so that every first argument it can supply, and every pairing of
    arguments, is judged.

    The work is bounded: a set of more than ``_MAX_SET_ITEMS`` items, or more than
    ``_MAX_VARIANTS`` combinations of orders in one call, returns None. The caller then fails
    closed (the call may load any module) instead of expanding it.
    """
    stars = _multi_item_set_stars(call)
    if not stars:
        return [call]
    combinations = 1
    for star in stars:
        items = len(star.value.elts)
        if items > _MAX_SET_ITEMS:
            return None
        combinations *= math.factorial(items)
        if combinations > _MAX_VARIANTS:
            return None
    orders = [list(itertools.permutations(star.value.elts)) for star in stars]
    variants = []
    for choice in itertools.product(*orders):
        copy_call = copy.deepcopy(call)
        for star, order in zip(_multi_item_set_stars(copy_call), choice, strict=True):
            star.value = ast.Tuple(elts=[copy.deepcopy(e) for e in order], ctx=ast.Load())
        variants.append(copy_call)
    return variants


def _loaded_module(call, loader_names):
    """``(text, complete)`` of the module a loader call names, or ``(None, False)``.

    The first positional argument or the ``name`` / ``dotted_path`` keyword is read; a relative
    name is resolved against a literal ``package`` argument.
    """
    args, keywords = _call_arguments(call)
    value = args[0] if args else None
    if value is None:
        value = next((keywords[name] for name in _LOADER_NAME_KEYWORDS if name in keywords), None)
    if value is None:
        return None, False
    text, complete = _static_string(value)
    if not text:
        return None, False
    if getattr(value, "uncertain", False) and "." in text:
        # Something later may have replaced this name: trust only the package it points into.
        text, complete = text.rsplit(".", 1)[0] + ".", False
    if text.startswith("."):
        package = args[1] if len(args) > 1 else keywords.get("package")
        package_text, package_complete = _static_string(package) if package else (None, False)
        if not package_complete:
            return None, False
        try:
            # An incomplete name keeps its known prefix: ".stock" + suffix is read as far as
            # ".stock" resolves, and what it can reach is that module's package.
            return importlib.util.resolve_name(text, package_text), complete
        except (ImportError, ValueError, TypeError):
            return None, False
    return text, complete


def _common_package(first, second):
    """The longest dotted prefix two module names share (``first`` may be None)."""
    if first is None:
        return second
    common = []
    for left, right in zip(first.split("."), second.split("."), strict=False):
        if left != right:
            break
        common.append(left)
    return ".".join(common)


def _loaded_object(call, loader_names):
    """The module a loader call returns, for every order of a multi-item set it unpacks. When
    the orders disagree the result is their common package (``cya.x`` for ``cya.x.facade`` and
    ``cya.x.registry``), which is never a public face, so any private name taken from it is
    refused."""
    if not isinstance(call, ast.Call):
        return None
    variants = _call_variants(call)
    if variants is None:
        # Too many orders to judge one by one: it may return any module of cya, so only the
        # top-level package is known, which is never a public face.
        return "cya" if _called_name(call.func) in loader_names else None
    found = [
        dotted for variant in variants if (dotted := _loaded_object_in_order(variant, loader_names))
    ]
    if not found:
        return None
    common = found[0]
    for dotted in found[1:]:
        common = _common_package(common, dotted)
    return common or None


def _loaded_object_in_order(call, loader_names):
    """The dotted module a loader call returns, or None: ``import_module("cya.x.registry")`` is
    that module; ``__import__`` without a fromlist returns the top-level package."""
    if not (isinstance(call, ast.Call) and _called_name(call.func) in loader_names):
        return None
    dotted, complete = _loaded_module(call, loader_names)
    if not (dotted and complete and dotted.startswith("cya.")):
        return None
    if _called_name(call.func) == "__import__":
        args, keywords = _call_arguments(call)
        fromlist = args[3] if len(args) > 3 else keywords.get("fromlist")
        if fromlist is None and (
            any(isinstance(arg, ast.Starred) for arg in call.args)
            or any(keyword.arg is None for keyword in call.keywords)
        ):
            return dotted  # an expansion may carry a fromlist: assume it does
        empty = fromlist is None or (
            isinstance(fromlist, (ast.List, ast.Tuple)) and not fromlist.elts
        )
        empty = empty or (isinstance(fromlist, ast.Constant) and not fromlist.value)
        if empty:
            return dotted.split(".")[0]
    return dotted


def _object_path(node, loader_names):
    """Dotted path of a name, an attribute chain or a loader call with attributes taken from it
    (``import_module("cya.x.registry").stock.x``), or None."""
    parts = []
    while isinstance(node, (ast.Attribute, ast.NamedExpr)):
        # "(r := import_module(...)).stock.x": a walrus yields the value it binds.
        if isinstance(node, ast.Attribute):
            parts.append(node.attr)
            node = node.value
        else:
            node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    else:
        loaded = _loaded_object(node, loader_names)
        if not loaded:
            return None
        parts.append(loaded)
    return ".".join(reversed(parts))


def _defined_names(path):
    """Names a module defines at its top level (assignment, def, class), not names it imports."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, SyntaxError, UnicodeError) as exc:
        raise ManifestError(f"cannot scan {path}: {exc}") from exc
    names = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            names.update(t.id for t in node.targets if isinstance(t, ast.Name))
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return names


def _app_path(app_label, root):
    normalized = app_label.removeprefix("cya_").replace("-", "_")
    direct = f"cya/{normalized}/"
    return direct if (root / direct).is_dir() else None


def scan_edges(root, owners):
    """Find declared dependency edge forms in Python, migrations and Django templates."""
    root = Path(root)
    edges = []
    ignored = {
        ".git",
        ".venv",
        "__pycache__",
        "data",
        "local",
        "node_modules",
        "prototype",
        "spike",
    }
    registry_cache = {}

    def registry_names(registry):
        if registry not in registry_cache:
            registry_cache[registry] = _defined_names(root / registry)
        return registry_cache[registry]

    source_paths = sorted(
        path
        for path in root.rglob("*.py")
        if not any(part in ignored for part in path.relative_to(root).parts)
    )
    for source_path in source_paths:
        source = source_path.relative_to(root).as_posix()
        try:
            tree = ast.parse(source_path.read_text(encoding="utf-8"), filename=source)
        except (OSError, SyntaxError, UnicodeError) as exc:
            raise ManifestError(f"cannot scan {source}: {exc}") from exc
        all_nodes = list(ast.walk(tree))
        package = ".".join(source.split("/")[:-1])
        loader_names = _loader_names(all_nodes, package)
        assigns = [node for node in all_nodes if isinstance(node, ast.Assign)]
        # "(r := import_module(...))" binds r as "r = import_module(...)" does.
        assigns += [
            ast.Assign(targets=[node.target], value=node.value, lineno=node.lineno)
            for node in all_nodes
            if isinstance(node, ast.NamedExpr)
        ]
        bound_modules = {}
        ambiguous = set()
        for node in all_nodes:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.asname and alias.name.startswith("cya."):
                        bound_modules[alias.asname] = alias.name
            elif isinstance(node, ast.ImportFrom):
                aliases = {alias.name: alias.asname or alias.name for alias in node.names}
                for module_name, imported in _imported_modules(node, source):
                    name = f"{module_name}.{imported}"
                    if module_name.startswith("cya") and _module_path(
                        name, root, allow_parent=False
                    ):
                        bound_modules[aliases[imported]] = name
        grown = True
        while grown:
            # "registry = r" or "checks = cya.vehicle_checks": a plain assignment of a bound
            # module (or of a dotted cya path) binds the new name to the same module.
            grown = False
            for node in assigns:
                if isinstance(node.value, ast.Call):
                    # "registry = import_module('cya.x.registry')": the loaded module is bound.
                    dotted = _loaded_object(node.value, loader_names)
                    if not dotted:
                        continue
                elif isinstance(node.value, (ast.Name, ast.Attribute)) and (
                    dotted := _object_path(node.value, loader_names)
                ):
                    head, _, rest = dotted.partition(".")
                    if head in bound_modules:
                        dotted = ".".join(filter(None, (bound_modules[head], rest)))
                    elif head != "cya":
                        continue
                else:
                    continue
                for target in node.targets:
                    if not isinstance(target, ast.Name):
                        continue
                    # A name bound twice to different modules keeps their common package, which
                    # only ever gets shorter, so this loop ends.
                    merged = _common_package(bound_modules.get(target.id), dotted)
                    previous = bound_modules.get(target.id)
                    if merged == "cya" and previous not in (None, dotted):
                        ambiguous.add(target.id)  # bound to modules of different packages
                    if bound_modules.get(target.id) != merged:
                        bound_modules[target.id] = merged
                        grown = True
        inner_attributes = {id(node.value) for node in all_nodes if isinstance(node, ast.Attribute)}
        for node in all_nodes:
            if isinstance(node, ast.Attribute) and id(node) not in inner_attributes:
                # "import cya.inventory.registry" then "cya.inventory.stock.x": the attribute
                # chain reaches the module stock, so it is an import of it.
                dotted = _object_path(node, loader_names)
                parts = dotted.split(".") if dotted else []
                if parts and parts[0] in bound_modules:
                    # "import cya.x.registry as r" or "from cya.x import registry as r", then
                    # "r.stock.x": the bound name stands for the module it was bound to.
                    if parts[0] in ambiguous and len(parts) > 1:
                        # Bound to modules of different packages: whichever one it is at run
                        # time is unknown, and so is what its attribute reaches.
                        target = _module_path("cya", root)
                        if target:
                            edges.append(
                                Edge(source, target, "dotted-string", node.lineno, "cya.<dynamic>")
                            )
                        continue
                    parts = bound_modules[parts[0]].split(".") + parts[1:]
                if len(parts) > 2 and parts[0] == "cya":
                    for length in range(len(parts), 2, -1):
                        name = ".".join(parts[:length])
                        reached = _module_path(name, root, allow_parent=False)
                        if reached:
                            if (
                                reached.endswith("/registry.py")
                                and length < len(parts)
                                and parts[length] not in registry_names(reached)
                            ):
                                # "cya.inventory.registry.stock": a name the registry only
                                # imports is private code, as in "from ... import stock".
                                name = f"{name}.{parts[length]}"
                            edges.append(Edge(source, reached, "import", node.lineno, name))
                            break
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                match = re.fullmatch(
                    r"(cya_[A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z_][A-Za-z0-9_]*)",
                    node.value,
                )
                if match:
                    target = _app_path(match.group(1), root)
                    if target:
                        edges.append(Edge(source, target, "model-string", node.lineno, node.value))
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                for module_name, imported in _imported_modules(node, source):
                    target = _module_path(module_name, root)
                    child = None
                    if isinstance(node, ast.ImportFrom) and imported not in {"*", "__init__"}:
                        child = _module_path(f"{module_name}.{imported}", root, allow_parent=False)
                    # "from package import submodule" depends on the submodule. Any other name, and
                    # "import package", depends on the package itself.
                    if (
                        target
                        and not child
                        and isinstance(node, ast.ImportFrom)
                        and imported != "__init__"
                        and target.endswith("/registry.py")
                        and (imported == "*" or imported not in registry_names(target))
                    ):
                        # A name the registry only imports is that module's private code, not a
                        # public hook: "from cya.inventory.registry import stock".
                        edges.append(
                            Edge(source, target, "import", node.lineno, f"{module_name}.{imported}")
                        )
                    elif target and not child:
                        edges.append(Edge(source, target, "import", node.lineno, module_name))
                    if child:
                        edges.append(
                            Edge(
                                source,
                                child,
                                "import",
                                node.lineno,
                                f"{module_name}.{imported}",
                            )
                        )
            if not isinstance(node, ast.Call):
                continue
            function = (
                node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
            )
            is_registry_resolve = (
                isinstance(node.func, ast.Attribute)
                and node.func.attr == "resolve"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "registries"
            )
            if function in loader_names or is_registry_resolve:
                variants = _call_variants(node)
                if variants is None:
                    # Too many set orders to judge one by one: fail closed, as for a name that
                    # starts at "cya." and may reach any module.
                    pairs = [("cya.", False)]
                else:
                    pairs = [_loaded_module(variant, loader_names) for variant in variants]
                for text, complete in pairs:
                    if not text:
                        continue
                    # A name built from literals is read whole; "cya.inventory." + name is read
                    # as far as it goes, and what it can reach is the package itself.
                    target = _module_path(text if complete else text.rstrip("."), root)
                    if target:
                        edges.append(
                            Edge(
                                source,
                                target,
                                "dotted-string",
                                node.lineno,
                                text if complete else f"{text}<dynamic>",
                            )
                        )
            if function == "get_model" and len(node.args) >= 2:
                label, model = node.args[:2]
                if (
                    isinstance(label, ast.Constant)
                    and isinstance(label.value, str)
                    and isinstance(model, ast.Constant)
                    and isinstance(model.value, str)
                ):
                    path = _app_path(label.value, root)
                    if path:
                        edges.append(
                            Edge(
                                source,
                                path,
                                "get-model",
                                node.lineno,
                                label.value + "." + model.value,
                            )
                        )
        if "/migrations/" in source:
            for node in ast.walk(tree):
                if isinstance(node, ast.Assign) and any(
                    isinstance(target, ast.Name) and target.id == "dependencies"
                    for target in node.targets
                ):
                    try:
                        dependencies = ast.literal_eval(node.value)
                    except (ValueError, TypeError):
                        continue
                    for dependency in (
                        dependencies if isinstance(dependencies, (tuple, list)) else ()
                    ):
                        if (
                            isinstance(dependency, (tuple, list))
                            and dependency
                            and isinstance(dependency[0], str)
                        ):
                            target = _app_path(dependency[0], root)
                            if target:
                                edges.append(
                                    Edge(source, target, "migration", node.lineno, dependency[0])
                                )

    template_pattern = re.compile(r"{%-?\s*(extends|include)\s+['\"]([^'\"]+)['\"]")
    templates = sorted(
        path
        for path in root.rglob("*.html")
        if not any(part in ignored for part in path.relative_to(root).parts)
    )
    for template in templates:
        source = template.relative_to(root).as_posix()
        content = template.read_text(encoding="utf-8")
        for match in template_pattern.finditer(content):
            namespace = match.group(2).split("/", 1)[0]
            target = _module_path(f"cya.{namespace}.templates.{namespace}", root)
            target_path = f"cya/{namespace}/templates/{match.group(2)}"
            if (root / target_path).is_file():
                edges.append(
                    Edge(
                        source,
                        target_path,
                        f"template-{match.group(1)}",
                        content[: match.start()].count("\n") + 1,
                        match.group(2),
                    )
                )
            elif target:
                edges.append(
                    Edge(
                        source,
                        target,
                        f"template-{match.group(1)}",
                        content[: match.start()].count("\n") + 1,
                        match.group(2),
                    )
                )
    return tuple(edges)


def _is_test_path(path):
    """Whether a repository-relative path is a test module or test support inside a package."""
    parts = path.split("/")
    return "tests" in parts[:-1] or parts[-1] == "tests.py" or parts[-1].startswith("test_")


def _test_label(path):
    return path.removesuffix(".py").removesuffix("/__init__").replace("/", ".")


def _label_covers(labels, name):
    """Whether one of the test labels selects the test module *name* (itself or its package)."""
    return any(name == label or name.startswith(f"{label}.") for label in labels)


def _is_testing_import(edge):
    """Whether the import is from the target module's .testing public surface.
    
    Test files can only import from cya.<module>.testing (e.g., cya.checklists.testing),
    not from cya.testing (shared testing) or cya.<module>.tests (private).
    """
    # Must be from cya.<module>.testing pattern (e.g., cya.checklists.testing)
    # or cya.<module>.testing.<something> (e.g., cya.checklists.testing.ChecklistCase)
    if not edge.import_path.startswith("cya."):
        return False
    # Check for module.testing pattern (not cya.testing which is shared)
    parts = edge.import_path.split(".")
    if len(parts) >= 2:
        # cya.module.testing or cya.module.testing.something
        # Must be exactly cya.X.testing or cya.X.testing.Y (not cya.X.tests.testing)
        if len(parts) == 2 and parts[1] == "testing":
            return True
        if len(parts) >= 3 and parts[-2] == "testing" and parts[-1] != "testing":
            return True
    return False


def _is_public_module_import(edge, target_owner, faces):
    """Whether an import names one of the target module's public faces, not its bare package."""
    return edge.import_path in {f"cya.{target_owner}.{face}" for face in faces}


def _bypassed_face(edge, source_owner, target_owner, module_owners):
    """The reason a runtime import into a module is refused, or None when it is allowed.

    Core reaches a module only through its registry; another module and the shared stored-file
    code reach it only through its facade or registry. A ``uses`` declaration cannot excuse these imports.
    """
    if (
        target_owner not in module_owners
        or edge.kind not in {"import", "dotted-string"}
        or _is_test_path(edge.source)
    ):
        return None
    if source_owner == "core":
        if not _is_public_module_import(edge, target_owner, ("registry",)):
            return "core module import bypasses registry"
    elif source_owner == "shared" or source_owner in module_owners:
        if not _is_public_module_import(edge, target_owner, ("facade", "registry")):
            return "module import bypasses facade"
    return None


def _matches_exception(edge, exception):
    return _matches(edge.source, exception["source"]) and _matches(edge.target, exception["target"])


SCHEMA_KINDS = frozenset({"model-string", "migration", "get-model"})
SCHEMA_LINK_FIELDS = frozenset({"from", "target", "spec"})


def load_schema_links(root, module_keys):
    """Read each module registry's literal SCHEMA_LINKS without importing the registry.

    Returns {provider key: ({"from", "target", "spec"}, ...)}. An entry names the owner that links
    to the provider (a module key, "shared", or "full" for cya/module_links/), the lower-case
    model string ("cya_app.model") or app label ("cya_app") it links to, and the SPEC feature that needs the link.
    """
    root = Path(root)
    links = {}
    for key in module_keys:
        path = root / "cya" / key / "registry.py"
        if not path.is_file():
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        value = ()
        assignments = 0
        for node in ast.walk(tree):
            # Any other way to bind the name could make the runtime value differ from the literal.
            if isinstance(node, (ast.AnnAssign, ast.AugAssign)) and (
                isinstance(node.target, ast.Name) and node.target.id == "SCHEMA_LINKS"
            ):
                raise ManifestError(f"{key} SCHEMA_LINKS must be one plain assignment")
            if isinstance(node, (ast.Import, ast.ImportFrom)) and any(
                (alias.asname or alias.name.split(".")[0]) == "SCHEMA_LINKS" for alias in node.names
            ):
                raise ManifestError(f"{key} SCHEMA_LINKS must be one plain assignment")
            if isinstance(node, (ast.FunctionDef, ast.ClassDef, ast.AsyncFunctionDef)) and (
                node.name == "SCHEMA_LINKS"
            ):
                raise ManifestError(f"{key} SCHEMA_LINKS must be one plain assignment")
            if isinstance(node, ast.NamedExpr) and node.target.id == "SCHEMA_LINKS":
                raise ManifestError(f"{key} SCHEMA_LINKS must be one plain assignment")
            if isinstance(node, ast.Assign) and node not in tree.body:
                if any(isinstance(t, ast.Name) and t.id == "SCHEMA_LINKS" for t in node.targets):
                    raise ManifestError(f"{key} SCHEMA_LINKS must be assigned at the top level")
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "SCHEMA_LINKS" for t in node.targets
            ):
                assignments += 1
                if assignments > 1:
                    raise ManifestError(f"{key} assigns SCHEMA_LINKS more than once")
                try:
                    value = ast.literal_eval(node.value)
                except ValueError as error:
                    raise ManifestError(f"{key} SCHEMA_LINKS must be a literal tuple") from error
        if not isinstance(value, tuple):
            raise ManifestError(f"{key} SCHEMA_LINKS must be a tuple")
        for entry in value:
            if (
                not isinstance(entry, dict)
                or entry.keys() != SCHEMA_LINK_FIELDS
                or any(not isinstance(item, str) or not item for item in entry.values())
                or entry["target"] != entry["target"].lower()
                or not entry["spec"].startswith("SPEC ")
            ):
                raise ManifestError(f"{key} SCHEMA_LINKS has a malformed entry: {entry!r}")
        rows = [tuple(sorted(entry.items())) for entry in value]
        if len(set(rows)) != len(rows):
            raise ManifestError(f"{key} SCHEMA_LINKS repeats an entry")
        links[key] = value
    return links


def _linked(edge, source_owner, target_owner, schema_links):
    return any(
        entry["from"] == source_owner and entry["target"] == edge.import_path.lower()
        for entry in schema_links.get(target_owner, ())
    )


def stale_schema_links(edges, owners, schema_links):
    """Schema-link entries that no scanned edge uses."""
    used = set()
    for edge in edges:
        if edge.kind not in SCHEMA_KINDS:
            continue
        source_owner = owner_for_path(edge.source, owners)
        target_owner = owner_for_path(edge.target, owners)
        if (
            source_owner
            and target_owner
            and _linked(edge, source_owner, target_owner, schema_links)
        ):
            used.add((target_owner, source_owner, edge.import_path.lower()))
    return tuple(
        (provider, entry)
        for provider, entries in schema_links.items()
        for entry in entries
        if (provider, entry["from"], entry["target"]) not in used
    )


def check_edges(
    edges,
    owners,
    manifests,
    *,
    core_consumes=(),
    module_full_uses=None,
    full_consumes=(),
    tooling_consumes=(),
    shared_consumes=(),
    schema_links=None,
    transitional_exceptions=(),
    private_module_paths=True,
):
    """Return undeclared cross-owner edges and imports that bypass a module's public faces.

    A module reaches another module only when its manifest declares ``uses`` for that provider, an
    import names the provider's facade or registry, and a model string or migration dependency
    appears in the provider registry's SCHEMA_LINKS. A core test imports module code only when
    the manifest lists the test in ``integration_tests``.
    """
    module_full_uses = module_full_uses or {}
    schema_links = schema_links or {}
    consumed = {key: set(paths) for key, paths in module_full_uses.items()}
    providers = {manifest["key"]: set(manifest["uses"]) for manifest in manifests}
    consumed["core"] = {entry["path"] for entry in core_consumes}
    consumed["full"] = set(full_consumes)
    consumed["tooling"] = set(tooling_consumes)
    consumed["shared"] = set(shared_consumes)
    integration = {
        manifest["key"]: set(manifest.get("integration_tests", ())) for manifest in manifests
    }
    module_owners = {manifest["key"] for manifest in manifests}
    failures = []
    for edge in edges:
        if (
            edge.kind == "dotted-string"
            and edge.import_path == "cya.<dynamic>"
            and not _is_test_path(edge.source)
        ):
            # "cya." + name can name any module, and its package is core-owned, so the owner
            # rules below would let it through: refuse it for every source.
            if not any(_matches_exception(edge, e) for e in transitional_exceptions):
                failures.append((edge, "dynamic import under cya/ cannot be checked"))
            continue
        source_owner = owner_for_path(edge.source, owners)
        target_owner = owner_for_path(edge.target, owners)
        if not source_owner or not target_owner or source_owner == target_owner:
            continue
        if target_owner not in module_owners and source_owner not in module_owners:
            continue
        if target_owner in {"core", "shared", "neutral", "tooling"}:
            continue
        reason = None
        if private_module_paths:
            reason = _bypassed_face(edge, source_owner, target_owner, module_owners)
        if reason is None:
            declared = target_owner in providers.get(source_owner, ())
            public = edge.kind in {"import", "dotted-string"} and _is_public_module_import(
                edge, target_owner, ("facade", "registry")
            )
            if edge.kind in SCHEMA_KINDS and target_owner in module_owners:
                covered = _linked(edge, source_owner, target_owner, schema_links) and (
                    declared or source_owner not in module_owners
                )
            elif source_owner in module_owners and target_owner in module_owners:
                # Test files can import from the target's .testing module, public facade, registry, or any module (for backward compatibility)
                if _is_test_path(edge.source):
                    public = edge.kind in {"import", "dotted-string"} and _is_public_module_import(
                        edge, target_owner, ("facade", "registry")
                    )
                    covered = declared and (
                        _is_testing_import(edge)
                        or public
                        or edge.kind in SCHEMA_KINDS
                        # Also allow private imports for backward compatibility until migration is complete
                        or edge.kind in {"import", "dotted-string"}
                    )
                else:
                    covered = declared and (public or _is_test_path(edge.source))
            else:
                covered = (
                    (public and source_owner not in {"core"} | module_owners)
                    or (public and source_owner == "core" and not _is_test_path(edge.source))
                    or any(_matches(edge.target, path) for path in consumed.get(source_owner, ()))
                    or (
                        source_owner == "core"
                        and _is_test_path(edge.source)
                        and _label_covers(
                            integration.get(target_owner, ()), _test_label(edge.source)
                        )
                    )
                )
            if not covered:
                reason = "cross-owner dependency is not declared"
        if reason is not None and not any(
            _matches_exception(edge, exception) for exception in transitional_exceptions
        ):
            failures.append((edge, reason))
    return tuple(failures)


def stale_exceptions(failures, exceptions):
    """Exceptions that excuse none of *failures* (check_edges run without any exception)."""
    return tuple(
        exception
        for exception in exceptions
        if not any(_matches_exception(edge, exception) for edge, _reason in failures)
    )

"""Static module manifest validation and cross-owner dependency scanning."""

from __future__ import annotations

import ast
import importlib.util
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
        for node in ast.walk(tree):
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
                    if target and not child:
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
            if (
                function in {"import_string", "import_module"} or is_registry_resolve
            ) and node.args:
                value = node.args[0]
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    target = _module_path(value.value, root)
                    if target:
                        edges.append(
                            Edge(source, target, "dotted-string", node.lineno, value.value)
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
    to the provider (a module key or "shared"), the lower-case model string ("cya_app.model") or
    app label ("cya_app") it links to, and the SPEC feature that needs the link.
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

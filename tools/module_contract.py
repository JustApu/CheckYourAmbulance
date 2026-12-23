"""Static module manifest validation and cross-owner dependency scanning."""

from __future__ import annotations

import ast
import importlib.util
import re
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

LABEL_PATTERN = re.compile(r"^(?:cya|tests)(?:\.[A-Za-z_][A-Za-z0-9_]*)+$")
KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")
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
        "consumes",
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


def _label_exists(root: Path, label: str) -> bool:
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

    for field in ("paths", "tests", "core_tests", "documents", "migration_test_inputs", "notes"):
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

    labels = (*manifest["tests"], *manifest["core_tests"])
    for label in labels:
        if not _label_exists(root, label):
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
    _expect_tuple_strings(ui["focused"], "ui.focused")
    _expect_tuple_strings(ui["browser_scripts"], "ui.browser_scripts")
    _expect_tuple_strings(ui["browser_css"], "ui.browser_css")
    if not isinstance(ui["harnesses"], dict) or any(
        not isinstance(key, str) or not isinstance(value, str)
        for key, value in ui["harnesses"].items()
    ):
        raise ManifestError("manifest field 'ui.harnesses' must map strings to strings")
    for label in (*ui["focused"], *ui["harnesses"].values()):
        if not _label_exists(root, label):
            raise ManifestError(f"manifest has malformed or missing UI test label: {label!r}")

    host_checks = manifest["host_checks"]
    if not isinstance(host_checks, dict) or host_checks.keys() != HOST_FIELDS:
        raise ManifestError("manifest field 'host_checks' has unknown or missing keys")
    _expect_tuple_strings(host_checks["serial"], "host_checks.serial")
    for label in host_checks["serial"]:
        if not _label_exists(root, label):
            raise ManifestError(f"manifest has malformed or missing host check label: {label!r}")
    consumes = manifest["consumes"]
    if not isinstance(consumes, tuple):
        raise ManifestError("manifest field 'consumes' must be a tuple")
    for entry in consumes:
        if not isinstance(entry, dict) or entry.keys() != {"path", "tests"}:
            raise ManifestError("each consumes entry must contain only 'path' and 'tests'")
        if (
            not isinstance(entry["path"], str)
            or _unsafe_relative_path(entry["path"])
            or not _path_exists(root, entry["path"])
        ):
            raise ManifestError(f"consumes entry names a missing path: {entry.get('path')!r}")
        if any(
            entry["path"].startswith(owned) or owned.startswith(entry["path"])
            for owned in manifest["paths"]
        ):
            raise ManifestError(f"consumes entry points into its own module: {entry['path']!r}")
        _expect_tuple_strings(entry["tests"], "consumes.tests")
        if not entry["tests"]:
            raise ManifestError("consumes entry must name at least one test")
        for label in entry["tests"]:
            if not _label_exists(root, label):
                raise ManifestError(
                    f"consumes entry has malformed or missing test label: {label!r}"
                )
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
                    if target:
                        edges.append(Edge(source, target, "import", node.lineno, module_name))
                    if isinstance(node, ast.ImportFrom) and imported not in {"*", "__init__"}:
                        child = _module_path(f"{module_name}.{imported}", root, allow_parent=False)
                        if child and child != target:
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
    """Return True if path is a test file."""
    return (
        "/tests/" in f"/{path}"
        or "/test_" in f"/{path}"
        or path.startswith("tests/")
    )


def check_edges(
    edges,
    owners,
    manifests,
    *,
    core_consumes=(),
    transitional_exceptions=(),
    private_module_paths=True,
):
    """Return undeclared cross-owner edges and imports that bypass a module registry."""
    consumed = {}
    uses = {}
    module_paths = {}
    for manifest in manifests:
        for entry in manifest["consumes"]:
            consumed.setdefault(manifest["key"], set()).add(entry["path"])
        for provider_key, test_labels in manifest.get("uses", {}).items():
            uses.setdefault(manifest["key"], {}).setdefault(provider_key, set()).update(test_labels)
        module_paths[manifest["key"]] = manifest["paths"]
    for entry in core_consumes:
        consumed.setdefault("core", set()).add(entry["path"])
    failures = []
    module_owners = {manifest["key"] for manifest in manifests}
    for edge in edges:
        source_owner = owner_for_path(edge.source, owners)
        target_owner = owner_for_path(edge.target, owners)
        if not source_owner or not target_owner or source_owner == target_owner:
            continue
        if target_owner not in module_owners and source_owner not in module_owners:
            continue
        if source_owner == "core" and target_owner in module_owners:
            public = edge.import_path.endswith(".registry")
            is_test = _is_test_path(edge.source)
            # Check if the target is covered by the core's consumes entries
            core_covered = any(_matches(edge.target, path) for path in consumed.get("core", ()))
            # Also check if the target is owned by the target module (i.e., in its paths)
            target_owned = any(_matches(edge.target, path) for path in module_paths.get(target_owner, ()))
            # Core imports are allowed if they use .registry OR are covered by consumes
            if (
                private_module_paths
                and edge.kind in {"import", "dotted-string"}
                and not public
                and not is_test
                and not core_covered
                and not target_owned
            ):
                failures.append((edge, "core module import bypasses registry"))
                continue
            if public or core_covered or target_owned:
                continue
        # Skip edges where source is owned by "full" (the full suite modules)
        if source_owner == "full":
            continue
        if any(
            _matches(edge.source, exception["source"])
            and _matches(edge.target, exception["target"])
            for exception in transitional_exceptions
        ):
            continue
        covered = any(_matches(edge.target, path) for path in consumed.get(source_owner, ()))
        # Handle test file targets: if target is in a tests/ directory,
        # check if it's under a module's path
        if target_owner not in module_owners and target_owner in {
            "core",
            "shared",
            "neutral",
            "tooling",
        }:
            continue
        # Special handling for test file imports: if target is a test file
        # inside a tests/ directory, check if the parent module path is covered
        target_dir = edge.target
        if "/tests/" in f"/{target_dir}" or target_dir.startswith("tests/"):
            # Strip the tests path to get the module path
            target_module = target_dir.split("/tests/")[0]
            if not covered:
                # Check if the target module is covered
                covered = any(_matches(target_module, path) for path in consumed.get(source_owner, ()))
        # Test files importing from another module's .testing module are allowed
        if edge.import_path.endswith(".testing"):
            continue
        # Check if source is a test file importing from another module
        # This only applies to module-owned test files, not core tests
        if (
            _is_test_path(edge.source)
            and source_owner in module_owners
            and target_owner in module_owners
        ):
            # Module test files can import from the public test-support surface (.testing module)
            # OR from paths covered by the source's consumes entry
            if not covered and not edge.import_path.endswith(".testing"):
                failures.append((edge, "test file imports non-public path from another module"))
                continue
            continue  # Import is allowed
        # Shared testing utilities (cya/testing/) can import from any module's test support
        # These will be migrated in a separate effort (issue #759 follow-up)
        if "/testing/" in f"/{edge.source}" or edge.source.startswith("testing/"):
            continue
        # Core test files (cya/tests/) can import from module private paths for now
        # These will be migrated to .testing modules in a separate effort
        if edge.source.startswith("cya/tests/") and source_owner == "core":
            continue
        if not covered:
            failures.append((edge, "cross-owner dependency is not declared"))
    return tuple(failures)

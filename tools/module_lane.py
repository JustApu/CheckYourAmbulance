#!/usr/bin/env python3
"""Print the manage.py test labels of one module lane (issue #725).

The lane's labels come from its manifest (cya/<key>/manifest.py) through the same loader that
tools/ci_lanes.py uses, so a local run covers exactly what CI runs for a change that touches only
that module. ``core`` prints the core lane, the test packages core owns.

Usage:
    local/venv/bin/python manage.py test $(python3 tools/module_lane.py --labels inventory) \\
        --exclude-tag migration_rollback

The command prints validated test labels only, separated by spaces, and exits 2 for an unknown
key and 1 for an invalid module contract.
"""

import argparse
import sys

if __package__:
    from . import ci_lanes
    from .module_ownership import CORE_LANE
else:  # Executed directly as ``python tools/module_lane.py``.
    import ci_lanes
    from module_ownership import CORE_LANE


def labels_for(key, root=None):
    """The labels of a module lane, or of the core lane for ``core``."""
    root = root or ci_lanes.ROOT
    contract, error = ci_lanes.load_contract(root)
    if error is not None:
        raise error
    if key == "core":
        labels = CORE_LANE
    elif key in contract.modules:
        # Exactly what CI runs for a change inside the module: its lane, plus the tests every
        # other module declares in ``uses`` for it.
        labels = list(contract.lane_labels(key))
        for other, manifest in contract.modules.items():
            if other != key:
                labels.extend(manifest["uses"].get(key, ()))
        labels = tuple(dict.fromkeys(labels))
    else:
        raise KeyError(key)
    for label in labels:
        if not ci_lanes.valid_label(label, root):
            raise ValueError("a lane label failed validation")
    return tuple(labels)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--labels", required=True, metavar="KEY", help="a module key or core")
    args = parser.parse_args(argv)
    try:
        labels = labels_for(args.labels)
    except KeyError:
        print("unknown lane; use a module key from cya/<key>/manifest.py or core", file=sys.stderr)
        return 2
    except (ci_lanes.ManifestError, ValueError, OSError) as error:
        print(f"module contract invalid ({type(error).__name__})", file=sys.stderr)
        return 1
    print(" ".join(labels))
    return 0


if __name__ == "__main__":
    sys.exit(main())

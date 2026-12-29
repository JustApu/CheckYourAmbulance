"""Django test runner that keeps the whole test run offline, in every process."""

import unittest

from django.test import TestCase
from django.test.runner import DiscoverRunner, ParallelTestSuite
from django.test.utils import iter_test_cases

from cya.testing.agency import install_test_selection
from cya.testing.network import NetworkGuard, guard_active
from cya.testing.sharding import parse_shard, select


def _is_skipped_module(test):
    """Whether this is discovery's stand-in for a module that raised SkipTest when imported."""
    return type(test).__module__ == "unittest.loader" and type(test).__name__ == "ModuleSkipped"


def install_worker_guard():
    """Make sure the network guard is active in this process; raise if it cannot be.

    A parallel worker started by fork inherits the main process's guard. One started by
    forkserver (Python 3.14's default on Linux) or spawn (macOS) imports everything afresh and
    would otherwise run its tests unguarded (issue #53).
    """
    if not guard_active():
        NetworkGuard().install()
    if not guard_active():
        raise RuntimeError("the test network guard is not active in this worker")


def _init_guarded_worker(counter, *args, **kwargs):
    install_worker_guard()
    install_test_selection()
    ParallelTestSuite.init_worker(counter, *args, **kwargs)


UNDOES_MIGRATIONS = "migration_rollback"  # the tag of the test classes that do


def longest_first(subsuites):
    """The test classes in the order they start, with those that undo migrations early.

    They take minutes each. Started where they are found, one can be the last, and then it runs
    alone while the other workers are idle (issue #838). Django's order stays otherwise: the
    TestCase classes come first, because the others empty the tables.
    """

    def place(subsuite):
        tests = list(subsuite)
        if all(isinstance(test, TestCase) for test in tests):
            return 0
        return 1 if any(UNDOES_MIGRATIONS in getattr(test, "tags", ()) for test in tests) else 2

    return sorted(subsuites, key=place)


class OfflineParallelTestSuite(ParallelTestSuite):
    """Each worker installs the guard before Django sets it up, whatever the start method.

    Django's worker initializer runs in every worker; if it raises, Django stops the run, so a
    worker that cannot install the guard never runs a test.
    """

    init_worker = _init_guarded_worker

    def __init__(self, subsuites, *args, **kwargs):
        super().__init__(longest_first(subsuites), *args, **kwargs)


class OfflineTestRunner(DiscoverRunner):
    """DiscoverRunner with the network guard installed for the entire run.

    `--shard K/N` runs only the test classes in shard K of N (cya.testing.sharding; issue #158).
    """

    parallel_test_suite = OfflineParallelTestSuite

    def __init__(self, *args, shard=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.shard = shard
        self._loaded = self._selected = 0

    @classmethod
    def add_arguments(cls, parser):
        super().add_arguments(parser)
        parser.add_argument(
            "--shard",
            type=parse_shard,
            metavar="K/N",
            help="Run only the test classes in shard K of N (split by a stable class hash).",
        )

    def load_tests_for_label(self, label, discover_kwargs):
        try:
            tests = super().load_tests_for_label(label, discover_kwargs)
        except unittest.SkipTest as skip:
            # A label that names a skipped module raises; discovery adds a stand-in instead.
            self.log(f"Skipped {label}: {skip}")
            return self.test_suite()
        if tests is None:
            return tests
        found = list(iter_test_cases(tests))
        loaded = [test for test in found if not _is_skipped_module(test)]
        # The stand-ins' class is made at run time, so a parallel run cannot pickle it (#720).
        for test in found:
            if _is_skipped_module(test):
                self.log(f"Skipped {test.id().removeprefix('unittest.loader.ModuleSkipped.')}")
        if self.shard is None:
            return tests if len(loaded) == len(found) else self.test_suite(loaded)
        selected = select(loaded, *self.shard)
        self._loaded += len(loaded)
        self._selected += len(selected)
        return self.test_suite(selected)

    def build_suite(self, test_labels=None, **kwargs):
        self._loaded = self._selected = 0
        suite = super().build_suite(test_labels, **kwargs)
        if self.shard is not None:
            index, count = self.shard
            self.log(
                f"Shard {index}/{count}: {self._selected} of {self._loaded} loaded test(s), "
                "before tag filtering."
            )
            # A shard of a non-empty suite that selects nothing means a broken split, not a
            # pass: stop rather than report "Ran 0 tests" as success.
            if self._loaded and not self._selected:
                raise RuntimeError(f"shard {index}/{count} selected none of {self._loaded} tests")
        return suite

    def setup_test_environment(self, **kwargs):
        super().setup_test_environment(**kwargs)
        # The existing tests run with the test agency selected; its database is "default"
        # (cya.testing.agency, issue #363).
        install_test_selection()
        self._network_guard = NetworkGuard()
        self._network_guard.install()

    def teardown_test_environment(self, **kwargs):
        self._network_guard.uninstall()
        super().teardown_test_environment(**kwargs)

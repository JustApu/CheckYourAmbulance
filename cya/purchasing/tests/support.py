"""An agency that has Purchasing alone, for the module's tests."""

from cya.core.audit_commands import CommandRefused
from cya.core.models import CommandReceipt
from cya.purchasing import lists
from cya.purchasing.lists import ValueText
from cya.routing.modules import PURCHASING, test_agency_modules
from cya.testing.agency_case import AgencyCase, InventoryAuditCleanup

ADDRESS = "Synthetic Station 2\n12 Example Road"


class PurchasingCase(InventoryAuditCleanup, AgencyCase):
    modules = frozenset({PURCHASING})

    def setUp(self):
        super().setUp()
        self.organization_id = str(self.org.pk)
        self.enterContext(test_agency_modules(self.modules))
        self.enterContext(test_agency_modules(self.modules, agency_id=self.organization_id))

    def having(self, *modules):
        """The agency with exactly these modules, for a ``with`` block."""
        return _Modules(modules, self.organization_id)

    def do(self, command, *, actor=None, **values):
        return command(**values, **self.context(actor)).body

    def add(self, kind, name, parent=None, **text):
        if kind == "LOCATION":
            text.setdefault("address", ADDRESS)
        text = ValueText(name, parent, **text)
        return self.do(lists.create_value, kind=kind, text=text)["value_id"]

    def values(self, kind=None):
        return lists.current_values(self.organization_id, kind)

    def change(self, value_id, revision=None, **text):
        now = self.values()[value_id]
        said = {**vars(now.text), **text}
        return self.do(
            lists.change_value,
            value_id=value_id,
            expected_revision=revision or now.revision,
            text=ValueText(**said),
        )

    def retire(self, value_id, revision=None):
        revision = revision or self.values()[value_id].revision
        return self.do(lists.retire_value, value_id=value_id, expected_revision=revision)

    def restore(self, value_id):
        revision = self.values()[value_id].revision
        return self.do(lists.restore_value, value_id=value_id, expected_revision=revision)

    def refused(self, code, call, *args, **values):
        """The refusal of ``call``, which wrote nothing."""
        before = CommandReceipt.objects.count()
        with self.assertRaises(CommandRefused) as caught:
            call(*args, **values)
        self.assertEqual(caught.exception.reason_code, code)
        self.assertEqual(CommandReceipt.objects.count(), before)
        return caught.exception


class _Modules:
    def __init__(self, modules, agency_id):
        self.contexts = [
            test_agency_modules(modules),
            test_agency_modules(modules, agency_id=agency_id),
        ]

    def __enter__(self):
        for context in self.contexts:
            context.__enter__()

    def __exit__(self, *error):
        for context in reversed(self.contexts):
            context.__exit__(*error)

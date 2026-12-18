"""Property issuance policies, eligibility groups, templates, size preferences and compliance
(SPEC 10.13 PROP-13, 10.5 IAZ-2, 10.11 RPL-3; issue #618)."""

import datetime
import importlib

from django.db import DatabaseError, connection
from django.test import RequestFactory
from django.urls import reverse

from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.core.models import AuditEvent
from cya.inventory import entitlements
from cya.inventory.entitlement_views import (
    eligibility_groups,
    entitlements_overview,
    issuance_templates,
    size_preferences,
)
from cya.inventory.models import (
    CatalogItem,
    CatalogVariant,
    EligibilityGroup,
    EligibilityGroupEvent,
    EligibilityGroupMember,
    IssuanceException,
    IssuanceTemplateLine,
    Recipient,
    SizePreference,
)
from cya.inventory.tests.test_property_incidents import IncidentCase
from cya.routing.modules import INVENTORY, test_agency_modules

RULES = "cya.inventory.migrations.0068_property_issuance_policy_rules"


class EntitlementCase(IncidentCase):
    def setUp(self):
        super().setUp()
        self.uniform_item = CatalogItem.objects.create(
            organization=self.org,
            internal_id="UNI-SHIRT",
            name="Duty Shirt",
            base_unit="each",
            kind="INVENTORY",
            tracking_mode="RETURNABLE_QUANTITY",
            lot_policy="NOT_TRACKED",
            expiry_policy="NOT_TRACKED",
        )
        self.variant_m = CatalogVariant.objects.create(
            organization=self.org,
            item=self.uniform_item,
            internal_id="UNI-SHIRT-M",
            attributes={"size": "M"},
            active=True,
        )
        self.variant_l = CatalogVariant.objects.create(
            organization=self.org,
            item=self.uniform_item,
            internal_id="UNI-SHIRT-L",
            attributes={"size": "L"},
            active=True,
        )
        self.linked_recipient = Recipient.objects.create(
            organization=self.org,
            kind="PERSON",
            external=False,
            user=self.crew,
            name="Crew Member One",
            name_key="crew member one",
            active=True,
        )
        self.other_recipient = Recipient.objects.create(
            organization=self.org,
            kind="PERSON",
            external=False,
            name="Other Person",
            name_key="other person",
            active=True,
        )

    def _request(self, path="/", *, user=None, method="get", data=None):
        factory = RequestFactory()
        fn = getattr(factory, method)
        req = fn(path, data or {})
        req.cya_user = user or self.admin
        return req


class EligibilityGroupAndTemplateTests(EntitlementCase):
    def test_eligibility_group_lifecycle_and_membership(self):
        res = self.invoke(
            entitlements.create_group,
            self.admin,
            values={"name": "Paramedics", "description": "ALS crew"},
        )
        group_id = res.body["group_id"]
        group = EligibilityGroup.objects.get(pk=group_id)
        self.assertTrue(group.active)
        self.assertEqual(group.revision, 1)
        self.assertEqual(
            EligibilityGroupEvent.objects.filter(group=group, event_type="CREATED").count(), 1
        )
        self.assertTrue(
            AuditEvent.objects.filter(
                organization=self.org, target_type="ELIGIBILITY_GROUP", target_id=group.pk
            ).exists()
        )

        # Duplicate name refused
        with self.assertRaises(CommandRefused) as err:
            self.invoke(
                entitlements.create_group,
                self.admin,
                values={"name": "paramedics", "description": ""},
            )
        self.assertEqual(err.exception.reason_code, "GROUP_NAME_EXISTS")

        # Update + stale revision refused
        self.invoke(
            entitlements.update_group,
            self.admin,
            group_id=group_id,
            revision=1,
            values={"name": "ALS Paramedics", "description": "Updated"},
        )
        with self.assertRaises(CommandRefused) as stale:
            self.invoke(
                entitlements.update_group,
                self.admin,
                group_id=group_id,
                revision=1,
                values={"name": "Again", "description": ""},
            )
        self.assertEqual(stale.exception.reason_code, "STALE_REVISION")

        # Add and remove member
        self.invoke(
            entitlements.add_group_member,
            self.admin,
            group_id=group_id,
            recipient_id=str(self.linked_recipient.pk),
        )
        member = EligibilityGroupMember.objects.get(group=group, recipient=self.linked_recipient)
        self.assertTrue(member.active)

        self.invoke(
            entitlements.remove_group_member,
            self.admin,
            group_id=group_id,
            recipient_id=str(self.linked_recipient.pk),
        )
        member.refresh_from_db()
        self.assertFalse(member.active)

        # Non-settings user denied
        with self.assertRaises(CommandDenied):
            self.invoke(
                entitlements.create_group,
                self.crew,
                values={"name": "Blocked", "description": ""},
            )

    def test_issuance_template_and_lines(self):
        group_id = self.invoke(
            entitlements.create_group,
            self.admin,
            values={"name": "EMT", "description": ""},
        ).body["group_id"]
        tpl_id = self.invoke(
            entitlements.create_template,
            self.admin,
            values={"name": "New EMT Kit", "description": "", "eligibility_group_id": group_id},
        ).body["template_id"]
        line_id = self.invoke(
            entitlements.add_template_line,
            self.admin,
            template_id=tpl_id,
            values={
                "item_id": str(self.uniform_item.pk),
                "required": True,
                "quantity_limit": 3,
                "replacement_interval_days": 365,
                "return_policy": "DAYS",
                "return_policy_days": 180,
                "notes": "Standard issue",
            },
        ).body["line_id"]
        line = IssuanceTemplateLine.objects.get(pk=line_id)
        self.assertEqual(line.quantity_limit, 3)
        self.assertEqual(line.return_policy, "DAYS")
        self.assertEqual(line.return_policy_days, 180)

        # Invalid return_policy_days when policy is INHERIT
        with self.assertRaises(CommandRefused) as err:
            self.invoke(
                entitlements.add_template_line,
                self.admin,
                template_id=tpl_id,
                values={
                    "item_id": str(self.uniform_item.pk),
                    "required": True,
                    "quantity_limit": 1,
                    "return_policy": "INHERIT",
                    "return_policy_days": 30,
                },
            )
        self.assertEqual(err.exception.reason_code, "INVALID_RETURN_POLICY_DAYS")


class SizePreferenceAndEvaluationTests(EntitlementCase):
    def test_size_preference_visibility_and_variant_suggestion(self):
        # Crew user can set their own size preference
        self.invoke(
            entitlements.set_size_preference,
            self.crew,
            recipient_id=str(self.linked_recipient.pk),
            item_id=str(self.uniform_item.pk),
            size_label="M",
            notes="Prefers medium",
        )
        pref = SizePreference.objects.get(recipient=self.linked_recipient, item=self.uniform_item)
        self.assertTrue(pref.active)

        # Crew user CANNOT set or view another recipient's size preferences
        with self.assertRaises(CommandDenied):
            self.invoke(
                entitlements.set_size_preference,
                self.crew,
                recipient_id=str(self.other_recipient.pk),
                item_id=str(self.uniform_item.pk),
                size_label="L",
            )
        self.assertFalse(entitlements.may_view_size_preferences(self.crew, self.other_recipient))
        self.assertTrue(entitlements.may_view_size_preferences(self.crew, self.linked_recipient))
        self.assertTrue(entitlements.may_view_size_preferences(self.admin, self.other_recipient))

        # Template without explicit variant offers variant_m via size_label="M"
        group_id = self.invoke(
            entitlements.create_group, self.admin, values={"name": "All Crew", "description": ""}
        ).body["group_id"]
        self.invoke(
            entitlements.add_group_member,
            self.admin,
            group_id=group_id,
            recipient_id=str(self.linked_recipient.pk),
        )
        tpl_id = self.invoke(
            entitlements.create_template,
            self.admin,
            values={"name": "Uniforms", "description": "", "eligibility_group_id": group_id},
        ).body["template_id"]
        line_id = self.invoke(
            entitlements.add_template_line,
            self.admin,
            template_id=tpl_id,
            values={
                "item_id": str(self.uniform_item.pk),
                "required": True,
                "quantity_limit": 2,
                "return_policy": "NEVER_RETURNED",
            },
        ).body["line_id"]

        evals = entitlements.recipient_entitlements(
            self.org.pk, self.linked_recipient, today=datetime.date(2026, 12, 18)
        )
        self.assertEqual(len(evals), 1)
        ev = evals[0]
        self.assertEqual(ev.suggested_variant, self.variant_m)
        self.assertEqual(ev.status, "MISSING")
        self.assertEqual(ev.remaining, 2)
        self.assertEqual(
            ev.return_policy_override, ("NEVER_RETURNED", None, "Issuance template: Uniforms")
        )

        # Anticipated demand feeds replenishment (RPL-3)
        demand = entitlements.anticipated_entitlement_demand(
            self.org.pk, today=datetime.date(2026, 12, 18)
        )
        self.assertEqual(len(demand), 1)
        self.assertEqual(demand[0]["item"], self.uniform_item)
        self.assertEqual(demand[0]["variant"], self.variant_m)
        self.assertEqual(demand[0]["quantity"], 2)

        # Grant EXTRA_QUANTITY and WAIVE_REQUIRED exceptions
        exc_id = self.invoke(
            entitlements.grant_exception,
            self.admin,
            recipient_id=str(self.linked_recipient.pk),
            line_id=line_id,
            exception_type="EXTRA_QUANTITY",
            extra_quantity=1,
            reason="Extended shift",
        ).body["exception_id"]
        evals = entitlements.recipient_entitlements(
            self.org.pk, self.linked_recipient, today=datetime.date(2026, 12, 18)
        )
        self.assertEqual(evals[0].effective_limit, 3)
        self.assertEqual(evals[0].remaining, 3)

        self.invoke(entitlements.revoke_exception, self.admin, exception_id=exc_id, revision=1)
        exc = IssuanceException.objects.get(pk=exc_id)
        self.assertFalse(exc.active)


class EntitlementViewTests(EntitlementCase):
    def test_views_enforce_permissions_and_render(self):
        with test_agency_modules({INVENTORY}, agency_id=str(self.org.pk)):
            self.assertEqual(
                eligibility_groups(
                    self._request(reverse("inventory-eligibility-groups"), user=self.admin)
                ).status_code,
                200,
            )
            self.assertEqual(
                eligibility_groups(
                    self._request(reverse("inventory-eligibility-groups"), user=self.crew)
                ).status_code,
                403,
            )
            self.assertEqual(
                issuance_templates(
                    self._request(reverse("inventory-issuance-templates"), user=self.admin)
                ).status_code,
                200,
            )
            self.assertEqual(
                entitlements_overview(
                    self._request(reverse("inventory-entitlements"), user=self.admin)
                ).status_code,
                200,
            )
            # Crew can view own size preferences, denied for other recipient
            self.assertEqual(
                size_preferences(
                    self._request(reverse("inventory-size-preferences"), user=self.crew)
                ).status_code,
                200,
            )
            self.assertEqual(
                size_preferences(
                    self._request(
                        reverse("inventory-size-preferences"),
                        user=self.crew,
                        data={"recipient": str(self.other_recipient.pk)},
                    )
                ).status_code,
                403,
            )


class IssuancePolicyRulesMigrationTests(EntitlementCase):
    def test_event_tables_refuse_update_and_delete(self):
        group_id = self.invoke(
            entitlements.create_group,
            self.admin,
            values={"name": "Immutable Group", "description": ""},
        ).body["group_id"]
        with self.assertRaises(DatabaseError):
            with connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE eligibility_group_event SET event_type='UPDATED' WHERE group_id=%s",
                    [group_id],
                )
        with self.assertRaises(DatabaseError):
            with connection.cursor() as cursor:
                cursor.execute(
                    "DELETE FROM eligibility_group_event WHERE group_id=%s",
                    [group_id],
                )
        mod = importlib.import_module(RULES)
        self.assertTrue(hasattr(mod, "refuse_reverse_with_issuance_policy_rows"))

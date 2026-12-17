"""Another agency can neither read nor change an organization's data through any route (issue #333).

Agency A is the shared crew-UI fixture: vehicles, a published checklist, kits, an inspection session,
checks, a deficiency and one photo. Agency B is a second organization whose one user holds every
role. B's client calls every agency route that takes an object id in its path, using A's ids, and
every write that takes A's ids in its body. Each must answer 404 ("not found", the same as an id that
does not exist) and leave every one of A's rows unchanged.

The agency route list comes from the URL resolver, so a new agency route with an id parameter is
covered automatically; a route whose parameter this test cannot fill with a real object of A fails
`test_every_path_parameter_is_known` until it is added here. Non-agency ID routes are listed
explicitly because their identifiers belong to a different security boundary.
"""

import hashlib
import json
import os
import tempfile
import time
from datetime import timedelta
from io import StringIO
from unittest import mock
from uuid import uuid4

from django.apps import apps
from django.conf import settings
from django.contrib.sessions.backends.signed_cookies import SessionStore
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import CommandError, call_command
from django.db import transaction
from django.test import Client, override_settings
from django.urls import URLPattern, URLResolver, get_resolver

from cya.accounts.middleware import SESSION_AUTH_TIME_KEY, SESSION_USER_KEY
from cya.accounts.models import Organization, User
from cya.authorization.commands import change_role
from cya.authorization.roles import grant_initial_crew
from cya.checklists.tests.support import ids
from cya.inspections.tests.test_crew_ui import CrewUiCase
from cya.kits.definitions import create_kit_definition
from cya.notifications.tests.test_mail_relay import KEY as RELAY_KEY
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import ServerRelay
from cya.routing.tests import RoutingAuditCleanup
from cya.testing.role_http import real_collaborator_settings

# Path parameters that name a format, a kind or a static asset, not an organization's object.
LITERAL_PARAMETERS = {"fmt", "kind", "name", "action"}
LITERAL_VALUES = {"fmt": "json", "kind": "odometer", "name": "icon-192.png", "action": "inspect"}
# Parameters this fixture cannot fill, each covered by its own test with a real object. A paper-entry
# batch needs a vehicle-owned checklist, which this shared-template fixture predates.
COVERED_ELSEWHERE = {"batch_id": "cya.tests.test_cross_organization_paper"}
# Writes whose request body is validated before the target is looked up (400 for a minimal body).
BODY_FIRST_WRITES = {
    "api-ad-hoc-inspections",
    "api-check-corrections",
    "api-check-invalidations",
    "api-paper-entry-batch-invalidations",
    "api-reading-corrections",
    "api-reading-invalidations",
    "api-status-request-decisions",
    "api-vehicle-status-changes",
    "api-vehicle-status-requests",
    "api-obligation-determination-invalidations",
    "api-obligation-unable-completions",
    *(
        f"api-deficiency-{name}"
        for name in (
            "added-verifications",
            "administrator-closures",
            "administrator-reopenings",
            "assignments",
            "check-suspension-ends",
            "corrections",
            "deadlines",
            "dependencies",
            "dependency-exits",
            "dependency-revisions",
            "empty-scope-closures",
            "escalation-acknowledgements",
            "extension-decisions",
            "extension-requests",
            "link-removals",
            "links",
            "scope-expansions",
            "severity-changes",
            "work-starts",
        )
    ),
}


# Routes without agency context: sign-in and sign-out, the web manifest, system-administrator
# pages, and parameterless POST-only writes (a GET answers 405 and does nothing).
NOT_ORGANIZATION_VIEWS = {
    "sign-in",
    "sign-in-callback",
    "sign-out",
    "web-manifest",
    "system-admin-home",
    "system-admin-sign-in",
    "system-admin-callback",
    "system-admin-sign-out",
    "system-admin-troubleshoot",
    "contact-intake",
}
# These identifiers belong to system-administrator records, not to either agency fixture.
NON_AGENCY_ID_VIEWS = {
    "system-admin-deactivate",
    "system-admin-domain-remove",
    "system-admin-domain-verify",
    # Its agency id names a routing agency, chosen by a system administrator (issue #453); an
    # unknown or inactive one is 404 (cya.routing.test_agency_admin_recovery).
    "system-admin-agency-modules",
    "system-admin-agency-recover-administrator",
    # The agency's console page and its add-domain form (issue #468): the id names a routing
    # agency chosen by a system administrator; an unknown one is 404 (cya.routing.test_domains).
    "system-admin-agency",
    "system-admin-domain-add",
    # Their agency id names a routing agency chosen by a system administrator (issue #335); an
    # unknown or ineligible one is refused on the console (cya.routing.test_offboarding).
    "system-admin-offboarding-start",
    "system-admin-offboarding-cancel",
    # A provisioning request is a routing record of CheckYour, not of any agency (issue #478); an
    # unknown one is 404 (cya.routing.test_provisioning_requests).
    "system-admin-provisioning-cancel",
    "system-admin-provisioning-retry",
    "system-admin-troubleshoot-end",
    "system-admin-troubleshoot-access",
    "system-admin-troubleshoot-configuration",
    "system-admin-troubleshoot-vehicle",
    "system-admin-troubleshoot-user",
    # Contact tickets (TEN-16) are routing records of CheckYour, not of any agency.
    "system-admin-ticket",
    "system-admin-ticket-classify",
    "system-admin-ticket-reply",
    "system-admin-ticket-reply-received",
    "system-admin-ticket-note",
    "system-admin-ticket-close",
    "system-admin-ticket-reopen",
    "system-admin-ticket-delete",
}


def write_bodies(assignee_id):
    """Well-formed bodies for writes that validate the body before the lookup (fresh ids each call).

    Each must reach the organization-scoped lookup, so another agency's id gets NOT_FOUND (except
    REFUSED_BEFORE_LOOKUP). The paper-entry batch invalidation is covered with its own body in
    cya.tests.test_cross_organization_paper.
    """
    later = "2026-12-31T12:00:00Z"
    text = "Synthetic cross-agency probe."
    stale = str(uuid4())
    return {
        "api-deficiency-links": {"related_deficiency_id": str(uuid4())},
        "api-deficiency-link-removals": {"related_deficiency_id": str(uuid4())},
        "api-deficiency-severity-changes": {
            "severity": "HIGH",
            "explanation": text,
            "expected_event_id": stale,
        },
        "api-deficiency-assignments": {"assignee_id": assignee_id, "expected_event_id": stale},
        "api-deficiency-deadlines": {"deadline": later, "expected_event_id": stale},
        "api-deficiency-work-starts": {"expected_event_id": stale},
        "api-deficiency-corrections": {"expected_event_id": stale},
        "api-deficiency-dependencies": {"explanation": text, "expected_event_id": stale},
        "api-deficiency-dependency-exits": {"expected_event_id": stale},
        "api-deficiency-extension-requests": {
            "reason": text,
            "proposed_deadline": later,
            "expected_event_id": stale,
        },
        "api-deficiency-extension-decisions": {
            "request_event_id": str(uuid4()),
            "decision": "APPROVED",
            "explanation": text,
            "expected_event_id": stale,
        },
        "api-deficiency-administrator-closures": {"explanation": text, "expected_event_id": stale},
        "api-deficiency-administrator-reopenings": {
            "explanation": text,
            "expected_event_id": stale,
        },
        "api-deficiency-added-verifications": {
            "expected_event_id": stale,
            "explanation": text,
            "items": [{"item_id": str(uuid4())}],
            "deadline": later,
        },
        "api-deficiency-check-suspension-ends": {
            "expected_event_id": stale,
            "suspension_id": str(uuid4()),
        },
        "api-deficiency-dependency-revisions": {"expected_event_id": stale, "explanation": text},
        "api-deficiency-empty-scope-closures": {"expected_event_id": stale, "explanation": text},
        "api-deficiency-escalation-acknowledgements": {
            "expected_event_id": stale,
            "explanation": text,
            "action_plan": text,
            "period_days": 1,
        },
        "api-deficiency-scope-expansions": {
            "expected_event_id": stale,
            "explanation": text,
            "items": [{"item_id": str(uuid4())}],
        },
        "api-ad-hoc-inspections": {
            "items": [{"item_id": str(uuid4()), "kit_instance_id": None}],
            "due_at": later,
            "explanation": text,
        },
        "api-check-corrections": {"expected_tip_check_id": str(uuid4()), "outcome": "PASSED"},
        "api-check-invalidations": {"explanation": text},
        "api-reading-corrections": {"expected_tip_entry_id": str(uuid4()), "value": "12345"},
        "api-reading-invalidations": {"explanation": text},
        "api-status-request-decisions": {"decision": "DENY", "explanation": text},
        "api-vehicle-status-changes": {"status": "OUT_OF_SERVICE", "explanation": text},
        "api-vehicle-status-requests": {"requested_status": "OUT_OF_SERVICE", "reason": text},
        "api-obligation-determination-invalidations": {"explanation": text},
        "api-obligation-unable-completions": {"check_id": str(uuid4()), "explanation": text},
    }


# The answer each write gives a reading or object it cannot see, when that is not NOT_FOUND.
# Correcting a reading is "own readings only" for every role, and the authorizer reads the author
# within the caller's organization, so another agency's reading (like an unknown one) is refused
# as FORBIDDEN before any lookup: nothing is disclosed, but the answer is not NOT_FOUND.
REFUSED_BEFORE_LOOKUP = {"api-reading-corrections": (403, "FORBIDDEN")}


def other_agency(name="Synthetic other agency", subject="other-agency-admin"):
    """A second organization and its one user, who holds every role: (organization, user)."""
    other = Organization.objects.create(name=name, station_zone="UTC")
    user = User.objects.create(
        organization=other,
        idp_issuer="https://accounts.google.com",
        idp_subject=subject,
        email=f"{subject}@example.test",
        display_name="Other agency admin",
    )
    with transaction.atomic():
        grant_initial_crew(user=user, command_id=str(uuid4()))
    call_command("bootstrap_administrator", organization=other.pk, user=user.pk, stdout=StringIO())
    for role in ("SUPERVISOR", "SUPPLY_OFFICER"):
        change_role(
            organization_id=str(other.pk),
            actor_id=str(user.pk),
            target_id=str(user.pk),
            role=role,
            action="GRANT",
            operation_id=str(uuid4()),
            correlation_id=str(uuid4()),
            request_attempt_id=str(uuid4()),
        )
    return other, user


def signed_in_client(user):
    """A CSRF-enforcing client signed in as `user` (its first GET sets the CSRF cookie)."""
    store = SessionStore()
    store[SESSION_USER_KEY] = str(user.pk)
    # The middleware ages the session with the real clock (time.time()), not a fixture's mocked
    # timezone.now(), so stamp it with real time.
    store[SESSION_AUTH_TIME_KEY] = int(time.time())
    store.save()
    client = Client(enforce_csrf_checks=True)
    client.cookies[settings.SESSION_COOKIE_NAME] = store.session_key
    return client


def routes(resolver=None, prefix=""):
    """(route string, name, parameter names) for every URL pattern, flattened."""
    for entry in (resolver or get_resolver()).url_patterns:
        if isinstance(entry, URLResolver):
            yield from routes(entry, prefix + str(entry.pattern))
        elif isinstance(entry, URLPattern):
            route = prefix + str(entry.pattern)
            yield route, entry.name, list(entry.pattern.converters)


def organization_rows(organization_id):
    """Every organization-owned table's rows for one organization: (count, digest of contents).

    The digest covers every concrete field of every row, ordered by primary key, so an insert, a
    delete or an in-place update of any of the organization's rows changes the snapshot.
    """
    snapshot = {}
    for model in apps.get_models():
        if any(f.name == "organization" for f in model._meta.get_fields()):
            fields = [f.attname for f in model._meta.concrete_fields]
            rows = list(
                model.objects.filter(organization_id=organization_id)
                .order_by("pk")
                .values_list(*fields)
            )
            digest = hashlib.sha256(repr(rows).encode()).hexdigest()
            snapshot[model._meta.db_table] = (len(rows), digest)
    return snapshot


@override_settings(**real_collaborator_settings())
class CrossOrganizationIsolationTests(RoutingAuditCleanup, CrewUiCase):
    def setUp(self):
        super().setUp()
        self.objects_of_a = self.agency_a_objects()
        self.route_objects_of_a = self.agency_a_route_objects()
        self.foreign, self.foreign_token, self.foreign_user = self.agency_b_client()

    # Fixtures ----------------------------------------------------------------------------------

    def agency_a_objects(self):
        """One real object of agency A for each id parameter the routes take."""
        from cya.notifications.models import NotificationOutbox
        from cya.obligations.models import Obligation

        session = self.open()
        self.assertEqual(session.status_code, 200, session.content)
        check = self.record()
        failed = self.failed(item=self.siren)
        deficiency_id = (
            failed.body["deficiency_ids"][0] if failed.body.get("deficiency_ids") else None
        )
        photo_id = self.agency_a_photo(deficiency_id) if deficiency_id else None
        definition = create_kit_definition(
            key="isolation-kit", label="Synthetic isolation kit", **self.context()
        ).body["definition_id"]
        obligation = Obligation.objects.filter(organization=self.org).first()
        notice = NotificationOutbox.objects.filter(organization=self.org).first()
        more = self.more_objects_of_a()
        found = {
            "vehicle_id": self.vehicle.pk,
            "template_id": self.template.pk,
            "item_id": self.suction.pk,
            "definition_id": definition,
            "session_id": session.json()["result"]["session_id"],
            "check_id": check.body["check_id"],
            "deficiency_id": deficiency_id,
            "photo_id": photo_id,
            "target_id": self.crew.pk,
            "subject_id": self.reference,
            "obligation_id": obligation.pk if obligation else None,
            "notification_id": notice.pk if notice else None,
            **more,
        }
        return {name: str(value) for name, value in found.items() if value is not None}

    def agency_a_photo(self, deficiency_id):
        """Create a real agency-A photo id for the foreign-organization route sweep."""
        jpeg = b"\xff\xd8\xffsynthetic isolation photo\xff\xd9"
        with tempfile.TemporaryDirectory() as store_root:
            with (
                override_settings(CYA_PHOTO_STORE_ROOT=store_root),
                mock.patch(
                    "cya.deficiencies.photos_api.process_upload",
                    return_value=(jpeg, 640, 480),
                ),
            ):
                response = self.client.post(
                    f"/api/v1/deficiencies/{deficiency_id}/photos",
                    data={
                        "operation_id": str(uuid4()),
                        "photo": SimpleUploadedFile("photo.jpg", b"synthetic source"),
                    },
                    HTTP_X_CSRFTOKEN=self.token,
                )
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()["result"]["photo_id"]

    def more_objects_of_a(self):
        """An Unable determination, an odometer reading and a status request."""
        from cya.checks.models import CheckObligationLink
        from cya.conditions.uti import complete_unable_obligation
        from cya.obligations.models import Obligation
        from cya.odometer.commands import record_odometer
        from cya.operations.commands import request_status_change

        item = self.masks
        # Inside the first obligation's early window, so the Unable check links to it.
        first = Obligation.objects.filter(organization=self.org, item=item).order_by("due_at")[0]
        self.clock.set(first.early_at + timedelta(minutes=1))
        unable = self.failed(
            item=item, outcome="UNABLE_TO_INSPECT", explanation="Synthetic access blocked."
        )
        determination = complete_unable_obligation(
            obligation_id=str(
                CheckObligationLink.objects.filter(check_record_id=unable.body["check_id"])
                .values_list("obligation_id", flat=True)
                .first()
            ),
            check_id=unable.body["check_id"],
            explanation="Synthetic supervisor review.",
            **self.context(self.supervisor),
        )
        reading = record_odometer(
            vehicle_id=str(self.vehicle.pk), value=5000, unit="mi", **self.context(self.crew)
        )
        request = request_status_change(
            vehicle_id=str(self.vehicle.pk),
            requested_status="OUT_OF_SERVICE",
            reason="Synthetic request.",
            **self.context(self.crew),
        )
        return {
            "determination_id": determination.pk,
            "reading_id": reading.body["entry_id"],
            "request_id": request.body["request_id"],
            "selection_id": self.agency_a_audit_selection(),
            "supplier_id": self.agency_a_supplier(),
            "recipient_id": self.agency_a_recipient(),
            "asset_id": self.agency_a_asset(),
            "assignment_id": self.agency_a_assignment(),
            "receipt_id": self.agency_a_receipt(),
            "discrepancy_id": self.agency_a_discrepancy(),
            "withdrawal_id": self.agency_a_withdrawal(),
            "transfer_id": self.agency_a_transfer(),
            "count_id": self.agency_a_count(),
            "return_id": self.agency_a_return(),
        }

    def agency_a_route_objects(self):
        """Ids for routes whose parameter name means another kind of object elsewhere.

        ``item_id`` is a checklist item on most routes, but the catalog item page (#580, #581)
        takes a catalog item, so it gets one of agency A.
        """
        from cya.inventory.models import CatalogItem

        item = CatalogItem.objects.create(
            organization=self.org,
            internal_id="ISO-CAT-1",
            name="Synthetic isolation catalog item",
            base_unit="each",
            kind="SERVICE",
        )
        return {"inventory-catalog-item": {"item_id": str(item.pk)}}

    def agency_a_supplier(self):
        """One supplier of agency A (#582), for the supplier page route."""
        from cya.inventory import suppliers
        from cya.routing.modules import INVENTORY, test_agency_modules

        # The database admits a supplier only from its create command (#675); catalog access and
        # the selected agency's modules are not what this test is about, so both checks are
        # skipped.
        with (
            test_agency_modules({INVENTORY}, agency_id=str(self.org.pk)),
            mock.patch("cya.routing.modules.available", return_value=True),
            mock.patch.object(suppliers, "_require_catalog"),
        ):
            return suppliers.create_supplier(
                values={"name": "Synthetic isolation supplier"}, **self.context()
            ).body["supplier_id"]

    def agency_a_audit_selection(self):
        """One recorded kit audit selection (#608): a sealed kit and a RANDOM program."""
        from cya.checklists.models import Compartment
        from cya.kits.commands import add_kit_instance
        from cya.kits.definitions import publish_kit_definition_version, save_kit_definition_draft
        from cya.kits.sealable import designate_kit_sealable
        from cya.seals.audit_programs import set_audit_program
        from cya.seals.audit_selection import select_audits
        from cya.seals.models import KitAuditSelection
        from cya.seals.tests.audit_support import append_synthetic_reseal

        definition = create_kit_definition(
            key="isolation-audit-kit", label="Synthetic isolation audit kit", **self.context()
        ).body["definition_id"]
        version = save_kit_definition_draft(
            definition_id=definition,
            contents=[
                {
                    "new_item": "Synthetic isolation audit item",
                    "display_order": 1,
                    "kind": "PRESENCE_CONDITION",
                    "allowed_outcomes": ["PASSED", "FAILED"],
                }
            ],
            **self.context(),
        ).body["version_id"]
        publish_kit_definition_version(version_id=version, **self.context())
        compartment = (
            Compartment.objects.filter(organization=self.org, vehicle=self.vehicle)
            .order_by("id")
            .first()
        )
        kit_id = add_kit_instance(
            label="Synthetic isolation audit kit",
            vehicle_id=str(self.vehicle.pk),
            compartment_id=str(compartment.pk),
            definition_id=definition,
            **self.context(self.supervisor),
        ).body["kit_id"]
        designate_kit_sealable(kit_id=kit_id, sealable=True, **self.context(self.supervisor))
        append_synthetic_reseal(self.org, self.supervisor, self.vehicle, kit_id=kit_id)
        set_audit_program(
            subject="KIT_DEFINITION",
            kit_definition_id=definition,
            mode="RANDOM",
            period_days=30,
            select_count=1,
            **self.context(self.supervisor),
        )
        select_audits(str(self.org.pk))
        return KitAuditSelection.objects.get(organization=self.org).pk

    def agency_b_client(self):
        """A signed-in client for one user of a second organization who holds every role."""
        _other, user = other_agency()
        client = signed_in_client(user)
        self.assertEqual(client.get("/").status_code, 200, "the other agency's user is signed in")
        return client, client.cookies["csrftoken"].value, user

    def id_routes(self):
        for route, name, parameters in routes():
            if set(parameters) - LITERAL_PARAMETERS and name not in NON_AGENCY_ID_VIEWS:
                yield route, name, parameters

    def path(self, route, parameters, unknown=False, name=None):
        """The route with agency A's ids, or with random unknown ids when `unknown` is set."""
        path = route
        objects = {**self.objects_of_a, **self.route_objects_of_a.get(name, {})}
        for parameter in parameters:
            if parameter in LITERAL_PARAMETERS:
                value = LITERAL_VALUES[parameter]
            elif unknown:
                value = str(uuid4())
            else:
                value = objects.get(parameter, str(uuid4()))
            path = path.replace(f"<{parameter}>", value)
            for converter in ("str", "uuid", "int", "slug", "path"):
                path = path.replace(f"<{converter}:{parameter}>", value)
        return "/" + path

    def parameterless_routes(self):
        for route, name, parameters in routes():
            if not set(parameters) - LITERAL_PARAMETERS and name not in NOT_ORGANIZATION_VIEWS:
                yield route, name, parameters

    def agency_a_count(self):
        """One open count session of agency A (#598), for the count page route. The database
        admits a count only from its open command, so a synthetic one is recorded."""
        from cya.inventory.models import StorageLocation
        from cya.testing.counts import record_session

        return record_session(
            organization=self.org,
            user=self.crew,
            location=StorageLocation.objects.create(
                organization=self.org, name="Synthetic isolation count room"
            ),
            title="Synthetic isolation count",
            # Its own category, so the open scope blocks no other fixture's catalog writes.
            category="Synthetic isolation count category",
        ).pk

    def agency_a_receipt(self):
        """One draft receipt of agency A (#587), for the receipt page route."""
        from django.utils import timezone

        from cya.inventory import receipt_types
        from cya.inventory.models import InventoryReceipt
        from cya.routing.modules import INVENTORY, test_agency_modules

        # Agency A's own receipt type (#668); its name must not reach agency B's pages. The
        # database admits an added type only from its create command; catalog access and the
        # selected agency's modules are not what this test is about, so both checks are skipped.
        with (
            test_agency_modules({INVENTORY}, agency_id=str(self.org.pk)),
            mock.patch("cya.routing.modules.available", return_value=True),
            mock.patch.object(receipt_types, "_require_catalog"),
        ):
            receipt_type_id = receipt_types.create_receipt_type(
                values={"name": "Synthetic isolation receipt type"}, **self.context()
            ).body["receipt_type_id"]
        return InventoryReceipt.objects.create(
            organization=self.org,
            source_type="OTHER",
            source_text="Synthetic isolation donor",
            receipt_type_id=receipt_type_id,
            received_on=timezone.now().date(),
            receiver=self.crew,
            created_by=self.crew,
            created_at=timezone.now(),
        ).pk

    def agency_a_withdrawal(self):
        """One empty draft withdrawal of agency A (#590), for the withdrawal page route. The
        database admits an empty draft header without its command, as the view-as seed does."""
        from django.utils import timezone

        from cya.inventory.models import InventoryWithdrawal

        return InventoryWithdrawal.objects.create(
            organization=self.org,
            destination="TRAINING",
            created_by=self.crew,
            created_at=timezone.now(),
        ).pk

    def agency_a_transfer(self):
        """One empty draft transfer of agency A (#591), for the transfer page route, between two
        locations of agency A, recorded with its create command's receipt and event."""
        from cya.inventory.models import StorageLocation
        from cya.testing.transfers import record_transfer

        return record_transfer(
            organization=self.org,
            user=self.crew,
            source=StorageLocation.objects.create(
                organization=self.org, name="Synthetic isolation transfer source"
            ),
            destination=StorageLocation.objects.create(
                organization=self.org, name="Synthetic isolation transfer destination"
            ),
        ).pk

    def agency_a_return(self):
        """One posted return of agency A (#593), for the return page route. A return is written
        only by its posting command, so the fixture records one the way that command does."""
        from cya.inventory.models import CatalogItem, StorageLocation
        from cya.testing.returns import record_return

        return record_return(
            organization=self.org,
            user=self.crew,
            item=CatalogItem.objects.create(
                organization=self.org,
                internal_id="ISO-RET-1",
                name="Synthetic isolation returned item",
                base_unit="each",
                kind="INVENTORY",
                tracking_mode="CONSUMABLE",
                lot_policy="NOT_TRACKED",
                expiry_policy="NOT_TRACKED",
            ),
            location=StorageLocation.objects.create(
                organization=self.org, name="Synthetic isolation return shelf"
            ),
        ).pk

    def agency_a_discrepancy(self):
        """One discrepancy of agency A (#589), for the discrepancy page route."""
        from django.utils import timezone

        from cya.inventory.models import InventoryDiscrepancy, StorageLocation

        return InventoryDiscrepancy.objects.create(
            organization=self.org,
            kind="OVERDRAW",
            location=StorageLocation.objects.create(
                organization=self.org, name="Synthetic isolation shelf"
            ),
            summary="Synthetic isolation discrepancy",
            opened_at=timezone.now(),
        ).pk

    def agency_a_recipient(self):
        """One recipient of agency A (#612), for the recipient page route, with contact details."""
        from cya.inventory.models import Recipient
        from cya.inventory.recipients import email_key
        from cya.inventory.suppliers import name_key

        name, email = "Synthetic isolation recipient", "isolation-recipient@example.invalid"
        return Recipient.objects.create(
            organization=self.org,
            kind="PERSON",
            external=True,
            name=name,
            name_key=name_key(name),
            email=email,
            email_key=email_key(email),
        ).pk

    def agency_a_asset(self):
        """One accountable asset of agency A (#611), for the property asset page route."""
        from cya.inventory.models import CatalogItem, StorageLocation
        from cya.testing.property import record_asset

        item = CatalogItem.objects.create(
            organization=self.org,
            internal_id="ISO-AED-1",
            name="Synthetic isolation monitor",
            base_unit="each",
            kind="INVENTORY",
            tracking_mode="INDIVIDUAL",
            lot_policy="NOT_TRACKED",
            expiry_policy="NOT_TRACKED",
        )
        home = StorageLocation.objects.create(organization=self.org, name="Synthetic isolation bay")
        return record_asset(
            organization=self.org,
            user=self.crew,
            asset_tag="ISO-ASSET-1",
            serial_number="ISO-SERIAL-1",
            item=item,
            home_location=home,
        ).pk

    def agency_a_assignment(self):
        """One property assignment of agency A (#613), for the assignment page route."""
        from cya.inventory.models import CatalogItem, StorageLocation
        from cya.testing.assignments import record_assignment
        from cya.testing.property import record_asset

        item = CatalogItem.objects.create(
            organization=self.org,
            internal_id="ISO-AED-2",
            name="Synthetic isolation assigned monitor",
            base_unit="each",
            kind="INVENTORY",
            tracking_mode="INDIVIDUAL",
            lot_policy="NOT_TRACKED",
            expiry_policy="NOT_TRACKED",
        )
        home = StorageLocation.objects.create(
            organization=self.org, name="Synthetic isolation assignment bay"
        )
        asset = record_asset(
            organization=self.org,
            user=self.crew,
            asset_tag="ISO-ASSET-2",
            item=item,
            home_location=home,
        )
        return record_assignment(
            organization=self.org, user=self.crew, asset=asset, location=home
        ).pk

    def markers_of_a(self):
        """Strings that appear only in agency A's data: its object ids and its names."""
        return {
            *self.objects_of_a.values(),
            *(value for objects in self.route_objects_of_a.values() for value in objects.values()),
            self.vehicle.display_name,
            self.org.name,
            "Synthetic isolation supplier",  # #582: the agency-A supplier's name
            "Synthetic isolation receipt type",  # #668: the agency-A receipt type's name
            # #612: the agency-A recipient's name and email.
            "Synthetic isolation recipient",
            "isolation-recipient@example.invalid",
            # #581: the catalog item fixture's name and internal id.
            "Synthetic isolation catalog item",
            "ISO-CAT-1",
            # #611: the agency-A asset's ids, serial number and item.
            "ISO-ASSET-1",
            "ISO-ASSET-2",
            "ISO-SERIAL-1",
            "Synthetic isolation monitor",
        } - {""}

    # Tests -------------------------------------------------------------------------------------

    def test_every_path_parameter_is_known(self):
        names = {p for _r, _n, ps in self.id_routes() for p in ps} - LITERAL_PARAMETERS
        unfilled = names - set(self.objects_of_a)
        self.assertEqual(
            unfilled,
            set(COVERED_ELSEWHERE),
            "every id parameter needs a real object of agency A (or a test in COVERED_ELSEWHERE)",
        )

    def call(self, path):
        """B's answer: (status, error code). A POST-only route gets a minimal JSON body."""
        response = self.foreign.get(path)
        if response.status_code == 405:
            response = self.foreign.post(
                path,
                data=json.dumps({"operation_id": str(uuid4())}),
                content_type="application/json",
                HTTP_X_CSRFTOKEN=self.foreign_token,
            )
        code = None
        if response.get("Content-Type", "").startswith("application/json"):
            code = response.json().get("code")
        return response.status_code, code

    def assert_rows_unchanged(self, before, message="agency A's rows are unchanged"):
        """Fail naming the tables whose rows for agency A differ from the snapshot."""
        after = organization_rows(self.org.pk)
        changed = sorted(t for t in before.keys() | after.keys() if before.get(t) != after.get(t))
        self.assertEqual(changed, [], message)

    def test_the_row_snapshot_detects_an_in_place_update(self):
        """The "changes nothing" checks would catch an update that keeps the row count."""
        from cya.checklists.models import Vehicle

        before = organization_rows(self.org.pk)
        Vehicle.objects.filter(pk=self.vehicle.pk).update(display_name="Synthetic changed name")
        after = organization_rows(self.org.pk)
        table = Vehicle._meta.db_table
        self.assertEqual(after[table][0], before[table][0], "the count alone is unchanged")
        self.assertNotEqual(after[table], before[table], "the snapshot sees the update")

    def test_another_agencys_ids_look_unknown_on_every_route_and_change_nothing(self):
        before = organization_rows(self.org.pk)
        visited, body_first = 0, set()
        for route, name, parameters in self.id_routes():
            visited += 1
            foreign = self.call(self.path(route, parameters, name=name))
            unknown = self.call(self.path(route, parameters, unknown=True, name=name))
            with self.subTest(route=name, foreign=foreign, unknown=unknown):
                # Never disclosed: A's real id gets exactly the answer a random id gets ...
                self.assertEqual(foreign, unknown)
                # ... and that answer is a refusal, never content or a committed write, and never a
                # server error (two equal 500s would otherwise pass).
                self.assertGreaterEqual(foreign[0], 400)
                self.assertLess(foreign[0], 500)
                if foreign[0] == 400:
                    body_first.add(name)
        self.assertGreater(visited, 70, "the route walk is not vacuous")
        self.assert_rows_unchanged(before)
        # These writes reject the minimal body before looking anything up, so this walk proves
        # only that they disclose and change nothing; test_writes_with_real_bodies_are_not_found
        # proves their organization check with well-formed bodies.
        self.assertEqual(body_first, BODY_FIRST_WRITES)

    def test_writes_with_real_bodies_are_not_found(self):
        before = organization_rows(self.org.pk)
        by_name = {name: (route, ps) for route, name, ps in self.id_routes()}
        # B's own user is a valid assignee for B, so the assignee check passes and the
        # deficiency lookup decides.
        assignee = str(self.foreign_user.pk)
        bodies = write_bodies(assignee)
        self.assertEqual(set(bodies), BODY_FIRST_WRITES - {"api-paper-entry-batch-invalidations"})
        for name in sorted(bodies):
            route, parameters = by_name[name]
            answers = []
            for unknown in (False, True):
                body = {"operation_id": str(uuid4()), **write_bodies(assignee)[name]}
                response = self.foreign.post(
                    self.path(route, parameters, unknown=unknown, name=name),
                    data=json.dumps(body),
                    content_type="application/json",
                    HTTP_X_CSRFTOKEN=self.foreign_token,
                )
                answers.append((response.status_code, response.json().get("code")))
            with self.subTest(route=name, answers=answers):
                self.assertEqual(answers[0], answers[1], "A's id answers like an unknown id")
                expected = REFUSED_BEFORE_LOOKUP.get(name, (404, "NOT_FOUND"))
                self.assertEqual(answers[0], expected, "the lookup (or the refusal) was reached")
        self.assert_rows_unchanged(before)

    def test_lists_panels_and_exports_show_none_of_another_agencys_data(self):
        """Every route without an object id (lists, queues, panels, live-update fragments, API
        lists, exports) answers B's user without any of A's ids or names."""
        markers = self.markers_of_a()
        self.assertGreater(len(markers), 10, "the markers are not vacuous")
        # The markers are detectable: A's own crew user sees A's vehicle on the vehicle list.
        self.assertContains(self.client.get("/inspection/"), self.vehicle.display_name)
        visited = 0
        for route, name, parameters in self.parameterless_routes():
            response = self.foreign.get(self.path(route, parameters, name=name))
            if response.status_code == 405:
                continue
            visited += 1
            body = b"".join(response) if response.streaming else response.content
            text = body.decode("utf-8", "replace")
            with self.subTest(route=name, status=response.status_code):
                self.assertLess(response.status_code, 500)
                self.assertEqual([m for m in markers if m in text], [], "A's data is shown to B")
        self.assertGreater(visited, 20, "the list walk is not vacuous")

    def test_commands_given_the_other_agency_touch_none_of_this_agencys_rows(self):
        """Management commands take the organization explicitly. Run with B's organization and
        A's objects, each refuses or does nothing to A."""
        before = organization_rows(self.org.pk)
        other, actor = str(self.foreign_user.organization_id), str(self.foreign_user.pk)
        vehicle, template = self.objects_of_a["vehicle_id"], self.objects_of_a["template_id"]

        def run(*args, **options):
            try:
                call_command(*args, stdout=StringIO(), stderr=StringIO(), **options)
            finally:
                self.assert_rows_unchanged(before, f"{args[0]} changed agency A's rows")

        with self.subTest(command="rebuild_obligation_projection"):
            with self.assertRaisesRegex(CommandError, "vehicle not found in organization"):
                run("rebuild_obligation_projection", organization=other, vehicle=vehicle)
        with self.subTest(command="bind_requirement"):
            with self.assertRaises(CommandError):
                run(
                    "bind_requirement",
                    organization=other,
                    actor=actor,
                    vehicle=vehicle,
                    template=template,
                    slot="DAILY",
                    operation_id=str(uuid4()),
                )
        with self.subTest(command="generate_obligations"):
            # A's vehicle is outside B's organization, so it is skipped, not generated.
            run("generate_obligations", organization=other, vehicle=[vehicle])
        with self.subTest(command="record_vehicle_activity_baseline"):
            run("record_vehicle_activity_baseline", organization=other)
        mine = str(self.org.pk)
        for command in ("migrate_vehicle_checklists", "migrate_item_requirements"):
            with self.subTest(command=command, run="B's administrator names A"):
                with self.assertRaisesRegex(CommandError, "not a user of that organization"):
                    run(command, organization=mine, actor_user_id=actor)
            with self.subTest(command=command, run="B's own organization"):
                # Whatever B's own run does (B has nothing to migrate), it is confined to B.
                try:
                    run(command, organization=other, actor_user_id=actor)
                except CommandError:
                    pass
        schedule = {
            "slot": "isolation-0600",
            "zone": "UTC",
            "wall_time": "06:00",
            "effective_at": "2026-12-01T00:00:00+00:00",
            "recurrence": "DAILY",
        }
        with self.subTest(command="publish_schedule", run="B's administrator names A"):
            from cya.core.models import AuditEvent

            seen = set(AuditEvent.objects.filter(organization_id=mine).values_list("pk", flat=True))
            with self.assertRaises(CommandError):
                call_command(
                    "publish_schedule",
                    organization=mine,
                    actor=actor,
                    operation_id=str(uuid4()),
                    stdout=StringIO(),
                    stderr=StringIO(),
                    **schedule,
                )
            # A refused command is audited in the organization it named: one FAILED row that
            # records nothing of B (no actor, roles, target or snapshot). Nothing else changes.
            new = AuditEvent.objects.filter(organization_id=mine).exclude(pk__in=seen)
            fields = (
                "action",
                "outcome",
                "actor_user_id",
                "roles_at_time",
                "target_id",
                "prior_snapshot",
                "new_snapshot",
            )
            self.assertEqual(
                list(new.values_list(*fields)),
                [("SCHEDULE_PUBLISH", "FAILED", None, [], None, None, None)],
            )
            changed = organization_rows(self.org.pk)
            self.assertEqual(
                {t for t in before | changed if before.get(t) != changed.get(t)}, {"audit_event"}
            )
            before = changed
        with self.subTest(command="publish_schedule", run="B's own organization"):
            run(
                "publish_schedule",
                organization=other,
                actor=actor,
                operation_id=str(uuid4()),
                **schedule,
            )
        with self.subTest(command="seed_default_schedules"):
            with override_settings(CYA_DATABASE_ROLE="schema_owner"):
                run(
                    "seed_default_schedules",
                    organization=other,
                    effective_at="2026-12-01T00:00:00+00:00",
                )
        self.assert_rows_unchanged(before)

    @override_settings(CYA_MAIL_RELAY_KEY=RELAY_KEY, CYA_NOTIFICATION_SENDER="")
    def test_the_relay_export_never_carries_an_agencys_relay(self):
        """export_mail_relay writes the server relay only, never an agency's (SPEC 13.0.0)."""
        from cya.notifications.commands import configure_mail_relay
        from cya.notifications.relay import encrypt_password
        from cya.notifications.tests.test_mail_relay import settings_for

        other, actor = str(self.foreign_user.organization_id), str(self.foreign_user.pk)
        configure_mail_relay(
            **settings_for(host="relay-a.example.test", username="agency-a-relay"),
            organization_id=str(self.org.pk),
            actor_id=str(self.admin.pk),
            **ids(),
        )
        configure_mail_relay(
            **settings_for(host="relay-b.example.test", username="agency-b-relay"),
            organization_id=other,
            actor_id=actor,
            **ids(),
        )
        with tempfile.TemporaryDirectory() as directory:
            output = os.path.join(directory, "relay.json")
            with self.assertRaisesRegex(CommandError, "no server relay is set"):
                call_command("export_mail_relay", output=output, stdout=StringIO())
            self.assertFalse(os.path.exists(output), "no agency relay stands in for it")
            ServerRelay.objects.using(ROUTING_ALIAS).create(
                id=1,
                host="server-relay.example.test",
                port=587,
                tls_mode="STARTTLS",
                auth_mode="PASSWORD",
                username="server-relay-user",
                password_ciphertext=encrypt_password("synthetic-server-password"),
                sender="alerts@example.test",
                operator_addresses=["operator@example.test"],
                deputy_addresses=["deputy@example.test"],
            )
            call_command("export_mail_relay", output=output, stdout=StringIO())
            with open(output) as handle:
                written = handle.read()
        self.assertIn("server-relay.example.test", written)
        for marker in (
            "relay-a.example.test",
            "agency-a-relay",
            "relay-b.example.test",
            "agency-b-relay",
            str(self.org.pk),
            other,
        ):
            self.assertNotIn(marker, written)

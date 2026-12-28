"""Inventory records for core's route-sweeping tests (issue #692).

cya.tests.test_cross_organization_isolation and cya.view_as.test_routes visit every URL with a
real object for each id parameter. The inventory module provides its own objects here, so a new
inventory page with an id adds its fixture in this module, not in the core tests.
"""

from unittest import mock
from uuid import uuid4

from django.utils import timezone

from cya.testing.installed import installed

# Cross-organization isolation (cya.tests.test_cross_organization_isolation) ----------------------

# Strings that appear only in agency A's inventory data, besides its object ids.
ISOLATION_MARKERS = frozenset(
    {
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
        "ISO-SERIAL-1",
        # #613: the agency-A assigned asset's tag.
        "ISO-ASSET-2",
        "Synthetic isolation monitor",
        # #616: the agency-A property audit's title.
        "Synthetic isolation property audit",
        # #617: the agency-A incident's description.
        "Synthetic isolation incident",
        "Synthetic isolation hold",  # #595: the agency-A hold reason
        # #600: the agency-A threshold item's name and internal id.
        "Synthetic isolation threshold item",
        "ISO-THR-1",
    }
)


def report_incident(context, asset_id, description):
    """One damage report on ``asset_id`` through its command (#617), whose authorization and
    module availability are not what the route tests are about, so both checks are skipped."""
    from cya.inventory import incidents

    with (
        mock.patch("cya.routing.modules.available", return_value=True),
        mock.patch.object(incidents, "_may_report"),
    ):
        return incidents.report_incident(
            kind="DAMAGE", description=description, asset_id=asset_id, **context
        ).body["incident_id"]


class InventoryIsolationFixtures:
    """Mixin for CrossOrganizationIsolationTests: one inventory object of agency A for each id
    parameter the inventory routes take. Uses the test case's org, crew and context()."""

    def inventory_objects_of_a(self):
        """Ids by route parameter name, created in this order."""
        objects = {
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
            "disposition_id": self.agency_a_disposition(),
            "hold_id": self.agency_a_hold(),
            "threshold_id": self.agency_a_threshold(),
            "audit_id": self.agency_a_property_audit(),
        }
        objects["incident_id"] = self.agency_a_incident(objects["asset_id"])
        objects["file_id"] = self.agency_a_incident_file(objects["incident_id"])
        objects["recovery_id"] = self.agency_a_recovery(
            objects["recipient_id"], objects["asset_id"]
        )
        # "template_id" is a checklist template on other routes, so this one is given by route name.
        objects["group_id"], self.issuance_template_id = self.agency_a_issuance_policies()
        # #596: the posted return's RETURN transaction, for the transaction page route.
        from cya.inventory.models import InventoryReturn

        objects["transaction_id"] = str(
            InventoryReturn.objects.get(pk=objects["return_id"]).posted_transaction_id
        )
        return objects

    def agency_a_incident(self, asset_id):
        """One open damage report of agency A (#617) on its asset, for the incident page route.
        The database admits an incident only from its report command."""
        from cya.routing.modules import INVENTORY, test_agency_modules

        with test_agency_modules({INVENTORY}, agency_id=str(self.org.pk)):
            return report_incident(self.context(), asset_id, "Synthetic isolation incident")

    def agency_a_incident_file(self, incident_id):
        """One PDF on agency A's incident (#617 part B), for the incident file routes. The
        database admits a file only from its add command, which records the file's metadata;
        no content is stored, since agency B is refused before any read. Authorization and
        module availability are not what the route tests are about, so both are skipped."""
        from cya.inventory import incident_files
        from cya.routing.modules import INVENTORY, test_agency_modules

        with (
            test_agency_modules({INVENTORY}, agency_id=str(self.org.pk)),
            mock.patch("cya.routing.modules.available", return_value=True),
            mock.patch.object(incident_files, "_require_see"),
        ):
            return incident_files.add_file(
                incident_id=incident_id,
                stored_file_id=str(uuid4()),
                kind="PDF",
                original_sha256="1" * 64,
                content_hash="2" * 64,
                size_bytes=1024,
                **self.context(),
            ).body["file_id"]

    def inventory_route_objects_of_a(self):
        """Ids for routes whose parameter name means another kind of object elsewhere.

        ``item_id`` is a checklist item on most routes, but the catalog item page (#580, #581)
        takes a catalog item, so it gets one of agency A. ``template_id`` is a checklist template,
        but the issuance template page (#618) takes an issuance template.
        """
        from cya.inventory.models import CatalogItem

        item = CatalogItem.objects.create(
            organization=self.org,
            internal_id="ISO-CAT-1",
            name="Synthetic isolation catalog item",
            base_unit="each",
            kind="SERVICE",
        )
        return {
            "inventory-catalog-item": {"item_id": str(item.pk)},
            "inventory-issuance-template": {"template_id": str(self.issuance_template_id)},
        }

    def agency_a_supplier(self):
        """One supplier of agency A (#582), for the supplier page route."""
        from cya.inventory import suppliers
        from cya.routing.modules import INVENTORY, VEHICLE_MAINTENANCE, test_agency_modules

        values, modules = {"name": "Synthetic isolation supplier"}, {INVENTORY}
        if installed("vehicle_maintenance"):
            # A contract of agency A names it, too (issue #813).
            values["service_vendor"] = True
            modules.add(VEHICLE_MAINTENANCE)
        # The database admits a supplier only from its create command (#675); catalog access and
        # the selected agency's modules are not what this test is about, so both checks are
        # skipped.
        with (
            test_agency_modules(modules),
            test_agency_modules(modules, agency_id=str(self.org.pk)),
            mock.patch("cya.routing.modules.available", return_value=True),
            mock.patch.object(suppliers, "_require_catalog"),
        ):
            return suppliers.create_supplier(values=values, **self.context()).body["supplier_id"]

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

    def agency_a_property_audit(self):
        """One open property audit of agency A (#616), for the audit page route. The database
        admits an audit only from its open command, so a synthetic one is recorded."""
        from cya.testing.property_audits import record_audit

        return record_audit(
            organization=self.org, user=self.crew, title="Synthetic isolation property audit"
        ).pk

    def agency_a_receipt(self):
        """One draft receipt of agency A (#587), for the receipt page route."""
        from cya.inventory import receipt_types
        from cya.routing.modules import INVENTORY, test_agency_modules
        from cya.testing.documents import record_draft_receipt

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
        # The database admits a receipt only from its create command (#684).
        return record_draft_receipt(
            organization=self.org,
            user=self.crew,
            receipt_type_id=receipt_type_id,
            received_on=timezone.now().date(),
            source_text="Synthetic isolation donor",
        ).pk

    def agency_a_withdrawal(self):
        """One empty draft withdrawal of agency A (#590), for the withdrawal page route, recorded
        the way its create command writes it (the database admits no other header, #684)."""
        from cya.testing.documents import record_draft_withdrawal

        return record_draft_withdrawal(organization=self.org, user=self.crew).pk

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

    def agency_a_recovery(self, recipient_id, asset_id):
        """One open property recovery of agency A (#615), for the recovery page route: its asset,
        assigned to its recipient, is what is to be recovered."""
        from cya.inventory.models import PropertyAsset, Recipient
        from cya.testing.assignments import record_assignment
        from cya.testing.property_recovery import record_recovery

        recipient = Recipient.objects.get(pk=recipient_id)
        record_assignment(
            organization=self.org,
            user=self.crew,
            asset=PropertyAsset.objects.get(pk=asset_id),
            recipient=recipient,
        )
        return record_recovery(organization=self.org, user=self.crew, recipient=recipient).pk

    def agency_a_issuance_policies(self):
        """One eligibility group and one issuance template of agency A (#618), for their pages."""
        from cya.testing.issuance import record_policies

        rows = record_policies(organization=self.org, user=self.crew)
        return tuple(row.pk for row in rows)

    def agency_a_disposition(self):
        """One empty draft disposition of agency A (#594), for the disposition page route."""
        from cya.inventory.disposition_reasons import ensure_default_disposition_reasons
        from cya.inventory.models import InventoryDispositionReason
        from cya.testing.dispositions import record_disposition

        ensure_default_disposition_reasons(self.org.pk)
        return record_disposition(
            organization=self.org,
            user=self.crew,
            reason=InventoryDispositionReason.objects.get(
                organization=self.org, seed_key="EXPIRED"
            ),
        ).pk

    def agency_a_hold(self):
        """One agency-scoped item hold of agency A (#595), recorded by its command."""
        from cya.inventory.models import CatalogItem
        from cya.testing.holds import record_hold

        return record_hold(
            organization=self.org,
            user=self.crew,
            item=CatalogItem.objects.create(
                organization=self.org,
                internal_id="ISO-HOLD-1",
                name="Synthetic isolation hold item",
                base_unit="each",
                kind="INVENTORY",
                tracking_mode="CONSUMABLE",
                lot_policy="NOT_TRACKED",
                expiry_policy="NOT_TRACKED",
            ),
            reason="Synthetic isolation hold",
        ).pk

    def agency_a_threshold(self):
        """One agency threshold of agency A (#600), recorded the way its command writes it."""
        from cya.inventory.models import CatalogItem
        from cya.testing.thresholds import record_threshold

        return record_threshold(
            organization=self.org,
            user=self.crew,
            item=CatalogItem.objects.create(
                organization=self.org,
                internal_id="ISO-THR-1",
                name="Synthetic isolation threshold item",
                base_unit="each",
                kind="INVENTORY",
                tracking_mode="CONSUMABLE",
                lot_policy="NOT_TRACKED",
                expiry_policy="NOT_TRACKED",
            ),
            minimum=5,
            target=10,
            reason="Synthetic isolation threshold",
        ).pk

    def agency_a_discrepancy(self):
        """One discrepancy of agency A (#589), for the discrepancy page route."""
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


# View-as route matrix (cya.view_as.test_routes) ---------------------------------------------------

# Route kwargs taken from the seeded values: (URL kwarg, key in the seed's values) by route name.
VIEW_AS_ROUTE_KWARGS = {
    "inventory-catalog-item": (("item_id", "catalog_item_id"),),
    "inventory-supplier": (("supplier_id", "supplier_id"),),
    "inventory-recipient": (("recipient_id", "recipient_id"),),
    "inventory-recipient-property": (("recipient_id", "recipient_id"),),
    "inventory-property-asset": (("asset_id", "asset_id"),),
    "inventory-assignment": (("assignment_id", "assignment_id"),),
    "inventory-recovery": (("recovery_id", "recovery_id"),),
    "inventory-eligibility-group": (("group_id", "group_id"),),
    "inventory-issuance-template": (("template_id", "issuance_template_id"),),
    "inventory-recipient-entitlements": (("recipient_id", "recipient_id"),),
    "inventory-incident": (("incident_id", "incident_id"),),
    "inventory-property-audit": (("audit_id", "audit_id"),),
    "inventory-hold": (("hold_id", "hold_id"),),
    "inventory-threshold": (("threshold_id", "threshold_id"),),
    "inventory-transfer-receive": (("transfer_id", "incoming_transfer_id"),),
}

# Query values taken from the seeded values: (query key, key in the seed's values) by route name.
# The report form (#617) names its subject in the query and reads as not found without one.
VIEW_AS_ROUTE_QUERY = {
    "inventory-incident-new": (("asset", "asset_id"),),
}


def seed_view_as_records(*, organization, crew, admin_context):
    """Synthetic inventory records for the view-as route matrix, by route value name.

    admin_context() gives the command context of the agency Administrator.
    """
    from cya.inventory.models import (
        CatalogItem,
        InventoryDiscrepancy,
        ReceiptType,
        Recipient,
        StorageLocation,
        Supplier,
    )
    from cya.inventory.receipt_types import ensure_default_receipt_types
    from cya.testing.property import record_asset
    from cya.testing.transfers import record_transfer

    catalog_item = CatalogItem.objects.create(
        organization=organization,
        internal_id="VIEW-AS-1",
        name="Synthetic view-as item",
        base_unit="each",
        kind="SERVICE",
    )

    # The database admits a supplier only from its create command (#675); catalog access and
    # module availability are not what this test is about, so both checks are skipped.
    from cya.inventory import suppliers

    with (
        mock.patch("cya.routing.modules.available", return_value=True),
        mock.patch.object(suppliers, "_require_catalog"),
    ):
        supplier = Supplier.objects.get(
            pk=suppliers.create_supplier(
                # It does maintenance too, so that a contract can name it (issue #813).
                values={"name": "Synthetic view-as supplier", "service_vendor": True},
                **admin_context(),
            ).body["supplier_id"]
        )

    recipient = Recipient.objects.create(
        organization=organization,
        kind="ORGANIZATION",
        external=True,
        name="Synthetic view-as recipient",
        name_key="synthetic view-as recipient",
    )

    # A draft receipt (#587) for the receipt page: an empty draft is seen by those with manage
    # stock at an active location, which a grant at the root covers.
    dock = StorageLocation.objects.create(organization=organization, name="Synthetic view-as dock")
    # The agency's seeded receipt types (#668) for the receipt and the receipt-type page.
    ensure_default_receipt_types(organization.pk)
    # The agency's disposition reasons (#594) for the disposition pages.
    from cya.inventory.disposition_reasons import ensure_default_disposition_reasons

    ensure_default_disposition_reasons(organization.pk)
    # The agency's property condition values (#617) for the condition page.
    from cya.inventory.conditions import ensure_default_conditions

    ensure_default_conditions(organization.pk)
    # The database admits a header only from its create command (#684), so the drafts are
    # recorded the way their create commands write them.
    from cya.testing.documents import record_draft_receipt, record_draft_withdrawal

    receipt = record_draft_receipt(
        organization=organization,
        user=crew,
        receipt_type_id=ReceiptType.objects.get(organization=organization, seed_key="DONATION").pk,
        received_on=timezone.now().date(),
        source_text="Synthetic view-as donor",
    )

    # A draft withdrawal (#590) for the withdrawal page: an empty draft is seen by those with
    # withdraw at an active location, which a grant at the root covers.
    withdrawal = record_draft_withdrawal(organization=organization, user=crew)

    # A draft transfer (#591) for the transfer page: a draft is seen by those with manage stock
    # and view stock at both ends, which a grant at the root covers. The database admits a
    # transfer only with its create command's receipt and event, which the fixture records.
    transfer = record_transfer(
        organization=organization,
        user=crew,
        source=dock,
        destination=StorageLocation.objects.create(
            organization=organization, name="Synthetic view-as cabinet"
        ),
    )

    # A posted return (#593) for the return page; a view_stock grant at the root covers it.
    # A draft disposition (#594) for the disposition page: an empty draft is seen by those with
    # adjust at an active location, which a grant at the root covers.
    from cya.inventory.models import InventoryDispositionReason
    from cya.testing.dispositions import record_disposition
    from cya.testing.returns import record_return

    disposition = record_disposition(
        organization=organization,
        user=crew,
        reason=InventoryDispositionReason.objects.get(
            organization=organization, seed_key="EXPIRED"
        ),
    )
    returned = record_return(
        organization=organization,
        user=crew,
        item=CatalogItem.objects.create(
            organization=organization,
            internal_id="VIEW-AS-RET-1",
            name="Synthetic view-as returned item",
            base_unit="each",
            kind="INVENTORY",
            tracking_mode="CONSUMABLE",
            lot_policy="NOT_TRACKED",
            expiry_policy="NOT_TRACKED",
        ),
        location=StorageLocation.objects.create(
            organization=organization, name="Synthetic view-as return shelf"
        ),
    )

    # A hold (#595) for the hold detail page; a view_stock/adjust grant at the root covers it.
    from cya.testing.holds import record_hold

    hold = record_hold(
        organization=organization,
        user=crew,
        item=CatalogItem.objects.create(
            organization=organization,
            internal_id="VIEW-AS-HOLD-1",
            name="Synthetic view-as hold item",
            base_unit="each",
            kind="INVENTORY",
            tracking_mode="CONSUMABLE",
            lot_policy="NOT_TRACKED",
            expiry_policy="NOT_TRACKED",
        ),
        reason="Synthetic view-as hold",
    )

    # A threshold (#600) for the threshold page: an agency threshold is seen with view_stock at
    # the root, which the grant there covers. The database admits one only from its set command,
    # so it is recorded the way that command writes it.
    from cya.testing.thresholds import record_threshold

    threshold = record_threshold(
        organization=organization,
        user=crew,
        item=CatalogItem.objects.create(
            organization=organization,
            internal_id="VIEW-AS-THR-1",
            name="Synthetic view-as threshold item",
            base_unit="each",
            kind="INVENTORY",
            tracking_mode="CONSUMABLE",
            lot_policy="NOT_TRACKED",
            expiry_policy="NOT_TRACKED",
        ),
        minimum=5,
        target=10,
        reason="Synthetic view-as threshold",
    )

    # A discrepancy (#589) for the discrepancy page; a view_stock grant at the root covers it.
    discrepancy = InventoryDiscrepancy.objects.create(
        organization=organization,
        kind="OVERDRAW",
        location=StorageLocation.objects.create(
            organization=organization, name="Synthetic view-as shelf"
        ),
        summary="Synthetic view-as discrepancy",
        opened_at=timezone.now(),
    )

    # An open count session (#598) for the count page; a view_stock grant at the root covers
    # its scope location.
    from cya.testing.counts import record_session

    count = record_session(
        organization=organization,
        user=crew,
        location=StorageLocation.objects.create(
            organization=organization, name="Synthetic view-as count room"
        ),
        # Its own category, so the open scope blocks no other fixture's catalog writes.
        category="Synthetic view-as count category",
    )

    # Accountable property (#611): one asset at a storage location.
    asset = record_asset(
        organization=organization,
        user=crew,
        asset_tag="VIEW-AS-ASSET-1",
        item=CatalogItem.objects.create(
            organization=organization,
            internal_id="VIEW-AS-AED",
            name="Synthetic view-as monitor",
            base_unit="each",
            kind="INVENTORY",
            tracking_mode="INDIVIDUAL",
            lot_policy="NOT_TRACKED",
            expiry_policy="NOT_TRACKED",
        ),
        home_location=StorageLocation.objects.create(
            organization=organization, name="Synthetic view-as station"
        ),
    )

    # Property assignment (#613): the asset assigned indefinitely to the recipient above, so the
    # recipient's property page has a row to show (it reads as not found without one, IAZ-5).
    from cya.testing.assignments import record_assignment

    assignment = record_assignment(
        organization=organization, user=crew, asset=asset, recipient=recipient
    )

    # A dispatched two-stage transfer (#592) for the receive page, which shows a delivery only
    # while it is in transit and only to those with manage stock at its destination; the
    # Administrator's grant at the root covers it. The database admits an in-transit location
    # only from a dispatch command, so the stock, draft and dispatch go through their commands.
    from cya.testing.transfers import dispatch_two_stage_transfer

    incoming = dispatch_two_stage_transfer(organization=organization, context=admin_context)

    # An open damage report on the asset (#617) for the incident page, which those with property
    # at the asset's home see; the Administrator's grant at the root covers it. The report form
    # names the same asset in its query (VIEW_AS_ROUTE_QUERY).
    incident_id = report_incident(admin_context(), str(asset.pk), "Synthetic view-as incident")

    # An open property audit of the whole agency (#616) for the audit page, which those with
    # property at the agency root see; the Administrator's grant at the root covers it.
    from cya.testing.property_audits import record_audit

    audit = record_audit(organization=organization, user=crew, title="Synthetic view-as audit")

    # An open recovery of the recipient's property (#615), seen by those with property at the
    # assigned asset's home.
    from cya.testing.property_recovery import record_recovery

    recovery = record_recovery(organization=organization, user=crew, recipient=recipient)

    # An eligibility group and an issuance template (#618), for their settings pages.
    from cya.testing.issuance import record_policies

    group, template = record_policies(organization=organization, user=crew)

    return {
        "group_id": str(group.pk),
        "issuance_template_id": str(template.pk),
        "incoming_transfer_id": str(incoming.pk),
        "discrepancy_id": str(discrepancy.pk),
        "receipt_id": str(receipt.pk),
        "withdrawal_id": str(withdrawal.pk),
        "transfer_id": str(transfer.pk),
        "count_id": str(count.pk),
        "return_id": str(returned.pk),
        "disposition_id": str(disposition.pk),
        "catalog_item_id": str(catalog_item.pk),
        "supplier_id": str(supplier.pk),
        "recipient_id": str(recipient.pk),
        "asset_id": str(asset.pk),
        "assignment_id": str(assignment.pk),
        "recovery_id": str(recovery.pk),
        "incident_id": incident_id,
        "audit_id": str(audit.pk),
        "hold_id": str(hold.pk),
        # #596: the posted return's RETURN transaction, for the transaction page.
        "transaction_id": str(returned.posted_transaction_id),
        "threshold_id": str(threshold.pk),
    }

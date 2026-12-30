"""Agency modules: which module owns each route, action, command and job, and whether the
agency has it (SPEC 16.0.0 TEN-7, §3.3a; issue #541; first gate issue #367).

Every agency has the core. Everything else belongs to one module, and an agency has only the
modules whose latest routing_agency_module_change subscribes. A module the agency does not have is
hidden and refused at every layer: its routes answer 404 (ModuleMiddleware) and its socket is
refused (cya.live_updates.auth), its actions are denied (cya.authorization.policy.permitted), its
commands are refused (cya.core.audit_commands.run_command), and its recurring jobs skip the agency
(for_agencies). The marks below are explicit: the required test (cya.routing.test_modules) fails
if a route, action, command app or job is unmarked.

A feature of SPEC §10.16 (INT-1, §3.3a) needs both Inventory and Ambulance checks: it is marked
BOTH, a mark that is not a module of its own but is available only while the agency has every
module of COMBINED[BOTH]. Every gate above treats it so (has_module), and with either module
missing its routes answer 404, its actions are denied and its commands are refused (issue #610).

A record that several modules share (vehicles, meter readings, the supplier directory) has a mark
of SHARED: available while the agency has at least one of the modules named there (issue #805).
Check settings also use a SHARED mark, with a release gate for Equipment-only agencies (SPEC
22.0.0 EQC-17, issues #831-#845).
"""

import logging
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from types import MappingProxyType

from django.http import HttpResponse, HttpResponseNotFound

from cya.routing import registries
from cya.routing.context import ROUTING_ALIAS, selected
from cya.routing.models import (
    MODULE_EQUIPMENT_MAINTENANCE,
    MODULE_INVENTORY,
    MODULE_KEYS,
    MODULE_PURCHASING,
    MODULE_VEHICLE_CHECKS,
    MODULE_VEHICLE_MAINTENANCE,
)

CORE = "core"
VEHICLE_CHECKS = MODULE_VEHICLE_CHECKS
INVENTORY = MODULE_INVENTORY
VEHICLE_MAINTENANCE = MODULE_VEHICLE_MAINTENANCE
EQUIPMENT_MAINTENANCE = MODULE_EQUIPMENT_MAINTENANCE
PURCHASING = MODULE_PURCHASING
logger = logging.getLogger(__name__)
# Before SPEC 16.0.0 the vehicle checks were "the vehicle checklist" (issue #367).
VEHICLE_CHECKLIST = VEHICLE_CHECKS
# SPEC §10.16 INT-1, §3.3a (issue #610): features that need both modules. Not a subscribable
# module (MODULE_KEYS): an agency never subscribes to it; it has it while it has both.
BOTH = "inventory+vehicle_checks"
COMBINED = MappingProxyType({BOTH: frozenset({INVENTORY, VEHICLE_CHECKS})})
# SPEC 19.0.0 TEN-7, MNT-9, MNT-10 (issue #805): records that several modules share. Not
# subscribable modules: an agency has the mark while it has at least one of the modules.
VEHICLE_RECORDS = "vehicle-records"
METER_READINGS = "meter-readings"
SUPPLIER_DIRECTORY = "supplier-directory"
ASSET_RECORDS = "asset-records"
# What both maintenance modules use: the core-owned pages and records of cya.maintenance.
MAINTENANCE = "maintenance"
CHECK_SETTINGS = "check-settings"
_check_settings_gate = None
SHARED = MappingProxyType(
    {
        VEHICLE_RECORDS: frozenset({VEHICLE_CHECKS, VEHICLE_MAINTENANCE, EQUIPMENT_MAINTENANCE}),
        METER_READINGS: frozenset({VEHICLE_CHECKS, VEHICLE_MAINTENANCE}),
        SUPPLIER_DIRECTORY: frozenset({INVENTORY, VEHICLE_MAINTENANCE, EQUIPMENT_MAINTENANCE}),
        ASSET_RECORDS: frozenset({INVENTORY, EQUIPMENT_MAINTENANCE}),
        MAINTENANCE: frozenset({VEHICLE_MAINTENANCE, EQUIPMENT_MAINTENANCE}),
        CHECK_SETTINGS: frozenset({VEHICLE_CHECKS, EQUIPMENT_MAINTENANCE}),
    }
)
MARKS = frozenset({CORE, *MODULE_KEYS, *COMBINED, *SHARED})

# What a module's own code provides and other modules use too (SPEC 19.0.0 MNT-9, issue #805). The
# module still registers the route or action; the mark here decides who has it.
SHARED_ROUTES = MappingProxyType(
    {
        "vehicle-admin-list": VEHICLE_RECORDS,
        "vehicle-admin": VEHICLE_RECORDS,
        "inventory-suppliers": SUPPLIER_DIRECTORY,
        "inventory-supplier": SUPPLIER_DIRECTORY,
        "maintenance-access": MAINTENANCE,
        "deficiency-configuration": CHECK_SETTINGS,
        "inspection-session-settings": CHECK_SETTINGS,
        "api-deficiency-configuration": CHECK_SETTINGS,
        "api-deficiency-category-configuration": CHECK_SETTINGS,
        "api-deficiency-severity-configuration": CHECK_SETTINGS,
        "api-deficiency-severity-reorder": CHECK_SETTINGS,
        "api-deficiency-acknowledgement-maximum": CHECK_SETTINGS,
        "api-deficiency-age-rule": CHECK_SETTINGS,
    }
)
SHARED_ACTIONS = MappingProxyType(
    {
        "manage_vehicles": VEHICLE_RECORDS,
        "set_inspection_resume_limit": CHECK_SETTINGS,
        "configure_deficiency_categories_severities": CHECK_SETTINGS,
        "configure_problem_limits": CHECK_SETTINGS,
    }
)

# Routes (URL names, and the one WebSocket route). The system-administration console and the
# contact intake and the in-app contact form are core: they belong to no agency.
CORE_ROUTES = frozenset(
    {
        "home",
        "web-manifest",
        "brand-icon",
        "administration",
        "administration-roles",
        "inventory-access",
        "administration-accounts",
        "administration-role-history",
        "mail-relay",
        "system-administrator-access",
        "sign-in",
        "sign-in-callback",
        "api-notifications",
        "api-notification-reads",
        "api-notification-preferences",
        "api-notification-policy",
        "api-notification-recipients",
        "api-notification-recipient-targets",
        "api-notification-failures",
        "expiry-warning-settings",
        "maintenance-access",
        "my-notifications",
        "sign-in-status",
        "sign-out",
        "system-admin-home",
        "system-admin-sign-in",
        "system-admin-callback",
        "system-admin-sign-out",
        "system-admin-add",
        "system-admin-deactivate",
        "system-admin-agencies",
        "system-admin-agency",
        "system-admin-server-mail",
        "system-admin-server-mail-save",
        "system-admin-server-mail-test",
        "system-admin-domain-add",
        "system-admin-domain-verify",
        "system-admin-domain-remove",
        "system-admin-agency-modules",
        "system-admin-agency-recover-administrator",
        "system-admin-offboarding-start",
        "system-admin-offboarding-cancel",
        "system-admin-provisioning",
        "system-admin-provisioning-submit",
        "system-admin-provisioning-cancel",
        "system-admin-provisioning-retry",
        "system-admin-troubleshoot",
        "system-admin-troubleshoot-open",
        "system-admin-troubleshoot-end",
        "system-admin-troubleshoot-access",
        "system-admin-troubleshoot-configuration",
        "system-admin-troubleshoot-vehicle",
        "system-admin-troubleshoot-user",
        "contact-intake",
        "contact",
        "system-admin-tickets",
        "system-admin-ticket",
        "system-admin-ticket-retention",
        "system-admin-ticket-classify",
        "system-admin-ticket-reply",
        "system-admin-ticket-reply-received",
        "system-admin-ticket-note",
        "system-admin-ticket-close",
        "system-admin-ticket-reopen",
        "system-admin-ticket-delete",
    }
)
COMBINED_REGISTRATIONS = registries.merged_mapping("COMBINED")
BOTH_ROUTES = frozenset(
    route for definition in COMBINED_REGISTRATIONS.values() for route in definition["routes"]
)

# Shared notification endpoints are core, but each event is owned by the module that produces it.
# Unknown event types fail closed so adding a producer requires an explicit module decision.
NOTIFICATION_MODULES = MappingProxyType(
    {
        "deficiency.assigned": VEHICLE_CHECKS,
        "deficiency.reopened_verification_added": VEHICLE_CHECKS,
        "deficiency.reopened_verification_invalidated": VEHICLE_CHECKS,
        "deficiency.reopened_by_administrator": VEHICLE_CHECKS,
        "deficiency.reopened_reported_in_error": VEHICLE_CHECKS,
        "deficiency.correction_notice": VEHICLE_CHECKS,
        "deficiency.extension_requested": VEHICLE_CHECKS,
        "deficiency.extension_decided": VEHICLE_CHECKS,
        "deficiency.deadline_overdue": VEHICLE_CHECKS,
        "deficiency.administrator_closed": VEHICLE_CHECKS,
        "check.supervisor_completion_voided": VEHICLE_CHECKS,
        "vehicle.status_changed": VEHICLE_CHECKS,
        "vehicle.status_change_requested": VEHICLE_CHECKS,
        "vehicle.status_request_decided": VEHICLE_CHECKS,
        "session.reopened": VEHICLE_CHECKS,
        "deficiency.reported": VEHICLE_CHECKS,
        "vehicle.check_due": VEHICLE_CHECKS,
        "vehicle_assignment.changed": VEHICLE_CHECKS,
        "vehicle_assignment.moved_off": VEHICLE_CHECKS,
        "vehicle.expiration_warning": VEHICLE_CHECKS,
        "seal_audit.selected": VEHICLE_CHECKS,
        "seal_audit.fulfilled": VEHICLE_CHECKS,
        **{event: module for event, module in registries.merged_set("NOTIFICATION_EVENTS").items()},
    }
)


# Events about checks and problems of assets, which no agency has until they open (SPEC §2.1d).
EQUIPMENT_CHECK_EVENTS = ("equipment_problem.", "equipment_asset.")


def notification_events(agency_id):
    """Visible event types for an agency; unknown event types are always hidden."""
    modules = agency_modules(agency_id)
    return frozenset(
        event
        for event, module in NOTIFICATION_MODULES.items()
        if has_module(modules, module)
        and (not event.startswith(EQUIPMENT_CHECK_EVENTS) or _equipment_checks_open())
    )


def current_notification_events():
    selection = selected()
    return notification_events(selection.agency_id) if selection is not None else frozenset()


# §3.3a: each permission action (cya.authorization.policy.POLICY). Notification settings are core
# (configure_notifications); the schedules, windows and thresholds part of the same §3.3 row is
# Ambulance checks (configure_schedules_thresholds_notifications).
CORE_ACTIONS = frozenset(
    {
        "manage_users_roles",
        "create_import_user_accounts",
        "set_auto_enrollment",
        "configure_notifications",
    }
)
REGISTERED_ACTIONS = registries.merged_set("ACTIONS")
INVENTORY_ACTIONS = frozenset(
    action for action, module in REGISTERED_ACTIONS.items() if module == INVENTORY
)
MAINTENANCE_ACTIONS = frozenset(
    action
    for action, module in REGISTERED_ACTIONS.items()
    if module in (VEHICLE_MAINTENANCE, EQUIPMENT_MAINTENANCE)
)
# §3.3a: "Map an inspection item to equivalent catalog items" needs both modules (INT-1).
BOTH_ACTIONS = frozenset(
    action for definition in COMBINED_REGISTRATIONS.values() for action in definition["actions"]
)
VEHICLE_CHECKS_ACTIONS = frozenset(
    {
        "record_check",
        "open_join_inspection_session",
        "rejoin_inspection_session",
        "end_inspection_session",
        "correct_check",
        "record_independent_check",
        "invalidate_others_check",
        "enter_own_paper_record",
        "enter_paper_record_for_others",
        "invalidate_paper_entry_batch",
        "invalidate_mistaken_normal_paper_check",
        "create_deficiency",
        "add_deficiency_photo",
        "remove_deficiency_photo",
        "purge_deficiency_photo",
        "link_unlink_deficiencies",
        "assign_deficiency_deadline",
        "update_external_dependency",
        "add_progress_note",
        "request_extension",
        "decide_extension",
        "expand_verification",
        "acknowledge_escalation",
        "complete_unable_inspect",
        "invalidate_unable_completion",
        "suspend_routine_checks",
        "close_deficiency_by_verification",
        "explicit_deficiency_close",
        "close_empty_scope_deficiency",
        "reported_in_error_by_correction",
        "request_ad_hoc_inspection",
        "set_vehicle_status",
        "draft_edit_template",
        "publish_template",
        "approve_stock_deviation",
        "approve_early_deviation_termination",
        "manage_item_alternate_names",
        "configure_schedules_thresholds_notifications",
        "export_saved_filters",
        "verify_break_reseal_kit_seal",
        "request_kit_audit",
        "manage_kit_audit_programs",
        "exempt_kit_audit",
        "manage_kit_assignment",
        "designate_sealable",
        "manage_kit_definitions",
        "import_configuration",
        "export_configuration",
        "set_configuration_keys",
        "manage_vehicle_positions",
        "bind_unbind_template",
        "duplicate_configuration",
        "regrade_deficiency_severity",
        "record_deficiency_correction",
        "assign_own_vehicle",
        "correct_vehicle_crew",
        "manage_vehicle_assignments",
        "view_current_crew",
        "view_vehicle_assignment_history",
    }
)

# Commands use an explicit owner when provided, otherwise their preparing application is marked.
# The mapping commands of §10.16 live in cya.inventory and name BOTH as their owner (issue #610).
COMMAND_APPS = MappingProxyType(
    {
        "cya.accounts": CORE,
        "cya.authorization": CORE,
        "cya.core": CORE,
        # A command on one subject names that module itself (MNT-9).
        "cya.maintenance": MAINTENANCE,
        "cya.notifications": CORE,
        "cya.routing": CORE,
        "cya.attention": VEHICLE_CHECKS,
        "cya.checklists": VEHICLE_CHECKS,
        "cya.checks": VEHICLE_CHECKS,
        "cya.conditions": VEHICLE_CHECKS,
        "cya.deficiencies": VEHICLE_CHECKS,
        "cya.inspections": VEHICLE_CHECKS,
        **registries.merged_set("APPS"),
        "cya.kits": VEHICLE_CHECKS,
        "cya.obligations": VEHICLE_CHECKS,
        "cya.odometer": VEHICLE_CHECKS,
        "cya.operations": VEHICLE_CHECKS,
        "cya.paper": VEHICLE_CHECKS,
        "cya.schedules": VEHICLE_CHECKS,
        "cya.seals": VEHICLE_CHECKS,
        # Test helpers that run commands of their own.
        "cya.testing": CORE,
        "cya.tests": CORE,
    }
)

# Recurring per-agency jobs (the commands for_agencies runs), by the work they produce. Delivery
# is a core job; its event-level filter pauses notices owned by an inactive module.
JOB_MODULES = MappingProxyType(
    {
        "deliver_notifications": CORE,
        # A shared digest may contain events from any installed module.
        "send_inventory_digests": CORE,
        # One job observes each subscribed maintenance module; either enables the shared worker.
        "notify_maintenance_due_alerts": MAINTENANCE,
        # Photo retention, purge propagation, restoration and orphan cleanup must continue
        # even after an agency ends Ambulance checks; these jobs enforce lifecycle obligations
        # on data the agency retains while the module is off (SPEC 16.5 PHO-7/8).
        "acknowledge_deficiency_photo_purges": CORE,
        "archive_deficiency_photos": CORE,
        "cleanup_purged_deficiency_photo_copies": CORE,
        "export_deficiency_photo_purges": CORE,
        # What the schedules of vehicles owe, and of assets once equipment checks are open.
        "generate_obligations": CHECK_SETTINGS,
        # Sessions about vehicles, and about assets once equipment checks are open.
        "close_inactive_sessions": CHECK_SETTINGS,
        "notify_check_due": VEHICLE_CHECKS,
        "notify_expiration_warnings": VEHICLE_CHECKS,
        # Overdue problems of vehicles, and of assets once equipment checks are open.
        "notify_overdue": CHECK_SETTINGS,
        "select_kit_audits": VEHICLE_CHECKS,
        "prune_closed_deficiency_photo_copies": CORE,
        "restore_open_deficiency_photo_copies": CORE,
        "sweep_deficiency_photo_orphans": CORE,
        **registries.merged_set("JOBS"),
    }
)
# Any other command for_agencies runs is an operator's deliberate command (migrations, audit and
# grant checks, records an operator keeps), run in every agency it names, whatever its modules.


def _route_marks():
    marks = {}
    for module, names in (
        (CORE, CORE_ROUTES),
        (BOTH, BOTH_ROUTES),
    ):
        for name in names:
            if name in marks:
                raise ValueError(f"route {name} has two module marks")
            marks[name] = SHARED_ROUTES.get(name, module)
    for name, module in registries.merged_set("ROUTES").items():
        if name in marks:
            raise ValueError(f"route {name} has two module marks")
        marks[name] = SHARED_ROUTES.get(name, module)
    return MappingProxyType(marks)


ROUTE_MODULES = _route_marks()


def route_module(route_name):
    """The module that owns the route, or None when it is unmarked (refused)."""
    return ROUTE_MODULES.get(route_name)


def action_module(action):
    """The module of a §3.3 action, or None when it is unmarked (permitted() then denies)."""
    if action in CORE_ACTIONS:
        return CORE
    if action in SHARED_ACTIONS:
        return SHARED_ACTIONS[action]
    if action in INVENTORY_ACTIONS | MAINTENANCE_ACTIONS:
        return REGISTERED_ACTIONS[action]
    if action in VEHICLE_CHECKS_ACTIONS:
        return VEHICLE_CHECKS
    if action in BOTH_ACTIONS:
        return BOTH
    return None


def command_module(prepare):
    """The module of a command, from its explicit owner or preparing application."""
    owner = getattr(prepare, "cya_module", None)
    if owner in MARKS:
        return owner
    name = getattr(prepare, "__module__", None) or ""
    parts = name.split(".")
    return COMMAND_APPS.get(".".join(parts[:2])) if len(parts) >= 2 else None


def job_module(command_name):
    """The module of a for_agencies command: a recurring job's, else core (an operator's)."""
    return JOB_MODULES.get(command_name, CORE)


# Subscriptions ----------------------------------------------------------------------------------

_bound = ContextVar("cya_agency_modules", default=None)
# Synthetic test organizations may need independent module selections in one job fixture.
_test_bound = ContextVar("cya_test_agency_modules_by_id", default=None)
# The test runner's agency has no routing row; tests choose its modules (default: Ambulance checks).
_test_modules = ContextVar("cya_test_agency_modules", default=frozenset({VEHICLE_CHECKS}))


def subscribed_modules(agency_id):
    """The modules the agency subscribes to now, read from the routing database."""
    from cya.routing.models import AgencyModuleChange

    latest = {}
    rows = (
        AgencyModuleChange.objects.using(ROUTING_ALIAS)
        .filter(agency_id=str(agency_id))
        .order_by("recorded_at", "id")
        .values_list("module", "subscribed")
    )
    for module, subscribed in rows:
        latest[module] = subscribed
    return frozenset(module for module, subscribed in latest.items() if subscribed)


def _test_agency_id():
    from cya.routing import context

    test = context._test_selection
    return test.agency_id if test is not None else None


def _is_test_agency(selection):
    return not selection.routed and selection.agency_id == _test_agency_id()


def agency_modules(agency_id):
    """The agency's modules: the bound set for this request or job, else read now."""
    agency_id = str(agency_id)
    test_bound = _test_bound.get()
    if test_bound is not None and agency_id in test_bound:
        return test_bound[agency_id]
    bound = _bound.get()
    if bound is not None and bound[0] == agency_id:
        return bound[1]
    if agency_id == _test_agency_id():
        return _test_modules.get()
    return subscribed_modules(agency_id)


def current_modules():
    """The selected agency's modules; none when no agency is selected."""
    selection = selected()
    if selection is None:
        return frozenset()
    if _is_test_agency(selection):
        return _test_modules.get()
    return agency_modules(selection.agency_id)


def resumed_at(agency_id, module_key):
    """When the agency subscribed to the module again after ending it, or None when it has had
    the module without a break, or does not have it now (SPEC TEN-7, OQ-98)."""
    found = breaks(agency_id, module_key)
    return found[-1][1] if found else None


def breaks(agency_id, module_key):
    """((when the agency ended the module, when it had it again), ...), the oldest first. The
    last one has None as its end when the agency does not have the module now."""
    from cya.routing.models import AgencyModuleChange

    found = []
    rows = (
        AgencyModuleChange.objects.using(ROUTING_ALIAS)
        .filter(agency_id=str(agency_id), module=module_key)
        .order_by("recorded_at", "id")
        .values_list("subscribed", "recorded_at")
    )
    for subscribed, recorded_at in rows:
        going_on = found and found[-1][1] is None
        if not subscribed and not going_on:
            found.append((recorded_at, None))
        elif subscribed and going_on:
            found[-1] = (found[-1][0], recorded_at)
    return tuple(found)


def current_resumed_at(module_key):
    """resumed_at for the selected agency; None for the test agency or with no agency. Jobs of
    the module create, generate and escalate nothing before this instant (OQ-98): nothing for
    the time the module was off."""
    selection = selected()
    if selection is None or _is_test_agency(selection):
        return None
    return resumed_at(selection.agency_id, module_key)


def current_breaks(module_key):
    """The breaks of the selected agency that are over; none for the test agency or with no
    agency."""
    selection = selected()
    if selection is None or _is_test_agency(selection):
        return ()
    return tuple(each for each in breaks(selection.agency_id, module_key) if each[1] is not None)


def has_module(modules, module_key):
    """Whether a set of subscribed modules provides the mark: a module when it is in the set,
    BOTH when every module it combines is (INT-1), a SHARED mark when at least one is. Core and
    unknown keys are not modules here."""
    if not isinstance(module_key, str):
        return False
    combined = COMBINED.get(module_key)
    if combined is not None:
        return combined <= frozenset(modules)
    shared = SHARED.get(module_key)
    if shared is not None:
        modules = frozenset(modules)
        if module_key == CHECK_SETTINGS:
            if VEHICLE_CHECKS in modules:
                return True
            if EQUIPMENT_MAINTENANCE not in modules:
                return False
            return _equipment_checks_open()
        return not shared.isdisjoint(modules)
    return module_key in MODULE_KEYS and module_key in modules


def set_check_settings_gate(gate):
    """Install the gate for Equipment-only shared settings; no callback means closed."""
    if not callable(gate):
        raise TypeError("the check-settings gate must be callable")
    global _check_settings_gate
    _check_settings_gate = gate


def _equipment_checks_open():
    """Read the one registered Equipment-checks release gate, failing closed by default."""
    return bool(_check_settings_gate is not None and _check_settings_gate())


def module_is_subscribed(module_key):
    """Whether the selected agency has the module, or both modules for BOTH. Unknown keys fail
    closed."""
    if module_key == CORE:
        return selected() is not None
    return has_module(current_modules(), module_key)


def available(module_key):
    """Core is available everywhere; a module only where the selected agency has it. None (an
    unmarked route, action or command) is never available."""
    return module_key == CORE or (module_key is not None and module_is_subscribed(module_key))


@contextmanager
def bind_agency_modules(agency_id):
    """Read the agency's modules once for a request or a job run, and use them throughout.

    A change takes effect at the agency's next request (TEN-7)."""
    agency_id = str(agency_id)
    modules = agency_modules(agency_id)
    token = _bound.set((agency_id, modules))
    try:
        yield modules
    finally:
        _bound.reset(token)


@contextmanager
def test_agency_modules(modules, *, agency_id=None):
    """Tests only: override modules for the runner agency or one specific organization."""
    selected_modules = frozenset(modules)
    if agency_id is None:
        token = _test_modules.set(selected_modules)
        reset = _test_modules.reset
    else:
        overrides = dict(_test_bound.get() or {})
        overrides[str(agency_id)] = selected_modules
        token = _test_bound.set(overrides)
        reset = _test_bound.reset
    try:
        yield
    finally:
        reset(token)


# Gates ------------------------------------------------------------------------------------------


def require_module(module_key):
    """Hide an unavailable module route with the same response as an unknown route."""

    def decorate(view):
        @wraps(view)
        def guarded(request, *args, **kwargs):
            if not module_is_subscribed(module_key):
                return HttpResponseNotFound()
            return view(request, *args, **kwargs)

        return guarded

    return decorate


class ModuleMiddleware:
    """Answer 404, as for an unknown page, for a route of a module the agency does not have.

    After AgencyMiddleware, so the agency is selected. A core route passes; an unmarked route is
    refused. System-administration and routing-only routes have no agency and are core.
    """

    sync_capable = True
    async_capable = False

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        selection = selected()
        if selection is None or _is_test_agency(selection):
            return self.get_response(request)
        with bind_agency_modules(selection.agency_id):
            return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        match = getattr(request, "resolver_match", None)
        module = route_module(match.url_name if match is not None else None)
        if module is None:
            return HttpResponseNotFound()
        if module != CORE and not module_is_subscribed(module):
            return HttpResponseNotFound()
        selection = selected()
        # A route needing both modules uses Inventory's access too (IAZ-2), so it waits for the
        # same bootstrap (issue #610).
        if (
            module in (INVENTORY, BOTH)
            and selection is not None
            and selection.routed
            and selection.offboarding_id is None
        ):
            try:
                from cya.authorization.inventory_bootstrap import (
                    ensure_inventory_access_bootstrap,
                    inventory_access_bootstrap_pending,
                )

                pending = inventory_access_bootstrap_pending(selection.agency_id)
            except Exception as exc:
                logger.error("Inventory access bootstrap unavailable (%s)", type(exc).__name__)
                return HttpResponse(
                    "Inventory access is unavailable. Contact an agency administrator.",
                    status=503,
                    content_type="text/plain; charset=utf-8",
                )
            if pending:
                from cya.view_as.context import guard_effect

                guard_effect("AGENCY_STATE_WRITE")
                try:
                    ensure_inventory_access_bootstrap(selection.agency_id)
                except Exception as exc:
                    logger.error("Inventory access bootstrap unavailable (%s)", type(exc).__name__)
                    return HttpResponse(
                        "Inventory access is unavailable. Contact an agency administrator.",
                        status=503,
                        content_type="text/plain; charset=utf-8",
                    )
        return None

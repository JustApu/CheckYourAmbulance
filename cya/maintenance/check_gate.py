"""Whether agencies have equipment checks yet (SPEC 22.0.0 §2.1d, issue #832).

Checklists, checks and problems of assets (§11.12) are built in parts. Until the last part opens
them (issue #845), no agency sees or reaches any of it. This is the one switch: ask it, and never
copy its answer.

- The groups *check equipment* and *manage checks* do not exist while it is closed
  (``access.module_groups``), so ``check_policy`` allows nothing and a command that asks it is
  refused.
- A page or a posted form is wrapped in ``equipment_checks_page`` and answers 404.
- A job, a list, a report or an email asks ``equipment_checks_open`` and leaves equipment checks
  out.
- The settings that both kinds of check share (``CHECK_SETTINGS`` in ``cya.routing.modules``) stay
  closed for an agency with only Equipment maintenance; ``cya.maintenance.apps`` registers this
  switch for them.

Tests open it with ``cya.testing.equipment_checks.open_equipment_checks``.
"""

from functools import wraps

from django.http import Http404, JsonResponse

_OPEN = False


def equipment_checks_open():
    return _OPEN


def equipment_checks_page(view):
    """Answer 404 for a page of equipment checks while they are not open."""

    @wraps(view)
    def gated(request, *args, **kwargs):
        if not equipment_checks_open():
            if request.method == "POST" and request.content_type == "application/json":
                return JsonResponse(
                    {"status": "REJECTED", "code": "CHECKS_UNAVAILABLE"}, status=404
                )
            raise Http404
        return view(request, *args, **kwargs)

    return gated

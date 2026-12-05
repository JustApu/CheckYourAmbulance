"""Release module availability gates (SPEC TEN-7; issue #367)."""

from functools import wraps

from django.http import HttpResponseNotFound

from cya.routing.context import selected

VEHICLE_CHECKLIST = "vehicle_checklist"
ALWAYS_SUBSCRIBED = frozenset({VEHICLE_CHECKLIST})


def module_is_subscribed(module_key):
    """Return whether the selected agency has a module available in this release.

    TEN-7 makes the vehicle checklist mandatory for every agency. There are no optional modules
    in this release, so unknown or future module keys fail closed.
    """
    return (
        isinstance(module_key, str)
        and selected() is not None
        and module_key in ALWAYS_SUBSCRIBED
    )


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

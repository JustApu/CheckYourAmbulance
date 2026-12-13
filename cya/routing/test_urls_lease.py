"""URLconf for cya.routing.test_commands lease tests only: a view that waits until released."""

import threading

from django.http import HttpResponse
from django.urls import path

ENTERED = threading.Event()
RELEASE = threading.Event()
# Set by the test once the fence is up; the view records whether it saw that while still
# running, i.e. while its request still held the lease.
FENCED = threading.Event()
SEEN = {}


def slow(request):
    ENTERED.set()
    RELEASE.wait(30)
    SEEN["fenced_during_view"] = FENCED.is_set()
    return HttpResponse("done")


urlpatterns = [path("slow/", slow, name="test-lease-slow")]

"""URLconf for cya.routing.test_commands lease tests only: a view that waits until released."""

import threading

from django.http import HttpResponse
from django.urls import path

ENTERED = threading.Event()
RELEASE = threading.Event()


def slow(request):
    ENTERED.set()
    RELEASE.wait(30)
    return HttpResponse("done")


urlpatterns = [path("slow/", slow)]

"""URLconf for cya.routing.tests.AsyncViewCheckTests only: one sync and three async views."""

from django.http import HttpResponse
from django.urls import include, path
from django.views import View


def sync_ok(request):
    return HttpResponse("ok")


async def direct_async(request):
    return HttpResponse("async")


class AsyncClassView(View):
    async def get(self, request):
        return HttpResponse("async")


inner = [path("inner-async/", direct_async)]

urlpatterns = [
    path("sync-ok/", sync_ok),
    path("direct-async/", direct_async),
    path("class-async/", AsyncClassView.as_view()),
    path("nested/", include(inner)),
]

"""Pages of the Purchasing module."""

from django.urls import path

from cya.purchasing import list_pages as pages

urlpatterns = [
    path("purchasing/", pages.home, name="purchasing"),
    path("purchasing/lists/<str:kind>/", pages.value_list, name="purchasing-list"),
    path("purchasing/lists/<str:kind>/new/", pages.new_value, name="purchasing-value-new"),
    path("purchasing/values/<uuid:value_id>/", pages.value, name="purchasing-value"),
]

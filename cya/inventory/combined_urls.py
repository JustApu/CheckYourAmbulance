"""Routes whose behavior requires both Inventory and Ambulance checks."""

from django.urls import path

from cya.inventory import item_catalog_map_views

urlpatterns = [
    path(
        "administration/item-names/<str:item_id>/catalog/",
        item_catalog_map_views.item_catalog_map,
        name="inspection-item-catalog-map",
    ),
]

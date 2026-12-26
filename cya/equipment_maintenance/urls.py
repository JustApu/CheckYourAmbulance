"""Pages of the Equipment maintenance module."""

from django.urls import path

from cya.equipment_maintenance import views

urlpatterns = [
    path("equipment-maintenance/", views.home, name="equipment-maintenance"),
]

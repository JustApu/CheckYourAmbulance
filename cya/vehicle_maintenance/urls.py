"""Pages of the Vehicle maintenance module."""

from django.urls import path

from cya.vehicle_maintenance import views

urlpatterns = [
    path("vehicle-maintenance/", views.home, name="vehicle-maintenance"),
]

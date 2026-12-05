from django.urls import path

from cya.live_updates.consumer import VehicleLiveConsumer
from cya.view_as.routes import mark_websocket_route

websocket_urlpatterns = [
    path(
        "ws/v1/vehicles/<uuid:vehicle_id>/live/",
        mark_websocket_route("vehicle-live-updates", VehicleLiveConsumer.as_asgi()),
        name="vehicle-live-updates",
    ),
]

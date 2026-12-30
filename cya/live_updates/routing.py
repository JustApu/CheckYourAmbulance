from django.urls import path

from cya.live_updates.consumer import AssetLiveConsumer, VehicleLiveConsumer
from cya.view_as.routes import mark_websocket_route

websocket_urlpatterns = [
    path(
        "ws/v1/assets/<uuid:asset_id>/live/",
        mark_websocket_route("asset-live-updates", AssetLiveConsumer.as_asgi()),
        name="asset-live-updates",
    ),
    path(
        "ws/v1/vehicles/<uuid:vehicle_id>/live/",
        mark_websocket_route("vehicle-live-updates", VehicleLiveConsumer.as_asgi()),
        name="vehicle-live-updates",
    ),
]

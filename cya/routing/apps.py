from django.apps import AppConfig


class RoutingConfig(AppConfig):
    name = "cya.routing"
    label = "cya_routing"

    def ready(self):
        from cya.routing import checks  # noqa: F401  (registers the system checks)

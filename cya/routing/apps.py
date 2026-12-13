from django.apps import AppConfig


class RoutingConfig(AppConfig):
    name = "cya.routing"
    label = "cya_routing"

    def ready(self):
        from cya.authorization import policy
        from cya.routing import checks  # noqa: F401  (registers the system checks)
        from cya.routing.modules import action_module, available

        # SPEC 16.0.0 §3.3a (issue #541): permitted() denies an action whose module the current
        # agency does not have.
        policy.set_module_gate(lambda action: available(action_module(action)))

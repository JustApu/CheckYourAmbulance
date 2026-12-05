from django.apps import AppConfig


class ViewAsConfig(AppConfig):
    name = "cya.view_as"
    label = "cya_view_as"

    def ready(self):
        from cya.view_as.effects import install

        install()

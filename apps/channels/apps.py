from django.apps import AppConfig


class ChannelsConfig(AppConfig):
    name = "apps.channels"
    label = "crm_channels"  # "channels" is the Django Channels package
    verbose_name = "Channels"

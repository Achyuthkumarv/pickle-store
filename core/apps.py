from django.apps import AppConfig
from django.db.models.signals import post_migrate


def sync_site(sender, app_config=None, using="default", apps=None, **kwargs):
    """Set the current Site (settings.SITE_ID) to settings.SITE_DOMAIN after every migrate, so
    sitemap.xml always lists the address the store is served at: dev, staging or production.
    Uses the migration state's models, as Django's own create_default_site does.
    https://docs.djangoproject.com/en/5.2/ref/signals/#post-migrate
    """
    from django.conf import settings

    try:
        site_model = (apps or app_config.apps).get_model("sites", "Site")
    except LookupError:
        return  # the sites framework isn't installed
    site_model.objects.using(using).update_or_create(
        pk=settings.SITE_ID,
        defaults={"domain": settings.SITE_DOMAIN, "name": settings.SITE_DOMAIN},
    )


class CoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "core"
    verbose_name = "Site content & settings"

    def ready(self):
        post_migrate.connect(sync_site, sender=self, dispatch_uid="core.sync_site")

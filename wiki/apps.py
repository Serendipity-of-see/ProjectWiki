"""Catalog rows have no revision workflow, so listen to their ORM writes."""

from django.apps import AppConfig
from django.db.models.signals import post_delete, post_save


class WikiConfig(AppConfig):
    name = "wiki"

    def ready(self):
        from .index_updates import catalog_changed
        from .models import Condition, Entity, Software

        # Django reports the proxy class when a Software instance is saved.
        for model in (Condition, Entity, Software):
            for signal in (post_save, post_delete):
                signal.connect(catalog_changed, sender=model, dispatch_uid="wiki.catalog_index")

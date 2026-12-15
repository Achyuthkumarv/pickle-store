"""Remove photo files when their catalog rows are deleted (after the transaction commits).

Signals: https://docs.djangoproject.com/en/5.2/ref/signals/#post-delete
"""

from django.db.models.signals import post_delete
from django.dispatch import receiver

from .models import Category, ProductImage, delete_files_after_commit


@receiver(post_delete, sender=ProductImage)
def delete_photo_files(sender, instance, **kwargs):
    delete_files_after_commit(
        instance.image.storage, [instance.image.name, instance.thumbnail.name]
    )


@receiver(post_delete, sender=Category)
def delete_category_image(sender, instance, **kwargs):
    delete_files_after_commit(instance.image.storage, [instance.image.name])

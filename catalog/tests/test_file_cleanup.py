"""Replaced or deleted photo files are removed from storage once the change is committed."""

from pathlib import Path

import pytest
from django.conf import settings
from django.db import transaction

from catalog.models import Product, ProductImage

from .factories import image_upload, make_category, make_image, make_product

pytestmark = pytest.mark.django_db


def exists(name):
    return (Path(settings.MEDIA_ROOT) / name).is_file()


def test_replacing_a_photo_deletes_the_old_files_after_commit(django_capture_on_commit_callbacks):
    photo = make_image(make_product())
    old = [photo.image.name, photo.thumbnail.name]

    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        photo.image = image_upload("new.jpg", size=(900, 900))
        photo.save()

    assert len(callbacks) == 1
    assert not any(exists(name) for name in old)
    assert exists(photo.image.name) and exists(photo.thumbnail.name)


def test_old_files_stay_until_the_transaction_commits():
    """Without a commit (the test transaction never commits) nothing is deleted yet."""
    photo = make_image(make_product())
    old = photo.image.name

    photo.image = image_upload("new.jpg", size=(900, 900))
    photo.save()

    assert exists(old)


def test_a_rolled_back_delete_keeps_the_files(django_capture_on_commit_callbacks):
    photo = make_image(make_product())
    pk = photo.pk

    with django_capture_on_commit_callbacks(execute=True):
        with pytest.raises(RuntimeError), transaction.atomic():
            photo.delete()
            raise RuntimeError("something failed after the delete")

    assert ProductImage.objects.filter(pk=pk).exists()
    assert exists(photo.image.name) and exists(photo.thumbnail.name)


def test_deleting_a_photo_deletes_its_files(django_capture_on_commit_callbacks):
    photo = make_image(make_product())
    names = [photo.image.name, photo.thumbnail.name]

    with django_capture_on_commit_callbacks(execute=True):
        photo.delete()

    assert not any(exists(name) for name in names)


def test_deleting_a_product_deletes_its_photo_files(django_capture_on_commit_callbacks):
    product = make_product()
    photos = [make_image(product), make_image(product)]
    names = [name for photo in photos for name in (photo.image.name, photo.thumbnail.name)]

    with django_capture_on_commit_callbacks(execute=True):
        Product.objects.get(pk=product.pk).delete()

    assert not any(exists(name) for name in names)


def test_files_still_used_by_another_row_are_kept(django_capture_on_commit_callbacks):
    product = make_product()
    first, second = make_image(product), make_image(product)
    shared = [first.image.name, first.thumbnail.name]
    ProductImage.objects.filter(pk=second.pk).update(image=shared[0], thumbnail=shared[1])

    with django_capture_on_commit_callbacks(execute=True):
        first.delete()

    assert all(exists(name) for name in shared)


def test_saving_without_a_new_file_deletes_nothing(django_capture_on_commit_callbacks):
    photo = make_image(make_product())

    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        photo.alt_text = "Jar of mango pickle"
        photo.save()

    assert callbacks == []
    assert exists(photo.image.name) and exists(photo.thumbnail.name)


def test_category_image_is_removed_when_replaced_cleared_or_deleted(
    django_capture_on_commit_callbacks,
):
    category = make_category("Veg pickles", image=image_upload("first.jpg", size=(400, 300)))
    first = category.image.name

    with django_capture_on_commit_callbacks(execute=True):
        category.image = image_upload("second.jpg", size=(400, 300))
        category.save()
    second = category.image.name
    assert not exists(first) and exists(second)

    with django_capture_on_commit_callbacks(execute=True):
        category.image = ""
        category.save()
    assert not exists(second)

    category.image = image_upload("third.jpg", size=(400, 300))
    category.save()
    third = category.image.name
    with django_capture_on_commit_callbacks(execute=True):
        category.delete()
    assert not exists(third)

"""ProductImage (and Category) uploads are resized with Pillow before they are stored."""

from io import BytesIO
from pathlib import Path

import pytest
from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image, ImageCms

from catalog.models import ProductImage

from .factories import image_upload, make_category, make_image, make_product

pytestmark = pytest.mark.django_db


def stored_files():
    root = Path(settings.MEDIA_ROOT)
    return sorted(str(path.relative_to(root)) for path in root.rglob("*") if path.is_file())


def open_stored(field_file):
    field_file.open("rb")
    try:
        image = Image.open(field_file)
        image.load()
        return image
    finally:
        field_file.close()


def test_upload_is_resized_and_a_thumbnail_is_made():
    photo = ProductImage.objects.create(
        product=make_product(), image=image_upload("big photo.jpg", size=(2000, 1500))
    )

    main, thumbnail = open_stored(photo.image), open_stored(photo.thumbnail)
    assert main.size == (1600, 1200)
    assert thumbnail.size == (600, 450)
    assert main.format == thumbnail.format == "JPEG"
    assert photo.image.name.startswith("products/") and photo.image.name.endswith(".jpg")
    assert photo.thumbnail.name.startswith("products/thumbs/")
    # Only the resized copies are stored, never the original upload.
    assert len(stored_files()) == 2


def test_small_images_are_not_enlarged():
    photo = ProductImage.objects.create(product=make_product(), image=image_upload(size=(300, 200)))

    assert open_stored(photo.image).size == (300, 200)
    assert open_stored(photo.thumbnail).size == (300, 200)


def test_phone_photos_are_turned_upright_from_their_exif_orientation():
    exif = Image.Exif()
    exif[0x0112] = 6  # Orientation: rotate 90 degrees clockwise to display
    upload = image_upload(size=(400, 200), exif=exif.tobytes())

    photo = ProductImage.objects.create(product=make_product(), image=upload)

    assert open_stored(photo.image).size == (200, 400)


def test_transparent_png_becomes_a_jpeg_on_white():
    upload = image_upload(
        "logo.png", size=(60, 60), fmt="PNG", mode="RGBA", colour=(200, 120, 40, 0)
    )  # fully transparent

    photo = ProductImage.objects.create(product=make_product(), image=upload)

    image = open_stored(photo.image)
    assert image.format == "JPEG" and image.mode == "RGB"
    assert min(image.getpixel((30, 30))) >= 250  # white, not black


def test_saving_again_without_a_new_file_does_not_reprocess():
    photo = make_image(make_product())
    names, files = (photo.image.name, photo.thumbnail.name), stored_files()

    photo.alt_text = "Jar of mango pickle"
    photo.save()

    photo.refresh_from_db()
    assert (photo.image.name, photo.thumbnail.name) == names
    assert stored_files() == files


def test_replacing_the_file_processes_the_new_upload():
    photo = make_image(make_product())
    old_name = photo.image.name

    photo.image = image_upload("new.jpg", size=(2400, 2400))
    photo.save()

    assert photo.image.name != old_name
    assert open_stored(photo.image).size == (1600, 1600)
    assert open_stored(photo.thumbnail).size == (600, 600)


def test_a_missing_thumbnail_is_rebuilt_on_save():
    photo = make_image(make_product())
    main_name = photo.image.name
    ProductImage.objects.filter(pk=photo.pk).update(thumbnail="")

    photo = ProductImage.objects.get(pk=photo.pk)
    photo.save()

    assert photo.image.name == main_name
    assert open_stored(photo.thumbnail).size == (600, 600)


def test_category_images_are_resized_too():
    data = BytesIO()
    Image.new("RGB", (3000, 2000), (60, 90, 40)).save(data, format="JPEG")
    upload = SimpleUploadedFile("category.jpg", data.getvalue(), content_type="image/jpeg")

    category = make_category("Veg pickles", image=upload)

    assert open_stored(category.image).size == (1200, 800)


def test_colour_profiles_are_kept():
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    upload = image_upload(size=(2000, 1500), icc_profile=profile)

    photo = ProductImage.objects.create(product=make_product(), image=upload)

    assert open_stored(photo.image).info.get("icc_profile") == profile
    assert open_stored(photo.thumbnail).info.get("icc_profile") == profile


def test_cmyk_photos_become_rgb_without_their_cmyk_profile():
    upload = image_upload("print.jpg", size=(800, 600), mode="CMYK", colour=(0, 100, 200, 0))

    photo = ProductImage.objects.create(product=make_product(), image=upload)

    image = open_stored(photo.image)
    assert image.mode == "RGB" and "icc_profile" not in image.info


def test_big_sideways_jpegs_are_decoded_small_and_turned_upright():
    """6400x3200 stored sideways (EXIF 6): decoded at half size, then rotated and resized."""
    exif = Image.Exif()
    exif[0x0112] = 6
    upload = image_upload(size=(6400, 3200), exif=exif.tobytes())

    photo = ProductImage.objects.create(product=make_product(), image=upload)

    assert open_stored(photo.image).size == (800, 1600)
    assert open_stored(photo.thumbnail).size == (300, 600)


def test_the_decoder_is_asked_for_a_smaller_image(monkeypatch):
    requested = []
    original_draft = Image.Image.draft

    def spy(self, mode, size):
        requested.append(size)
        return original_draft(self, mode, size)

    monkeypatch.setattr(Image.Image, "draft", spy)
    from PIL import JpegImagePlugin

    monkeypatch.setattr(JpegImagePlugin.JpegImageFile, "draft", spy)

    ProductImage.objects.create(product=make_product(), image=image_upload(size=(4000, 3000)))

    assert requested[0] == (3200, 2400)  # twice the 1600x1200 result

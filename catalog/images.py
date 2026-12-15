"""Resize uploaded photos with Pillow before they are stored.

Pillow APIs used (Pillow 12.3):
- Image.draft() lets the JPEG decoder shrink by 1/2, 1/4 or 1/8 while decoding, so a 48 MP phone
  photo never sits in memory at full size:
  https://pillow.readthedocs.io/en/stable/reference/Image.html#PIL.Image.Image.draft
- Image.thumbnail() keeps the aspect ratio and never enlarges:
  https://pillow.readthedocs.io/en/stable/reference/Image.html#PIL.Image.Image.thumbnail
- ImageOps.exif_transpose() turns phone photos upright:
  https://pillow.readthedocs.io/en/stable/reference/ImageOps.html#PIL.ImageOps.exif_transpose
- JPEG "quality", "optimize" and "icc_profile" save options (the colour profile is kept so
  Display P3 phone photos do not turn dull):
  https://pillow.readthedocs.io/en/stable/handbook/image-file-formats.html#jpeg-saving
"""

from io import BytesIO

from django.core.files.base import ContentFile
from PIL import Image, ImageOps

MAIN_MAX_SIZE = (1600, 1600)
THUMBNAIL_MAX_SIZE = (600, 600)
JPEG_QUALITY = 85
FLATTEN_BACKGROUND = (255, 255, 255)
ORIENTATION_TAG = 0x0112  # EXIF orientation; 5-8 mean the photo is stored sideways


def fitted_size(size, max_size):
    """The size Image.thumbnail(max_size) gives: aspect ratio kept, never enlarged."""
    width, height = size
    scale = min(max_size[0] / width, max_size[1] / height, 1)
    return max(1, round(width * scale)), max(1, round(height * scale))


def _decode_smaller(image, max_size):
    """Ask the JPEG decoder for about twice the final size (like thumbnail's reducing_gap=2)."""
    if image.format not in ("JPEG", "MPO"):
        return
    if image.getexif().get(ORIENTATION_TAG, 1) in (5, 6, 7, 8):
        max_size = (max_size[1], max_size[0])  # the stored pixels are rotated
    width, height = fitted_size(image.size, max_size)
    image.draft("RGB", (width * 2, height * 2))


def _to_rgb(image):
    """JPEG has no alpha channel: flatten transparent images onto white rather than black."""
    if image.mode == "RGB":
        return image
    if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        flattened = Image.new("RGB", rgba.size, FLATTEN_BACKGROUND)
        flattened.paste(rgba, mask=rgba.getchannel("A"))
        return flattened
    return image.convert("RGB")


def _jpeg(image, icc_profile):
    buffer = BytesIO()
    options = {"quality": JPEG_QUALITY, "optimize": True}
    if icc_profile:
        options["icc_profile"] = icc_profile
    image.save(buffer, format="JPEG", **options)
    return ContentFile(buffer.getvalue())


def jpeg_versions(file, *max_sizes):
    """Return one JPEG ContentFile per max size, in the order given: upright, RGB, never enlarged.

    `file` is anything Pillow can open (a path or a file object positioned at the start). The
    largest version is made first and each smaller one is resized from it, not from the original.
    """
    largest_first = sorted(
        range(len(max_sizes)), key=lambda i: max_sizes[i][0] * max_sizes[i][1], reverse=True
    )
    versions = [None] * len(max_sizes)
    with Image.open(file) as image:
        # An RGB colour profile stays valid after resizing; CMYK or grey profiles would not
        # match the RGB output, so those images are saved without one.
        icc_profile = image.info.get("icc_profile") if image.mode in ("RGB", "RGBA") else None
        _decode_smaller(image, max_sizes[largest_first[0]])
        ImageOps.exif_transpose(image, in_place=True)
        image = _to_rgb(image)
        for index in largest_first:
            image.thumbnail(max_sizes[index])
            versions[index] = _jpeg(image, icc_profile)
    return versions

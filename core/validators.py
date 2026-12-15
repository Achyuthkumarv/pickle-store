"""Checks for files the store owner uploads."""

import xml.etree.ElementTree as ET

from django.core.exceptions import ValidationError

MAX_FAVICON_BYTES = 100 * 1024
SVG_NAMESPACE = "{http://www.w3.org/2000/svg}"
# Elements and attributes that can run code or pull in other documents when an SVG is opened
# on its own (browsers run scripts in an SVG opened directly from /media/).
FORBIDDEN_ELEMENTS = {"script", "foreignobject", "iframe", "embed", "object", "handler"}


def _local(name):
    return name.rsplit("}", 1)[-1].lower()


def validate_favicon(upload):
    """A small PNG or a plain SVG: no scripts, event handlers, external links or entities."""
    if upload.size > MAX_FAVICON_BYTES:
        raise ValidationError("The icon must be smaller than 100 KB.")
    name = (upload.name or "").lower()
    upload.seek(0)
    data = upload.read()
    upload.seek(0)
    if name.endswith(".png"):
        if not data.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValidationError("This file is not a PNG image.")
        return
    if b"<!ENTITY" in data or b"<!DOCTYPE" in data.upper():
        raise ValidationError("SVG icons can't contain a DOCTYPE or entities.")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as error:
        raise ValidationError("This file is not a valid SVG image.") from error
    if root.tag not in (f"{SVG_NAMESPACE}svg", "svg"):
        raise ValidationError("This file is not an SVG image.")
    for element in root.iter():
        if _local(element.tag) in FORBIDDEN_ELEMENTS:
            raise ValidationError("SVG icons can't contain scripts or embedded documents.")
        for attribute, value in element.attrib.items():
            local = _local(attribute)
            if local.startswith("on"):
                raise ValidationError("SVG icons can't contain event handlers.")
            if local == "href" and not value.strip().startswith("#"):
                raise ValidationError("SVG icons can only link to parts of themselves.")
            if "javascript:" in value.lower().replace(" ", ""):
                raise ValidationError("SVG icons can't contain scripts.")

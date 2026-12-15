"""Create a demo catalogue: 2 categories, 8 pickles with 2-3 sizes each and one photo each.

Idempotent: rows are looked up by slug (and size), nothing existing is changed, and a product
that already has a photo gets no new one. `--refresh` instead resets the demo rows to the values
below and redraws the demo photos in place (the old files are removed after the commit); rows and
photos that are not part of the demo are never touched.
The photos are illustrated jars drawn by catalog/demo_art.py and saved through ProductImage, so
the normal resize/thumbnail path runs.
https://docs.djangoproject.com/en/5.2/howto/custom-management-commands/
"""

from decimal import Decimal

from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand
from django.db import transaction

from catalog import demo_art
from catalog.models import Category, Product, ProductImage, Variant

# REPLACE WITH CLIENT TEXT: demo catalogue for the client demo. The owner replaces these
# products, prices and descriptions in the admin before launch.

IMAGE_SIZE = 1200
# Demo photos are recognised by this alt text, so --refresh never replaces the owner's photos.
DEMO_PHOTO_ALT = "Illustration of a jar of "

VEG_STORAGE = (
    "Store in a cool, dry place away from sunlight. Always use a clean, dry spoon and keep "
    "the pieces covered with oil."
)
NON_VEG_STORAGE = (
    "Store in a cool, dry place and refrigerate after opening. Always use a clean, dry spoon."
)

CATEGORIES = [
    {
        "slug": "veg-pickles",
        "name": "Veg pickles",
        "description": "Mango, lemon, gongura and more, made in small batches.",
        "sort_order": 1,
    },
    {
        "slug": "non-veg-pickles",
        "name": "Non-veg pickles",
        "description": "Chicken and prawn, slow-cooked the traditional way.",
        "sort_order": 2,
    },
]

# Created in this order so that "newest first" lists the mango pickle first.
PRODUCTS = [
    {
        "slug": "prawn-pickle",
        "name": "Prawn Pickle",
        "label": "Prawn",
        "colour": (224, 115, 90),
        "category": "non-veg-pickles",
        "short_description": "Coastal-style prawns cooked in a tangy, spicy tamarind masala.",
        "description": (
            "Fresh prawns cleaned by hand, fried until crisp at the edges and folded into a "
            "tangy tamarind and red chilli masala. A coastal favourite with hot rice and ghee."
        ),
        "ingredients": (
            "Prawns, sesame oil, red chilli powder, tamarind, ginger, garlic, salt, "
            "mustard seeds, fenugreek, curry leaves."
        ),
        "shelf_life": "3 months from the date of packing",
        "is_veg": False,
        "spice_level": "hot",
        "variants": [("250 g", 250, "449", None, 12), ("500 g", 500, "849", None, 3)],
    },
    {
        "slug": "chicken-pickle",
        "name": "Chicken Pickle",
        "label": "Chicken",
        "colour": (138, 58, 34),
        "cloth": "mustard",
        "category": "non-veg-pickles",
        "short_description": "Tender boneless chicken, slow-fried and pickled in spiced oil.",
        "description": (
            "Boneless chicken marinated overnight, slow-fried in small batches and cured in "
            "sesame oil with ginger, garlic and our own garam masala. Rich, fiery and "
            "perfect with rice, rotis or dosa."
        ),
        "ingredients": (
            "Chicken, sesame oil, red chilli powder, ginger, garlic, lemon juice, salt, "
            "garam masala, curry leaves."
        ),
        "shelf_life": "3 months from the date of packing",
        "is_veg": False,
        "spice_level": "hot",
        "is_featured": True,
        "variants": [("250 g", 250, "399", "449", 16), ("500 g", 500, "749", None, 9)],
    },
    {
        "slug": "amla-pickle",
        "name": "Amla Pickle",
        "label": "Amla",
        "colour": (125, 138, 58),
        "category": "veg-pickles",
        "short_description": "Whole Indian gooseberries in a gentle, tangy masala.",
        "description": (
            "Plump amla steamed until tender, then pickled whole with mustard, fenugreek and "
            "a little red chilli. Tangy, gently spiced and full of flavour."
        ),
        "ingredients": (
            "Amla (Indian gooseberry), sesame oil, salt, red chilli powder, mustard seeds, "
            "fenugreek, turmeric, asafoetida."
        ),
        "shelf_life": "6 months from the date of packing",
        "is_veg": True,
        "spice_level": "medium",
        "variants": [
            ("250 g", 250, "189", None, 26),
            ("500 g", 500, "349", None, 14),
            ("1 kg", 1000, "649", None, 0),
        ],
    },
    {
        "slug": "red-chilli-pickle",
        "name": "Red Chilli Pickle",
        "label": "Red Chilli",
        "colour": (168, 42, 31),
        "cloth": "green",
        "category": "veg-pickles",
        "short_description": "Plump red chillies with mustard and lemon: for the brave.",
        "description": (
            "Fresh red chillies slit and cured with crushed mustard, fenugreek and lemon "
            "juice. Our hottest pickle, loved by everyone who likes a real kick."
        ),
        "ingredients": (
            "Red chillies, mustard seeds, fenugreek, lemon juice, salt, sesame oil, turmeric, "
            "asafoetida."
        ),
        "shelf_life": "6 months from the date of packing",
        "is_veg": True,
        "spice_level": "extra_hot",
        "variants": [("250 g", 250, "189", None, 22), ("500 g", 500, "359", None, 10)],
    },
    {
        "slug": "garlic-pickle",
        "name": "Garlic Pickle",
        "label": "Garlic",
        "colour": (237, 227, 200),
        "category": "veg-pickles",
        "short_description": "Whole garlic cloves in a tangy tamarind and chilli masala.",
        "description": (
            "Hand-peeled garlic cloves softened in sesame oil and simmered with tamarind, red "
            "chilli and roasted spices. Mellow, tangy and very more-ish."
        ),
        "ingredients": (
            "Garlic, sesame oil, tamarind, red chilli powder, salt, mustard seeds, fenugreek, "
            "turmeric."
        ),
        "shelf_life": "6 months from the date of packing",
        "is_veg": True,
        "spice_level": "medium",
        "is_featured": True,
        "variants": [("250 g", 250, "229", None, 28), ("500 g", 500, "429", None, 15)],
    },
    {
        "slug": "gongura-pickle",
        "name": "Gongura Pickle",
        "label": "Gongura",
        "colour": (62, 91, 42),
        "category": "veg-pickles",
        "short_description": "Sorrel leaves slow-cooked with red chillies and garlic.",
        "description": (
            "Tangy gongura (sorrel) leaves sauteed until jammy and ground with roasted red "
            "chillies, garlic and a tempering of mustard seeds. The pride of Andhra kitchens."
        ),
        "ingredients": (
            "Gongura (sorrel) leaves, sesame oil, red chillies, garlic, salt, mustard seeds, "
            "fenugreek, asafoetida."
        ),
        "shelf_life": "6 months from the date of packing",
        "is_veg": True,
        "spice_level": "hot",
        "is_featured": True,
        "variants": [
            ("250 g", 250, "209", None, 35),
            ("500 g", 500, "399", "449", 20),
            ("1 kg", 1000, "749", None, 4),
        ],
    },
    {
        "slug": "lemon-pickle",
        "name": "Lemon Pickle",
        "label": "Lemon",
        "colour": (233, 197, 58),
        "category": "veg-pickles",
        "short_description": "Sun-cured lemons in a tangy, mildly spiced masala.",
        "description": (
            "Juicy lemons quartered, salted and sun-cured for a fortnight before they meet "
            "the spices. Mildly spiced, bright and tangy: a family favourite."
        ),
        "ingredients": (
            "Lemons, salt, red chilli powder, fenugreek, mustard seeds, turmeric, asafoetida, "
            "sesame oil."
        ),
        "shelf_life": "6 months from the date of packing",
        "is_veg": True,
        "spice_level": "mild",
        "variants": [
            ("250 g", 250, "179", None, 30),
            ("500 g", 500, "329", None, 18),
            ("1 kg", 1000, "599", None, 8),
        ],
    },
    {
        "slug": "avakaya-mango-pickle",
        "name": "Avakaya Mango Pickle",
        "label": "Mango",
        "colour": (232, 150, 46),
        "category": "veg-pickles",
        "short_description": "Raw mango pieces in mustard, red chilli and sesame oil.",
        "description": (
            "Our signature avakaya: firm raw mangoes cut with the stone, tossed in freshly "
            "ground mustard and red chilli, and cured in sesame oil for three weeks. Bold, "
            "tangy and fiery, the way it is made in Andhra homes every summer."
        ),
        "ingredients": (
            "Raw mango, sesame oil, red chilli powder, mustard powder, salt, fenugreek, "
            "garlic, turmeric."
        ),
        "shelf_life": "6 months from the date of packing",
        "is_veg": True,
        "spice_level": "hot",
        "is_featured": True,
        "variants": [
            ("250 g", 250, "199", None, 40),
            ("500 g", 500, "379", None, 25),
            ("1 kg", 1000, "699", "799", 12),
        ],
    },
]


class Command(BaseCommand):
    help = "Create demo categories, products, sizes and jar photos (idempotent)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--refresh",
            action="store_true",
            help=(
                "Also reset existing demo rows to the values in this command and redraw the "
                "demo photos. Only rows and photos created by this command are touched."
            ),
        )

    def handle(self, *args, **options):
        self.refresh = options["refresh"]
        self.created = dict.fromkeys(["categories", "products", "sizes", "photos"], 0)
        self.updated = dict.fromkeys(self.created, 0)

        categories = {}
        for data in CATEGORIES:
            fields = {key: value for key, value in data.items() if key != "slug"}
            category = self._save("categories", Category, {"slug": data["slug"]}, fields)
            categories[category.slug] = category

        for index, data in enumerate(PRODUCTS):
            with transaction.atomic():
                product = self._save(
                    "products",
                    Product,
                    {"slug": data["slug"]},
                    {
                        "name": data["name"],
                        "category": categories[data["category"]],
                        "short_description": data["short_description"],
                        "description": data["description"],
                        "ingredients": data["ingredients"],
                        "shelf_life": data["shelf_life"],
                        "storage_instructions": VEG_STORAGE if data["is_veg"] else NON_VEG_STORAGE,
                        "is_veg": data["is_veg"],
                        "spice_level": data["spice_level"],
                        "is_featured": data.get("is_featured", False),
                        "is_active": True,
                    },
                )
                self._save_variants(product, data)
                self._save_photo(product, data, seed=index)

        def describe(counts):
            return ", ".join(f"{number} {kind}" for kind, number in counts.items())

        message = f"Demo catalogue ready. Created {describe(self.created)}."
        if self.refresh:
            message += f" Refreshed {describe(self.updated)}."
        self.stdout.write(self.style.SUCCESS(message))

    def _save(self, kind, model, lookup, fields):
        """get_or_create, or update_or_create with --refresh; counts what happened."""
        if self.refresh:
            obj, created = model.objects.update_or_create(**lookup, defaults=fields)
        else:
            obj, created = model.objects.get_or_create(**lookup, defaults=fields)
        if created:
            self.created[kind] += 1
        elif self.refresh:
            self.updated[kind] += 1
        return obj

    def _save_variants(self, product, data):
        for size_label, grams, price, compare_at, stock in data["variants"]:
            suffix = f"{grams // 1000}KG" if grams >= 1000 else str(grams)
            self._save(
                "sizes",
                Variant,
                {"product": product, "size_label": size_label},
                {
                    "weight_grams": grams,
                    "price": Decimal(price),
                    "compare_at_price": Decimal(compare_at) if compare_at else None,
                    "sku": f"{data['label'].upper().replace(' ', '-')}-{suffix}",
                    "stock": stock,
                    "is_active": True,
                },
            )

    def _save_photo(self, product, data, seed):
        demo_photos = product.images.filter(alt_text__startswith=DEMO_PHOTO_ALT)
        if product.images.exists() and not (self.refresh and demo_photos.exists()):
            return
        png = demo_art.jar_png(
            data["label"],
            data["colour"],
            size=IMAGE_SIZE,
            seed=seed,
            cloth=data.get("cloth", "red"),
        )
        photo = demo_photos.first() or ProductImage(product=product, is_primary=True)
        counts = self.updated if photo.pk else self.created
        photo.alt_text = f"{DEMO_PHOTO_ALT}{product.name.lower()}"
        # An unsaved file: ProductImage.save() stores only the resized JPEG and its thumbnail,
        # and removes the files it replaces once the transaction commits.
        photo.image = ContentFile(png, name=f"{product.slug}.png")
        photo.save()
        counts["photos"] += 1

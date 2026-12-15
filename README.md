# Pickle Store

[![CI](https://github.com/Achyuthkumarv/pickle-store/actions/workflows/ci.yml/badge.svg)](https://github.com/Achyuthkumarv/pickle-store/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
![Django 5.2 LTS](https://img.shields.io/badge/django-5.2%20LTS-0C4B33)
![PostgreSQL 17](https://img.shields.io/badge/postgresql-17-336791)

An online shop for a homemade pickle brand in India. Customers browse pickles, pick a size, pay
online through Razorpay or choose Cash on Delivery, and can optionally keep an account. The owner
runs the store from a customised Django admin at `/manage/`.

Built with Django 5.2 (LTS), PostgreSQL, server-rendered templates with plain CSS and a little
vanilla JavaScript, and Razorpay Standard Checkout.

**Where it's heading:** a store anyone can configure (books, oils, textiles or anything else)
from the admin: name, logo, theme, products and prices, with no code changes. The theme and
design system are done; store-type presets, richer variants and a setup wizard come next.

## What's inside

| App | What it does |
|---|---|
| `core` | Site configuration (store name, contact details, delivery and COD charges, FSSAI, analytics), policy pages, testimonials, contact form, sitemap, admin dashboard |
| `catalog` | Categories, products, sizes (variants) with price and stock, photos (resized on upload), shop listing with filters and search, product pages, customer reviews |
| `cart` | Cart for guests and customers, coupons, the one function that works out totals |
| `orders` | One-page checkout, orders and their status history, stock, emails, order tracking, invoices, the admin's order workflow |
| `payments` | Razorpay: payment page, signature checks, webhook, refunds |
| `accounts` | Email login, registration, password reset, saved addresses, order history |
| `notifications` | WhatsApp order updates (Meta's Cloud API): sending, retries, delivery status, customers' replies |

## Local setup

You need Python 3.12, PostgreSQL 14 or newer, and `uv` (or plain `venv` and `pip`).

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements-dev.txt
cp .env.example .env        # then fill in the values (see "Settings" below)
```

A PostgreSQL database for development can run in Docker:

```bash
docker compose -f docker-compose.dev.yml up -d
```

Then create the tables and the starting data:

```bash
.venv/bin/python manage.py migrate
.venv/bin/python manage.py seed_site            # site settings and the four policy pages
.venv/bin/python manage.py seed_demo            # 2 categories, 8 demo pickles with photos
.venv/bin/python manage.py createsuperuser      # asks for email and password
```

Every seed command can be run again safely: it only adds what is missing.

## Running

```bash
.venv/bin/python manage.py runserver
```

- Shop: http://localhost:8000
- Admin: http://localhost:8000/manage/

Emails (order confirmations, password resets, contact messages) print in the terminal while
`EMAIL_BACKEND` is the console backend.

## Tests and checks

```bash
.venv/bin/python manage.py check
.venv/bin/python manage.py makemigrations --check --dry-run
.venv/bin/ruff check . && .venv/bin/ruff format --check .
.venv/bin/pytest -q
```

Tests run against PostgreSQL (pytest-django creates a `test_` database), so the database user
needs permission to create databases. Tests never contact Razorpay.

## Settings

All settings come from environment variables, read from `.env` in development.
[.env.example](.env.example) lists every one of them with a comment.

| Variable | What it is for |
|---|---|
| `SECRET_KEY` | Django's signing key. Production refuses keys shorter than 32 characters. |
| `DEBUG` | `1` in development only. |
| `ALLOWED_HOSTS` | The host names the site answers to. |
| `DATABASE_URL` | `postgres://user:password@host:5432/name` |
| `SITE_URL` | The public address, e.g. `https://example.com`. Used in emails, sharing previews and the sitemap. |
| `SITE_DOMAIN` | Optional; defaults to the host of `SITE_URL`. Applied to the sitemap on every `migrate`. |
| `EMAIL_*`, `DEFAULT_FROM_EMAIL` | Email delivery. |
| `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET` | Razorpay API keys (test keys start `rzp_test_`). |
| `RAZORPAY_WEBHOOK_SECRET` | Any long random text; paste the same value when registering the webhook in Razorpay. |
| `NUM_PROXIES` | `0` locally, `1` behind nginx. Used to find the visitor's address for rate limits. |
| `WHATSAPP_*` | WhatsApp order updates; empty means off. |

Store details that the owner changes (store name, logo, phone, WhatsApp, FSSAI and GST numbers,
delivery charge, free-delivery threshold, Cash on Delivery, Google Analytics ID, announcement
bar, store open or closed, and the look and feel below) live in **Site configuration** in the
admin, not in settings.

## Look and feel

**Site configuration > Look and feel** sets the whole shop's appearance, emails included, with
no CSS changes:

- **Style**: Editorial, Classic, Modern or Warm. Picking one fills in the settings below.
- **Colours**: a primary, an accent and a neutral tint. `core/theme.py` expands each into a
  10-step scale and derives backgrounds, text, borders and the focus ring, adjusting text
  colours until they meet WCAG contrast. The page warns when button text can't be made readable.
- **Fonts**: four self-hosted pairings (`static/fonts/`, SIL Open Font License; no Google Fonts
  request).
- **Corners** (sharp, soft, round), **light, dark or the visitor's setting**, and **animation**
  (off, subtle, lively). Visitors who ask their device for less motion get none.
- **Browser tab icon** and a **logo for dark backgrounds**. Without an icon, the store's first
  letter on the primary colour is used (`/favicon.svg`).

The generated CSS is written into each page's `<head>` and cached.

## Payments in test mode

With `rzp_test_` keys no real money moves. On the payment page use:

- Card `4100 2800 0000 1007`, any future expiry, any CVV, then **Success** on the demo bank page.
- UPI `success@razorpay` or `failure@razorpay`, if UPI is enabled on the Razorpay account.

Razorpay confirms payments to `/payments/razorpay/webhook/`. It needs a public HTTPS address, so
it can only be registered once the site is deployed. Register it with the events
`payment.captured`, `order.paid`, `payment.failed`, `refund.processed` and `refund.failed`.

## Useful commands

| Command | What it does |
|---|---|
| `setup_staff_group --add EMAIL` | Creates the "Store staff" group (orders, stock, messages, reviews; no refunds or settings) and adds that user to it. |
| `expire_pending_orders --hours 48` | Cancels online orders left unpaid, after checking Razorpay for a late payment. |
| `purge_carts --days 30` | Deletes guest carts nobody has touched for that many days. |
| `send_whatsapp_updates` | Retries WhatsApp updates that hit a temporary problem; run it every five minutes from cron. |
| `fetch_fonts` | Rebuilds `static/fonts/` from Google Fonts' repository (needs `requirements-dev.txt`). Only needed to change or update the fonts; the files are in the repository. |

## Customer notifications

Every customer gets emails: order confirmed, shipped (with courier and tracking number),
cancelled, and refund made; the store gets a new-order alert and contact form messages.

Customers who tick "Send me order updates on WhatsApp" at checkout also get those four updates
on WhatsApp, once the store has WhatsApp set up and switched on (Site configuration > WhatsApp
order updates). It needs a WhatsApp Business account with four approved message templates
(order confirmed, shipped, cancelled, refunded). Messages customers send back are emailed to
the store and listed in the admin.

## Where things are stored

- Product photos, category images and the logo are files in `media/`, which is not part of the
  code. Production keeps them on a server volume that must be backed up with the database.
- CSS, JavaScript, icons and fonts are in `static/`. Each font folder has its licence
  (`OFL.txt`); `static/fonts/fonts.json` records where every file came from.

## Search engines and sharing

- `/sitemap.xml` lists the pages customers can see; `/robots.txt` points to it.
- Every page has a canonical link and sharing previews (WhatsApp, Facebook).
- Product pages include schema.org product data with the price range, stock and rating.
- Cart, checkout, account and order pages are marked "noindex".

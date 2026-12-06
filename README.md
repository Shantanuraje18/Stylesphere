# Stylesphere

Fashion e-commerce storefront with a fail-safe **Virtual Try-On**, built on Flask + SQLite.

**Designed & Built by Shantanuraje Chandrakant Nimbalkar**

## Quick start

```bash
python -m venv venv
venv\Scripts\activate            # Windows   (macOS/Linux: source venv/bin/activate)
pip install -r requirements.txt
python app.py                    # http://127.0.0.1:5000
```

Python 3.10-3.12 is recommended (MediaPipe has no wheels for 3.13 yet; the app still runs there, using the Tier 3 fallback).
The database, demo users and 20 products are created automatically on first run.

| Role  | Username | Password   |
|-------|----------|------------|
| Admin | `admin`  | `Admin@123` |
| User  | `demo`   | `Demo@123`  |

Change the admin password from **Account > Change password** (or set `ADMIN_PASSWORD` in `.env` before the first run).

## Virtual try-on (`/tryon`)

`POST /api/tryon/process` runs three layers; if one fails the next takes over silently, so the user never sees an error.

1. **Sanitizer** - JPG/PNG/WEBP/HEIC/BMP/GIF, EXIF rotation fix, RGBA/palette/CMYK/16-bit to RGB, downscale to 1024 px. Unreadable files fall back to the demo model with a notice. Garment photos are background-stripped with `rembg` (U2-Net), cleaned (specks, pin-holes, halo, feather) and cached in `static/uploads/garments_clean/`. If `rembg` or its model can't be loaded (e.g. offline) an OpenCV GrabCut cutout is used, and failing that a generated garment in the product colour.
2. **Tier 1 - AI diffusion** (optional): set `VTON_API_TOKEN` in `.env`. Sends person + garment to an IDM-VTON endpoint (Replicate by default, 45 s timeout, circuit-breaker after 3 failures). Any failure falls through to Tier 2.
3. **Tier 2 - pose-guided warp** (default): MediaPipe Pose (`min_detection_confidence=0.35`) finds shoulders (11, 12) and hips (23, 24); the garment is perspective-warped (`cv2.getPerspectiveTransform`) with tilt, alpha-blended with feathered edges and a soft shadow. It retries rotated 90/180 degrees for sideways photos, estimates the hips for cropped/seated shots, and widens for side-on poses.
4. **Tier 3 - smart fallback** (always works): if no pose is found, the outfit is placed on a face-anchored (OpenCV Haar) or centred upper-torso position and the **Fine-tune** studio opens: drag, size, rotate, opacity sliders, a before/after slider and *Save this look*.

Also: outfit-switch thumbnails (re-use your photo; pose is cached), **Download final look** (`/tryon/download/<file>`), **Add this outfit to cart**, live camera + phone camera capture, and an automatic cleanup of temporary photos/results older than 1 hour.

## Gmail notifications

1. Google Account > Security > turn on 2-Step Verification > **App passwords** > create one.
2. Copy `.env.example` to `.env` and set `MAIL_USERNAME`, `MAIL_APP_PASSWORD`, `ADMIN_EMAIL`.

Emails sent (SMTP SSL 465, in a background thread): contact form -> admin + acknowledgement; checkout -> receipt to customer + "New Order Alert" to admin; admin status change -> customer. Without credentials nothing breaks - emails are skipped and every attempt appears in **Admin > Email log**.

## Project layout

```
app.py              Flask app, SQLite schema + seeding, auth, cart/checkout, try-on engine, admin, Gmail
requirements.txt    pinned, conflict-free dependency set
.env / .env.example configuration
templates/          base, index, shop, cart, checkout, orders, contact, tryon, login, register, account, about, blog, admin, error
static/css, js      style.css, app.js, tryon.js
static/images/      logo.png, boy_image.png (demo model), shirt1.png, shirt2.png, hero_*.jpg
static/uploads/     tryon_user, tryon_out (auto-cleaned), garments_clean (cache), garments_src, products
```

## What replaced the 58 original files

`point 1-11`, `point101`, `home page(1)`, `style-sphere/*` -> `/` · `shop now`, `shop now(9)`, `product`, `product(3)`, `gallary(5)`, `galary mens/women/kids`, `disscount` -> `/shop` (category + sale filters) · `cart 1`, `cart(8)`, `caart (1)`, `ship 1`, `shoping 1`, `buy now`, `buy-now` -> `/cart`, `/checkout` · `login 1`, `index`(login), `login-user-page`, `creat login page` -> `/login`, `/register` · `account 1/2` -> `/account` · `admin*`, `product-admin`, `message-admin` -> `/admin` · `order-conferm` -> `/orders` · `tryon.html` -> `/tryon` · about/blog/contact -> `/about`, `/blog`, `/contact`. Hard-coded `C:\Users\...` paths became `/static/images/...`; `localStorage` carts, users, orders and admin data now live in SQLite with hashed passwords and CSRF-protected forms.

## Honest notes

- **Tier 1 is untested against the live service** (needs your paid token); it is isolated so it can't break anything. Check the model version in `.env.example` if Replicate has updated it.
- The try-on overlays the garment; a very different shirt under it can still peek at the edges. Fine-tune fixes most cases.
- Seeded product photos are hot-linked from third-party sites and may disappear. Photos showing a *model wearing* the item are detected and replaced by a colour-matched garment for try-on. For exact looks, upload a flat-lay garment image per product in **Admin > Products**.
- Payment is recorded on the order only; no gateway is integrated.
- Live camera needs HTTPS or `localhost`; on a phone over plain HTTP use **Take photo**.
- `python app.py` runs Flask's dev server (single process). For production use one worker, e.g. `gunicorn -w 1 --threads 8 app:app`.

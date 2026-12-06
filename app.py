#!/usr/bin/env python3
"""
Stylesphere - fashion e-commerce with a fail-safe, 3-tier Virtual Try-On.

Designed & Built by Shantanuraje Chandrakant Nimbalkar

Run:  pip install -r requirements.txt  &&  python app.py
"""
import base64
import hashlib
import html
import io
import json
import logging
import os
import re
import secrets
import smtplib
import sqlite3
import ssl
import threading
import time
import uuid
from collections import OrderedDict
from contextlib import contextmanager
from datetime import datetime, timedelta
from email.message import EmailMessage
from functools import wraps
from pathlib import Path
from urllib.parse import urljoin, urlparse

import cv2
import numpy as np
from dotenv import load_dotenv
from flask import (Flask, abort, flash, g, jsonify, redirect, render_template,
                   request, send_file, session, url_for)
from PIL import Image, ImageDraw, ImageFilter, ImageOps
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

# HEIC / HEIF / AVIF support is optional: the app still runs without it.
try:
    import pillow_heif
    pillow_heif.register_heif_opener()
    HEIF_OK = True
except Exception:  # pragma: no cover
    HEIF_OK = False

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("stylesphere")

DEVELOPER = "Shantanuraje Chandrakant Nimbalkar"
CREDIT = f"Designed & Built by {DEVELOPER}"

# =============================================================================
# CONFIG
# =============================================================================
BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def env(name, default=""):
    return (os.getenv(name) or default).strip()


STATIC_DIR = BASE_DIR / "static"
UPLOADS = STATIC_DIR / "uploads"
DIR_USER = UPLOADS / "tryon_user"          # sanitised user photos (auto-cleaned)
DIR_OUT = UPLOADS / "tryon_out"            # finished looks      (auto-cleaned)
DIR_GARMENTS = UPLOADS / "garments_clean"  # background-stripped garment cache
DIR_GSRC = UPLOADS / "garments_src"        # downloaded product photos
DIR_PRODUCTS = UPLOADS / "products"        # admin-uploaded product images
for _d in (DIR_USER, DIR_OUT, DIR_GARMENTS, DIR_GSRC, DIR_PRODUCTS):
    _d.mkdir(parents=True, exist_ok=True)

DB_PATH = env("DATABASE_PATH", str(BASE_DIR / "stylesphere.db"))
MAX_SIDE = 1024                     # try-on images are downscaled to this
TEMP_MAX_AGE = 3600                 # temp user photos/results live 1 hour
Image.MAX_IMAGE_PIXELS = 120_000_000

ORDER_STATUSES = ["Pending", "Confirmed", "Shipped", "Delivered", "Cancelled"]
PAYMENT_METHODS = ["Cash on Delivery", "UPI", "Credit Card", "Debit Card", "Net Banking"]


def _load_secret_key():
    key = env("SECRET_KEY")
    if key and not key.startswith("change-me"):
        return key
    f = BASE_DIR / ".secret_key"
    if f.exists():
        return f.read_text().strip()
    key = secrets.token_hex(32)
    try:
        f.write_text(key)
    except OSError:
        pass
    return key


app = Flask(__name__, static_folder=str(STATIC_DIR), template_folder=str(BASE_DIR / "templates"))
app.config.update(
    SECRET_KEY=_load_secret_key(),
    MAX_CONTENT_LENGTH=25 * 1024 * 1024,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=timedelta(days=30),
    TEMPLATES_AUTO_RELOAD=True,
)

# =============================================================================
# DATABASE
# =============================================================================
SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT NOT NULL UNIQUE COLLATE NOCASE,
  email TEXT NOT NULL DEFAULT '' COLLATE NOCASE,
  password_hash TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'user',
  full_name TEXT NOT NULL DEFAULT '',
  phone TEXT NOT NULL DEFAULT '',
  address TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS products(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  price INTEGER NOT NULL,
  mrp INTEGER NOT NULL DEFAULT 0,
  category TEXT NOT NULL DEFAULT 'men',
  garment_type TEXT NOT NULL DEFAULT 'top',
  description TEXT NOT NULL DEFAULT '',
  image_url TEXT NOT NULL DEFAULT '',
  garment_image TEXT NOT NULL DEFAULT '',
  color TEXT NOT NULL DEFAULT '#444444',
  tryon_enabled INTEGER NOT NULL DEFAULT 1,
  active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS cart_items(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  cart_key TEXT NOT NULL,
  product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
  qty INTEGER NOT NULL DEFAULT 1,
  UNIQUE(cart_key, product_id)
);
CREATE TABLE IF NOT EXISTS orders(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
  name TEXT NOT NULL, email TEXT NOT NULL, phone TEXT NOT NULL DEFAULT '',
  address TEXT NOT NULL DEFAULT '',
  payment_method TEXT NOT NULL DEFAULT 'Cash on Delivery',
  total INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'Pending',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS order_items(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
  product_id INTEGER, name TEXT NOT NULL, price INTEGER NOT NULL,
  qty INTEGER NOT NULL DEFAULT 1, image_url TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS contact_messages(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL, email TEXT NOT NULL, message TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS email_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  to_addr TEXT, subject TEXT, status TEXT, detail TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""

# (name, price, mrp, category, garment_type, remote_or_local_image, local_garment, colour, description)
SEED_PRODUCTS = [
    ("Classic Black Tee", 799, 1199, "men", "top", "/static/images/shirt1.png", "/static/images/shirt1.png", "#151515", "Soft combed-cotton crew neck in solid black."),
    ("Classic White Tee", 699, 999, "men", "top", "/static/images/shirt2.png", "/static/images/shirt2.png", "#f2f2f2", "Everyday white crew-neck tee with a relaxed fit."),
    ("Casual Shirt", 1299, 1999, "men", "top", "https://tse4.mm.bing.net/th/id/OIP.2NmFM7sTwUn3dQaPiRob3wAAAA?pid=Api&P=0&h=180", "", "#5b84b1", "Easy casual shirt for weekends and office Fridays."),
    ("Formal Shirt", 1299, 1899, "men", "top", "https://media-us.landmarkshops.in/cdn-cgi/image/h=831,w=615,q=85,fit=cover/lifestyle/1000013513646-Beige-Beige-1000013513646_05-2100.jpg", "", "#d8c9b0", "Crisp beige formal shirt that pairs with everything."),
    ("Denim Jeans", 1899, 2799, "men", "bottom", "https://5.imimg.com/data5/SELLER/Default/2021/7/KM/YH/MJ/2325220/stylox-men-blue-slim-fit-stretchable-jeans-1000x1000.jpg", "", "#2f4f7f", "Slim-fit stretch denim in classic blue."),
    ("Leather Jacket", 3499, 4999, "men", "jacket", "https://5.imimg.com/data5/ECOM/Default/2023/1/CX/BZ/VY/61819412/o1cn01jyzzgu22dxtp5sfzh-2215039877143-0-cib-500x500.jpg", "", "#2b2323", "Statement leather jacket with a clean zip front."),
    ("Casual Jacket", 2499, 3499, "men", "jacket", "https://tse4.mm.bing.net/th/id/OIP.oEuZiaaB6RHH5KNMNynq9QHaHa?pid=Api&P=0&h=180", "", "#6b4a2b", "Lightweight everyday jacket for cooler evenings."),
    ("Ethnic Kurta Set", 1999, 2999, "men", "dress", "https://i0.wp.com/shaadiwish.com/blog/wp-content/uploads/2021/10/pastel-kurta-pajama.jpg", "", "#cdb8e0", "Pastel kurta pajama for festive occasions."),
    ("Summer Cord Set", 999, 1499, "women", "top", "https://i.ytimg.com/vi/qo5u1fRPOdw/oardefault.jpg", "", "#e9c46a", "Breezy two-piece cord set for hot days."),
    ("Summer Dress", 1499, 2199, "women", "dress", "https://i.pinimg.com/originals/73/6c/d5/736cd5394c992967d4ceb8999f72ca0a.jpg", "", "#f08a9b", "Flowy summer dress with a flattering fit."),
    ("Party Gown", 3299, 4999, "women", "dress", "https://tse3.mm.bing.net/th/id/OIP.l2WjQ03AE__Fdw97fkafpAHaLH?pid=Api&P=0&h=180", "", "#7a1f3d", "Floor-sweeping gown for weddings and parties."),
    ("Casual Top", 899, 1399, "women", "top", "https://i.pinimg.com/originals/17/4d/a0/174da01736947bfeec6bc4e8476d108f.jpg", "", "#9fc5a8", "Light, comfortable top for daily wear."),
    ("Ethnic Wear", 2199, 3299, "women", "dress", "https://1.bp.blogspot.com/-vQFPiOQXHbQ/V0caZ-OjqbI/AAAAAAAACaw/SaZ65E_fmp0if3NlQ4ZEc5a7Bu9U-LVlwCLcB/s1600/best-ethnic-wear-for-women-rampdiary-7.jpg", "", "#c1440e", "Elegant ethnic outfit for festive days."),
    ("Western Wear", 1499, 2199, "women", "top", "https://ehotbuzz.com/wp-content/uploads/2022/07/slide1.jpg", "", "#3a3a5c", "Modern western-style top."),
    ("Girl Jacket", 1499, 2299, "kids", "jacket", "http://www.carters.com/dw/image/v2/AAMK_PRD/on/demandware.static/-/Sites-carters_master_catalog/default/dw3b2ed3c3/productimages/C2167202.jpg", "", "#d96c8a", "Warm, cosy jacket for girls."),
    ("Boys T-Shirt", 699, 999, "kids", "top", "https://img2.exportersindia.com/product_images/bc-full/dir_120/3583846/baby-boy-t-shirts-1476859336-2485893.jpeg", "", "#3d8fd1", "Soft cotton tee for active boys."),
    ("Girls Dress", 1299, 1899, "kids", "dress", "https://i5.walmartimages.com/seo/HOMADLES-Teen-Girls-Dress-Long-Sleeve-Casual-Print-Gradient-Roundneck-Soft-Comfortable-Layered-Fashion-Girls-Clothing-Princess-Dress-Red-9-T_d91bb7e5-0d3d-4958-84c7-5a9c292d86af.38407b82c81fae19c93bddff1d2842d4.jpeg", "", "#c0392b", "Long-sleeve layered dress for girls."),
    ("Kids Hoodie", 1099, 1599, "kids", "jacket", "https://tse3.mm.bing.net/th/id/OIP.PEjlhPFnSTcykQXRI2vCCwHaHa?pid=Api&P=0&h=180", "", "#e07b39", "Fleece hoodie that keeps kids warm."),
    ("Traditional Wear", 1799, 2599, "kids", "dress", "https://tse1.mm.bing.net/th/id/OIP.Lz1ReKSkfYQ-aAJVVWBHLAHaEn?pid=Api&P=0&h=180", "", "#e6b422", "Traditional outfit for festivals and functions."),
    ("Accessories Combo", 799, 1199, "accessories", "top", "https://www.thefashionisto.com/wp-content/uploads/2019/05/Mens-Fashion-Accessories.jpg", "", "#777777", "Everyday accessories bundle."),
]


def connect_db():
    con = sqlite3.connect(DB_PATH, timeout=15)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    return con


def get_db():
    if "db" not in g:
        g.db = connect_db()
    return g.db


@app.teardown_appcontext
def _close_db(_exc):
    con = g.pop("db", None)
    if con is not None:
        con.close()


def q(sql, args=(), one=False):
    rows = get_db().execute(sql, args).fetchall()
    if one:
        return rows[0] if rows else None
    return rows


def ex(sql, args=()):
    db = get_db()
    cur = db.execute(sql, args)
    db.commit()
    return cur


@contextmanager
def standalone_db():
    """Connection for background threads (no Flask context)."""
    con = connect_db()
    try:
        yield con
        con.commit()
    finally:
        con.close()


def init_db():
    with standalone_db() as con:
        try:
            con.execute("PRAGMA journal_mode=WAL")
        except sqlite3.DatabaseError:
            pass
        con.executescript(SCHEMA)
        admin_email = env("ADMIN_EMAIL") or env("MAIL_USERNAME") or "admin@stylesphere.local"
        if not con.execute("SELECT 1 FROM users LIMIT 1").fetchone():
            con.execute(
                "INSERT INTO users(username,email,password_hash,role,full_name) VALUES(?,?,?,?,?)",
                ("admin", admin_email, generate_password_hash(env("ADMIN_PASSWORD", "Admin@123")), "admin", "Store Admin"))
            con.execute(
                "INSERT INTO users(username,email,password_hash,role,full_name,phone,address) VALUES(?,?,?,?,?,?,?)",
                ("demo", "demo@stylesphere.local", generate_password_hash("Demo@123"), "user", "Demo Customer",
                 "+91 90000 00000", "Warje Malwadi, Pune, Maharashtra"))
        if not con.execute("SELECT 1 FROM products LIMIT 1").fetchone():
            for (name, price, mrp, cat, gtype, img, gimg, color, desc) in SEED_PRODUCTS:
                con.execute(
                    "INSERT INTO products(name,price,mrp,category,garment_type,description,image_url,garment_image,color,tryon_enabled)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (name, price, mrp, cat, gtype, desc, img, gimg, color, 0 if cat == "accessories" else 1))


# =============================================================================
# SECURITY HELPERS (CSRF, auth)
# =============================================================================
def csrf_token():
    if "_csrf" not in session:
        session["_csrf"] = secrets.token_urlsafe(24)
    return session["_csrf"]


@app.before_request
def _csrf_protect():
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        sent = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token", "")
        if not sent or not secrets.compare_digest(sent, session.get("_csrf", "")):
            if request.path.startswith("/api/"):
                return jsonify(ok=False, message="Session expired - please refresh the page."), 400
            flash("Your session expired. Please try again.", "error")
            return redirect(request.referrer or url_for("index"))


def current_user():
    if "user" not in g:
        uid = session.get("uid")
        g.user = q("SELECT * FROM users WHERE id=?", (uid,), one=True) if uid else None
        if uid and g.user is None:
            session.pop("uid", None)
    return g.user


def is_safe_next(target):
    if not target:
        return False
    ref, test = urlparse(request.host_url), urlparse(urljoin(request.host_url, target))
    return test.scheme in ("http", "https") and ref.netloc == test.netloc


def login_required(fn):
    @wraps(fn)
    def wrapper(*a, **kw):
        if not current_user():
            if request.path.startswith("/api/"):
                return jsonify(ok=False, message="Please log in first."), 401
            flash("Please log in to continue.", "info")
            return redirect(url_for("login", next=request.full_path.rstrip("?")))
        return fn(*a, **kw)
    return wrapper


def admin_required(fn):
    @wraps(fn)
    def wrapper(*a, **kw):
        u = current_user()
        if not u:
            flash("Please log in as admin.", "info")
            return redirect(url_for("login", next=request.path))
        if u["role"] != "admin":
            abort(403)
        return fn(*a, **kw)
    return wrapper


# =============================================================================
# CART HELPERS (guest carts live in SQLite too, keyed by a session token)
# =============================================================================
def cart_key():
    u = current_user()
    if u:
        return f"u{u['id']}"
    if "gcart" not in session:
        session["gcart"] = secrets.token_hex(8)
    return f"g{session['gcart']}"


def cart_rows():
    return q("""SELECT c.product_id, c.qty, p.name, p.price, p.image_url, p.mrp, p.tryon_enabled
                FROM cart_items c JOIN products p ON p.id=c.product_id
                WHERE c.cart_key=? AND p.active=1 ORDER BY c.id""", (cart_key(),))


def cart_count():
    row = q("SELECT COALESCE(SUM(qty),0) n FROM cart_items WHERE cart_key=?", (cart_key(),), one=True)
    return int(row["n"]) if row else 0


def merge_guest_cart(guest_key, user_key):
    db = get_db()
    for r in db.execute("SELECT product_id, qty FROM cart_items WHERE cart_key=?", (guest_key,)).fetchall():
        db.execute("""INSERT INTO cart_items(cart_key,product_id,qty) VALUES(?,?,?)
                      ON CONFLICT(cart_key,product_id) DO UPDATE SET qty=MIN(qty+excluded.qty,20)""",
                   (user_key, r["product_id"], r["qty"]))
    db.execute("DELETE FROM cart_items WHERE cart_key=?", (guest_key,))
    db.commit()


# =============================================================================
# VIRTUAL TRY-ON  -  LAYER 1: UNIVERSAL IMAGE SANITIZER
# =============================================================================
class UnreadableImage(ValueError):
    pass


def sanitize_image(src, max_side=MAX_SIDE):
    """Accept (almost) any image bytes/stream and return a clean upright RGB PIL image
    no larger than `max_side`. Handles EXIF rotation, RGBA/palette/CMYK/16-bit modes,
    animated files, HEIC/WEBP/BMP and decompression bombs. Raises UnreadableImage."""
    try:
        data = src if isinstance(src, (bytes, bytearray)) else src.read()
        if not data:
            raise UnreadableImage("empty file")
        img = Image.open(io.BytesIO(data))
        if img.format == "JPEG":
            img.draft("RGB", (max_side * 2, max_side * 2))   # fast decode for big camera photos
        try:
            img.seek(0)                                      # first frame of GIF/WEBP/APNG
        except Exception:
            pass
        img.load()
        try:
            img = ImageOps.exif_transpose(img)               # smartphone orientation fix
        except Exception:
            pass
        mode = img.mode
        if mode in ("RGBA", "LA", "PA") or (mode == "P" and "transparency" in img.info):
            rgba = img.convert("RGBA")
            bg = Image.new("RGB", rgba.size, (255, 255, 255))
            bg.paste(rgba, mask=rgba.split()[-1])
            img = bg
        elif mode in ("I;16", "I;16L", "I;16B", "I", "F"):
            arr = np.asarray(img).astype(np.float64)
            lo, hi = float(arr.min()), float(arr.max())
            arr = (arr - lo) / (hi - lo) * 255 if hi > lo else np.zeros_like(arr)
            img = Image.fromarray(arr.astype(np.uint8), "L").convert("RGB")
        elif mode != "RGB":
            img = img.convert("RGB")
        w, h = img.size
        if w < 8 or h < 8:
            raise UnreadableImage("image too small")
        if max(w, h) > max_side:
            img.thumbnail((max_side, max_side), Image.LANCZOS)
        elif max(w, h) < 360:                                # tiny image: upscale so pose detection can work
            s = 480 / max(w, h)
            img = img.resize((max(8, int(w * s)), max(8, int(h * s))), Image.LANCZOS)
        return img
    except UnreadableImage:
        raise
    except Exception as e:  # PIL errors, bombs, truncated files, etc.
        raise UnreadableImage(str(e))


def tidy_alpha(rgba):
    """Clean a cut-out: drop faint specks, fill pin-holes, remove halo, feather, crop."""
    arr = np.array(rgba.convert("RGBA"))
    a = arr[..., 3]
    a = np.where(a < 24, 0, a).astype(np.uint8)
    mask = (a > 128).astype(np.uint8)
    if mask.sum() < 50:
        return rgba.convert("RGBA")
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    if n > 2:
        areas = stats[1:, cv2.CC_STAT_AREA]
        keep = 1 + np.where(areas >= max(areas.max() * 0.04, 30))[0]
        a = np.where(np.isin(labels, keep), a, 0).astype(np.uint8)
        mask = (a > 128).astype(np.uint8)
    # fill small enclosed holes (rembg pin-holes) but keep real openings
    inv = (1 - mask).astype(np.uint8)
    n2, lab2, st2, _ = cv2.connectedComponentsWithStats(inv, connectivity=4)
    total = max(int(mask.sum()), 1)
    for i in range(1, n2):
        x, y, ww, hh, area = st2[i]
        touches = x == 0 or y == 0 or x + ww >= mask.shape[1] or y + hh >= mask.shape[0]
        if not touches and area < 0.01 * total:
            a[lab2 == i] = 255
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    a = cv2.morphologyEx(a, cv2.MORPH_OPEN, k)
    a = cv2.erode(a, k, iterations=1)                        # defringe
    a = cv2.GaussianBlur(a, (0, 0), 0.9)
    arr[..., 3] = a
    ys, xs = np.where(a > 20)
    if len(xs) == 0:
        return rgba.convert("RGBA")
    pad = int(0.01 * max(arr.shape[:2])) + 1
    x0, x1 = max(xs.min() - pad, 0), min(xs.max() + pad + 1, arr.shape[1])
    y0, y1 = max(ys.min() - pad, 0), min(ys.max() + pad + 1, arr.shape[0])
    out = Image.fromarray(arr[y0:y1, x0:x1], "RGBA")
    if max(out.size) > 900:
        out.thumbnail((900, 900), Image.LANCZOS)
    return out


# ---------- garment source loading --------------------------------------------
def _is_public_host(host):
    import ipaddress
    import socket
    try:
        for info in socket.getaddrinfo(host, None):
            ip = ipaddress.ip_address(info[4][0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                return False
        return True
    except Exception:
        return False


def fetch_remote_image(url):
    import requests
    pu = urlparse(url)
    if pu.scheme not in ("http", "https") or not pu.hostname or not _is_public_host(pu.hostname):
        raise ValueError("blocked url")
    cache = DIR_GSRC / (hashlib.sha1(url.encode()).hexdigest()[:16] + ".bin")
    if cache.exists() and cache.stat().st_size > 500:
        return Image.open(io.BytesIO(cache.read_bytes()))
    r = requests.get(url, timeout=(4, 8), stream=True, headers={
        "User-Agent": "Mozilla/5.0 (Stylesphere garment fetcher)", "Accept": "image/*,*/*;q=0.5"})
    r.raise_for_status()
    buf = b""
    for chunk in r.iter_content(65536):
        buf += chunk
        if len(buf) > 10 * 1024 * 1024:
            raise ValueError("image too large")
    img = Image.open(io.BytesIO(buf))
    img.load()
    cache.write_bytes(buf)
    return img


def load_source_image(ref):
    if ref.startswith("/static/"):
        path = (BASE_DIR / ref.lstrip("/")).resolve()
        if STATIC_DIR.resolve() not in path.parents:
            raise ValueError("bad path")
        img = Image.open(path)
        img.load()
        return img
    return fetch_remote_image(ref)


# ---------- background removal (rembg U2-Net with graceful fallbacks) ----------
_rembg = {"session": None, "retry_at": 0.0}
_rembg_lock = threading.Lock()


def rembg_cutout(rgb):
    if env("DISABLE_REMBG") == "1" or time.time() < _rembg["retry_at"]:
        return None
    try:
        from rembg import new_session, remove
        with _rembg_lock:
            if _rembg["session"] is None:
                _rembg["session"] = new_session(env("REMBG_MODEL", "u2netp"))
            out = remove(rgb, session=_rembg["session"])
        return out.convert("RGBA")
    except Exception as e:
        log.warning("rembg unavailable (%s) - using OpenCV fallback for 10 min", e)
        _rembg["retry_at"] = time.time() + 600
        return None


def grabcut_cutout(rgb):
    """Dependency-free fallback: border-colour distance + GrabCut. Works for flat-lay photos."""
    try:
        w0, h0 = rgb.size
        s = 480 / max(w0, h0)
        small = np.array(rgb.resize((max(32, int(w0 * s)), max(32, int(h0 * s))), Image.LANCZOS))
        h, w = small.shape[:2]
        lab = cv2.cvtColor(small, cv2.COLOR_RGB2LAB).astype(np.float32)
        ring = max(3, int(0.03 * min(h, w)))
        border = np.concatenate([lab[:ring].reshape(-1, 3), lab[-ring:].reshape(-1, 3),
                                 lab[:, :ring].reshape(-1, 3), lab[:, -ring:].reshape(-1, 3)])
        bg = np.median(border, axis=0)
        dist = np.linalg.norm(lab - bg, axis=2)
        bdist = np.linalg.norm(border - bg, axis=1)
        thr = max(14.0, float(np.percentile(bdist, 95)) + 6.0)
        mask = np.full((h, w), cv2.GC_PR_BGD, np.uint8)
        mask[dist > thr] = cv2.GC_PR_FGD
        mask[dist > thr * 2.2] = cv2.GC_FGD
        mask[:ring], mask[-ring:], mask[:, :ring], mask[:, -ring:] = (cv2.GC_BGD,) * 4
        bgm, fgm = np.zeros((1, 65), np.float64), np.zeros((1, 65), np.float64)
        cv2.grabCut(small, mask, None, bgm, fgm, 3, cv2.GC_INIT_WITH_MASK)
        fg = np.where((mask == cv2.GC_FGD) | (mask == cv2.GC_PR_FGD), 255, 0).astype(np.uint8)
        fg = cv2.morphologyEx(fg, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)))
        fg = cv2.resize(fg, (w0, h0), interpolation=cv2.INTER_LINEAR)
        rgba = rgb.convert("RGBA")
        rgba.putalpha(Image.fromarray(fg, "L"))
        return rgba
    except Exception as e:
        log.warning("grabcut fallback failed: %s", e)
        return None


_face_cascade = None


def detect_face(rgb_np):
    """Largest frontal face via OpenCV Haar cascade (bundled with OpenCV). Returns (x,y,w,h) or None."""
    global _face_cascade
    try:
        if _face_cascade is None:
            _face_cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        gray = cv2.cvtColor(rgb_np, cv2.COLOR_RGB2GRAY)
        h, w = gray.shape
        m = max(30, int(0.06 * min(h, w)))
        faces = _face_cascade.detectMultiScale(gray, 1.1, 5, minSize=(m, m))
        if len(faces) == 0:
            return None
        return tuple(int(v) for v in max(faces, key=lambda f: f[2] * f[3]))
    except Exception:
        return None


def looks_like_model_photo(rgb):
    """True if the product photo shows a person wearing the item (a cut-out would include the body)."""
    try:
        small = rgb.copy()
        small.thumbnail((640, 640))
        arr = np.array(small)
        if detect_face(arr) is not None:
            return True
        pts = detect_pose(arr, quick=True)
        return bool(pts and min(pts["LS"][2], pts["RS"][2]) > 0.7)
    except Exception:
        return False


def to_cutout(src):
    """Return a transparent-background RGBA garment from a product photo, or None."""
    if src.mode in ("RGBA", "LA", "PA") or (src.mode == "P" and "transparency" in src.info):
        rgba = src.convert("RGBA")
        if (np.array(rgba)[..., 3] < 250).mean() > 0.03:
            return rgba                                         # already a transparent PNG
    base = src.convert("RGBA")
    flat = Image.new("RGB", base.size, (255, 255, 255))
    flat.paste(base, mask=base.split()[-1])
    flat.thumbnail((1000, 1000), Image.LANCZOS)
    if looks_like_model_photo(flat):
        log.info("product photo shows a model - using colour-matched placeholder garment")
        return None
    for fn in (rembg_cutout, grabcut_cutout):
        out = fn(flat)
        if out is None:
            continue
        cov = (np.array(out)[..., 3] > 128).mean()
        if 0.04 < cov < 0.995:
            return out
    return None


# ---------- placeholder garments (always available, offline, transparent) -------
def _hex_rgb(h, default=(68, 68, 68)):
    try:
        h = h.lstrip("#")
        return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))
    except Exception:
        return default


def make_placeholder_garment(gtype="top", color="#444444"):
    S = 1000
    mask = Image.new("L", (S, S), 0)
    d = ImageDraw.Draw(mask)
    cut = Image.new("L", (S, S), 0)
    dc = ImageDraw.Draw(cut)
    seams = []
    if gtype == "jacket":
        pts = [(380, 70), (150, 140), (55, 430), (105, 900), (235, 900), (262, 440), (262, 970), (738, 970),
               (738, 440), (765, 900), (895, 900), (945, 430), (850, 140), (620, 70)]
        d.polygon(pts, fill=255)
        dc.ellipse((395, 40, 605, 170), fill=255)
        seams = [[(500, 150), (500, 970)], [(262, 440), (262, 970)], [(738, 440), (738, 970)]]
    elif gtype == "dress":
        pts = [(390, 50), (295, 100), (150, 210), (200, 330), (300, 300), (330, 430), (235, 970), (765, 970),
               (670, 430), (700, 300), (800, 330), (850, 210), (705, 100), (610, 50)]
        d.polygon(pts, fill=255)
        dc.ellipse((400, 20, 600, 150), fill=255)
        seams = [[(330, 430), (670, 430)]]
    elif gtype == "bottom":
        pts = [(260, 40), (740, 40), (800, 970), (545, 970), (500, 380), (455, 970), (200, 970)]
        d.polygon(pts, fill=255)
        seams = [[(260, 120), (740, 120)], [(500, 120), (500, 380)]]
    else:  # top / tee
        pts = [(385, 80), (165, 155), (40, 380), (185, 450), (252, 385), (252, 960), (748, 960), (748, 385),
               (815, 450), (960, 380), (835, 155), (615, 80)]
        d.polygon(pts, fill=255)
        dc.ellipse((395, 30, 605, 170), fill=255)
        seams = [[(252, 385), (252, 960)], [(748, 385), (748, 960)]]
    mask = Image.composite(Image.new("L", (S, S), 0), mask, cut)
    mask = mask.filter(ImageFilter.GaussianBlur(1.2))
    r, g_, b = _hex_rgb(color)
    yy, xx = np.mgrid[0:S, 0:S].astype(np.float32)
    shade = 1.07 - 0.16 * (yy / S) - 0.05 * (xx / S)
    shade += 0.010 * np.sin(yy / 4.0)                          # faint fabric weave
    rgb = np.stack([np.clip(c * shade, 0, 255) for c in (r, g_, b)], -1).astype(np.uint8)
    img = Image.fromarray(rgb, "RGB").convert("RGBA")
    img.putalpha(mask)
    ov = ImageDraw.Draw(img)
    dark = (max(r - 45, 0), max(g_ - 45, 0), max(b - 45, 0), 150)
    for line in seams:
        ov.line(line, fill=dark, width=5)
    ov.line(pts + [pts[0]], fill=dark, width=4)
    return tidy_alpha(img)


# ---------- garment cache ---------------------------------------------------------
_garment_locks = {}
_garment_locks_guard = threading.Lock()


def _lock_for(key):
    with _garment_locks_guard:
        return _garment_locks.setdefault(key, threading.Lock())


def garment_cache_path(p):
    sig = f"{p['image_url']}|{p['garment_image']}|{p['garment_type']}|{p['color']}"
    return DIR_GARMENTS / f"p{p['id']}_{hashlib.sha1(sig.encode()).hexdigest()[:10]}.png"


def purge_garment_cache(product_id):
    for f in DIR_GARMENTS.glob(f"p{int(product_id)}_*.png"):
        try:
            f.unlink()
        except OSError:
            pass


_transient = {}   # cache-file name -> (timestamp, placeholder) for garments whose source was only temporarily unreachable


def get_garment(p):
    """Return (RGBA PIL garment, source_label). Never raises; always yields a garment."""
    path = garment_cache_path(p)
    try:
        if path.exists():
            return Image.open(path).convert("RGBA"), "cache"
    except Exception:
        pass
    hit = _transient.get(path.name)
    if hit and time.time() - hit[0] < 600:
        return hit[1], "placeholder (source offline)"
    with _lock_for(path.name):
        try:
            if path.exists():
                return Image.open(path).convert("RGBA"), "cache"
        except Exception:
            pass
        out, label, net_problem = None, "placeholder", False
        for ref in (p["garment_image"], p["image_url"]):
            if not ref:
                continue
            try:
                cut = to_cutout(load_source_image(ref))
                if cut is not None:
                    out, label = tidy_alpha(cut), "cutout"
                    break
            except Exception as e:
                net_problem = net_problem or ref.startswith("http")
                log.info("garment source %s failed: %s", ref[:70], e)
        if out is None:
            out = make_placeholder_garment(p["garment_type"], p["color"])
            if net_problem:      # don't cache forever: retry the real photo in 10 minutes
                _transient[path.name] = (time.time(), out)
                return out, "placeholder (source offline)"
        try:
            out.save(path, "PNG")
        except Exception as e:
            log.warning("could not cache garment: %s", e)
        return out, label


def prewarm_garments():
    time.sleep(4)
    try:
        with standalone_db() as con:
            rows = con.execute("SELECT * FROM products WHERE active=1 AND tryon_enabled=1").fetchall()
        for r in rows:
            get_garment(r)
        log.info("garment cache warmed (%d products)", len(rows))
    except Exception as e:
        log.warning("prewarm skipped: %s", e)


# =============================================================================
# VIRTUAL TRY-ON  -  POSE DETECTION (MediaPipe, optional) + GEOMETRY
# =============================================================================
_LM = {"LS": 11, "RS": 12, "LH": 23, "RH": 24, "LK": 25, "RK": 26, "LA": 27, "RA": 28}
_pose_models, _pose_lock = {}, threading.Lock()
_pose_state = {"broken": False, "warned": False}


def _get_pose(complexity):
    import mediapipe as mp
    if not hasattr(mp, "solutions"):
        raise RuntimeError("this mediapipe build has no legacy solutions API (install mediapipe==0.10.21)")
    if complexity not in _pose_models:
        _pose_models[complexity] = mp.solutions.pose.Pose(
            static_image_mode=True, model_complexity=complexity,
            enable_segmentation=False, min_detection_confidence=0.35)
    return _pose_models[complexity]


def _run_pose(img, complexity):
    if _pose_state["broken"] or env("DISABLE_POSE") == "1":
        return None
    try:
        with _pose_lock:
            res = _get_pose(complexity).process(np.ascontiguousarray(img))
        return res.pose_landmarks
    except Exception as e:
        if not _pose_state["warned"]:
            log.warning("MediaPipe pose unavailable (%s) - Tier 3 smart fallback will be used", e)
            _pose_state["warned"] = True
        if isinstance(e, (ImportError, RuntimeError)):
            _pose_state["broken"] = True
        return None


def _back_map(x, y, rot, w, h):
    """Map a point from the rotated frame back to the original (w x h) image."""
    if rot is None:
        return x, y
    if rot == cv2.ROTATE_90_CLOCKWISE:
        return y, (h - 1) - x
    if rot == cv2.ROTATE_90_COUNTERCLOCKWISE:
        return (w - 1) - y, x
    return (w - 1) - x, (h - 1) - y


def _pose_valid(p, w, h):
    LS, RS = p["LS"], p["RS"]
    if min(LS[2], RS[2]) < 0.35:
        return False
    sw = float(np.hypot(LS[0] - RS[0], LS[1] - RS[1]))
    if sw < 0.05 * min(w, h):
        return False
    for pt in (LS, RS):
        if not (-0.25 * w <= pt[0] <= 1.25 * w and -0.25 * h <= pt[1] <= 1.25 * h):
            return False
    return True


def detect_pose(rgb, quick=False):
    """Return {'LS':(x,y,vis),...} in pixel coords of `rgb`, or None. Tries several
    rotations so sideways phone photos still work. Only model_complexity=1 is used: it is the only
    pose model bundled inside the wheel (0 and 2 are downloaded at runtime and would hang offline)."""
    h, w = rgb.shape[:2]
    attempts = [(None, 1)] if quick else [
        (None, 1), (cv2.ROTATE_90_CLOCKWISE, 1), (cv2.ROTATE_90_COUNTERCLOCKWISE, 1), (cv2.ROTATE_180, 1)]
    for rot, cx in attempts:
        im = rgb if rot is None else cv2.rotate(rgb, rot)
        lms = _run_pose(im, cx)
        if lms is None:
            if _pose_state["broken"]:
                return None
            continue
        hr, wr = im.shape[:2]
        pts = {}
        for name, idx in _LM.items():
            lm = lms.landmark[idx]
            x, y = _back_map(lm.x * wr, lm.y * hr, rot, w, h)
            pts[name] = (float(x), float(y), float(lm.visibility))
        # keep "L"/"R" pairs ordered left->right in the image
        for a, b in (("LS", "RS"), ("LH", "RH"), ("LK", "RK"), ("LA", "RA")):
            if pts[a][0] > pts[b][0]:
                pts[a], pts[b] = pts[b], pts[a]
        if _pose_valid(pts, w, h):
            return pts
    return None


# category -> placement tuning
GARMENT_CFG = {
    "top":    dict(scale=1.80, rise=0.17, tail=0.14, bottom_ratio=0.93),
    "jacket": dict(scale=1.95, rise=0.15, tail=0.26, bottom_ratio=0.96),
    "dress":  dict(scale=1.62, rise=0.14, tail=1.00, bottom_ratio=1.20),
    "bottom": dict(scale=1.45, rise=0.12, tail=1.90, bottom_ratio=0.95),
}


def _unit(v, default=(1.0, 0.0)):
    n = float(np.hypot(v[0], v[1]))
    return np.array(default if n < 1e-6 else (v[0] / n, v[1] / n), dtype=np.float64)


def torso_geometry(w, h, pts=None, face=None):
    """Normalised torso description. From pose landmarks when available; otherwise synthesised
    from a detected face; otherwise from a sensible centred upper-torso guess (Tier 3)."""
    geo = dict(mode="pose", estimated_hips=False, profile=False, knees=None, ankles=None)
    if pts is not None:
        LS, RS, LH, RH = (np.array(pts[k][:2]) for k in ("LS", "RS", "LH", "RH"))
        sh_mid, sh_vec = (LS + RS) / 2, RS - LS
        sh_w = float(np.hypot(*sh_vec))
        u_sh = _unit(sh_vec)
        hips_ok = min(pts["LH"][2], pts["RH"][2]) >= 0.35
        if hips_ok:
            hip_mid, hip_vec = (LH + RH) / 2, RH - LH
            axis = hip_mid - sh_mid
            torso_len = float(np.hypot(*axis))
            if torso_len < 0.5 * sh_w or float(np.dot(axis, [-u_sh[1], u_sh[0]])) <= 0:
                hips_ok = False                                  # nonsense hips (e.g. seated / cropped)
        if not hips_ok:
            a = np.array([-u_sh[1], u_sh[0]])
            if a[1] < 0:
                a = -a
            torso_len = 1.45 * sh_w
            hip_mid, hip_vec = sh_mid + a * torso_len, u_sh * sh_w * 0.8
            geo["estimated_hips"] = True
        a = _unit(hip_mid - sh_mid, (0.0, 1.0))
        if sh_w < 0.40 * torso_len:                              # sideways pose: shoulders overlap
            sh_w, geo["profile"] = 0.40 * torso_len, True
        for key, ids in (("knees", ("LK", "RK")), ("ankles", ("LA", "RA"))):
            if min(pts[ids[0]][2], pts[ids[1]][2]) >= 0.4:
                geo[key] = (np.array(pts[ids[0]][:2]) + np.array(pts[ids[1]][:2])) / 2
        geo.update(sh_mid=sh_mid, u_sh=u_sh, sh_w=sh_w, hip_mid=hip_mid, u_hip=_unit(hip_vec),
                   hip_w=max(float(np.hypot(*hip_vec)), 0.7 * sh_w), a=a, torso_len=torso_len)
        return geo
    # ---- Tier 3: no landmarks --------------------------------------------------------------
    u, a = np.array([1.0, 0.0]), np.array([0.0, 1.0])
    if face is not None:
        fx, fy, fw, fh = face
        sh_w = min(2.7 * fw, 0.95 * w)
        sh_mid = np.array([fx + fw / 2.0, fy + fh * 1.45])
        torso_len = 3.2 * fw
        geo["mode"] = "face"
    else:
        portrait_full = h / max(w, 1) > 1.35
        sh_w = min(0.46 * w, 0.30 * h) if portrait_full else 0.50 * min(w, h * 1.1)
        sh_mid = np.array([w / 2.0, (0.22 if portrait_full else 0.36) * h])
        torso_len = (0.28 if portrait_full else 0.42) * h
        geo["mode"] = "center"
    sh_w = max(sh_w, 0.2 * min(w, h))
    geo.update(sh_mid=sh_mid, u_sh=u, sh_w=sh_w, hip_mid=sh_mid + a * torso_len, u_hip=u,
               hip_w=0.8 * sh_w, a=a, torso_len=torso_len, estimated_hips=True)
    return geo


def garment_quad(geo, gtype, aspect):
    """Destination quad [TL,TR,BR,BL] for a garment whose natural height/width is `aspect`."""
    cfg = GARMENT_CFG.get(gtype, GARMENT_CFG["top"])
    a, torso = geo["a"], geo["torso_len"]
    if gtype == "bottom":
        top_c = geo["hip_mid"] - a * cfg["rise"] * torso
        w_top = max(geo["hip_w"], 0.75 * geo["sh_w"]) * cfg["scale"]
        u_t = geo["u_hip"]
        end = geo["ankles"] if geo["ankles"] is not None else geo["hip_mid"] + a * cfg["tail"] * torso
        length = float(np.dot(end - top_c, a))
    else:
        top_c = geo["sh_mid"] - a * cfg["rise"] * torso
        w_top = geo["sh_w"] * cfg["scale"]
        u_t = geo["u_sh"]
        if gtype == "dress":
            end = geo["knees"] if geo["knees"] is not None else geo["hip_mid"] + a * cfg["tail"] * torso
        else:
            end = geo["hip_mid"] + a * cfg["tail"] * torso
        length = float(np.dot(end - top_c, a))
    w_bot = w_top * cfg["bottom_ratio"]
    nat = (w_top + w_bot) / 2 * aspect                          # natural height for this width
    length = float(np.clip(length, 0.8 * nat, 1.25 * nat))     # never stretch a garment wildly
    bot_c = top_c + a * length
    u_b = geo["u_hip"] if (gtype != "bottom" and not geo["estimated_hips"]) else u_t
    TL, TR = top_c - u_t * w_top / 2, top_c + u_t * w_top / 2
    BL, BR = bot_c - u_b * w_bot / 2, bot_c + u_b * w_bot / 2
    return np.array([TL, TR, BR, BL], dtype=np.float64)


def quad_sane(quad, w, h):
    if not np.all(np.isfinite(quad)):
        return False
    area = cv2.contourArea(quad.astype(np.float32))
    if area < 0.01 * w * h or area > 5.0 * w * h:
        return False
    return bool(cv2.isContourConvex(quad.astype(np.float32).reshape(-1, 1, 2)))


def placement_from_quad(quad, w, h, aspect):
    c = quad.mean(axis=0)
    wt, wb = np.hypot(*(quad[1] - quad[0])), np.hypot(*(quad[2] - quad[3]))
    u = quad[1] - quad[0]
    return dict(cx=float(c[0] / w), cy=float(c[1] / h), w=float((wt + wb) / 2 / w),
                rot=float(np.degrees(np.arctan2(u[1], u[0]))), aspect=float(aspect))


# =============================================================================
# VIRTUAL TRY-ON  -  COMPOSITOR (perspective warp + feathered alpha blend)
# =============================================================================
def fill_neckline(garment_rgba):
    """Fill the neck opening with a darker shade of the garment so the wearer's own shirt
    doesn't show through the collar."""
    try:
        arr = np.array(garment_rgba.convert("RGBA"))
        h, w = arr.shape[:2]
        a = arr[..., 3]
        k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (max(5, int(w * 0.14)) | 1,) * 2)
        closed = cv2.morphologyEx(a, cv2.MORPH_CLOSE, k)
        region = np.zeros_like(a, dtype=bool)
        region[: int(h * 0.30), int(w * 0.28): int(w * 0.72)] = True
        hole = region & (closed > 128) & (a < 128)
        if hole.sum() < 20:
            return garment_rgba
        solid = a > 200
        col = arr[..., :3][solid].mean(axis=0) * 0.78 if solid.any() else np.array([60, 60, 60])
        arr[hole, :3] = col.astype(np.uint8)
        arr[hole, 3] = 255
        return Image.fromarray(arr, "RGBA")
    except Exception:
        return garment_rgba


def composite_quad(person_rgb, garment_rgba, quad, opacity=1.0, shadow=True, neck=True):
    h, w = person_rgb.shape[:2]
    if neck:
        garment_rgba = fill_neckline(garment_rgba)
    g = np.array(garment_rgba.convert("RGBA"))
    gh, gw = g.shape[:2]
    dest_w = max(np.hypot(*(quad[1] - quad[0])), np.hypot(*(quad[2] - quad[3])))
    if gw > 1.6 * dest_w > 8:                                  # pre-shrink to avoid aliasing
        s = dest_w / gw
        g = cv2.resize(g, (max(2, int(gw * s)), max(2, int(gh * s))), interpolation=cv2.INTER_AREA)
        gh, gw = g.shape[:2]
    src = np.float32([[0, 0], [gw, 0], [gw, gh], [0, gh]])
    M = cv2.getPerspectiveTransform(src, quad.astype(np.float32))
    gf = g.astype(np.float32) / 255.0
    a = gf[..., 3:4]
    pm = np.concatenate([gf[..., :3] * a, a], axis=-1)         # premultiplied -> no dark fringes
    warped = cv2.warpPerspective(pm, M, (w, h), flags=cv2.INTER_LINEAR,
                                 borderMode=cv2.BORDER_CONSTANT, borderValue=(0, 0, 0, 0))
    sigma = max(0.7, w / 1100.0)
    warped = cv2.GaussianBlur(warped, (0, 0), sigma)           # natural edge feathering
    alpha = np.clip(warped[..., 3:4], 0, 1) * float(opacity)
    rgb_pm = warped[..., :3] * float(opacity)
    bg = person_rgb.astype(np.float32) / 255.0
    luma = float(bg.mean())
    gain = float(np.clip(0.88 + 0.26 * luma, 0.92, 1.08))      # gentle scene-brightness match
    rgb_pm = np.clip(rgb_pm * gain, 0, 1)
    if shadow:
        off = max(2, int(w / 220))
        sh = np.roll(alpha[..., 0], (off, off // 2), axis=(0, 1))
        sh = cv2.GaussianBlur(sh, (0, 0), max(2.0, w / 130.0))[..., None]
        bg = bg * (1.0 - 0.28 * sh * (1.0 - alpha))
    out = rgb_pm + (1.0 - alpha) * bg
    return np.clip(out * 255.0 + 0.5, 0, 255).astype(np.uint8)


# =============================================================================
# VIRTUAL TRY-ON  -  TIER 1: OPTIONAL CLOUD DIFFUSION VTON (IDM-VTON / CatVTON)
# =============================================================================
_t1 = {"fails": 0, "skip_until": 0.0}


def _data_uri(img, fmt="JPEG"):
    buf = io.BytesIO()
    img.convert("RGB").save(buf, fmt, quality=92)
    return f"data:image/{fmt.lower()};base64," + base64.b64encode(buf.getvalue()).decode()


def tier1_diffusion(person, garment, product):
    """Optional. Active only when VTON_API_TOKEN is set. Any problem -> returns None (silent fallback)."""
    token = env("VTON_API_TOKEN")
    if not token or time.time() < _t1["skip_until"]:
        return None
    import requests
    timeout = float(env("VTON_TIMEOUT", "45"))
    deadline = time.time() + timeout
    try:
        flat = Image.new("RGB", garment.size, (255, 255, 255))
        flat.paste(garment, mask=garment.split()[-1])
        cat = {"bottom": "lower_body", "dress": "dresses"}.get(product["garment_type"], "upper_body")
        payload = {"version": env("VTON_MODEL_VERSION", "906425dbca90663ff5427624839572cc56ea7d380343d13e2a4c4b09d3f0c30f"),
                   "input": {"human_img": _data_uri(person), "garm_img": _data_uri(flat),
                             "garment_des": product["name"], "category": cat, "crop": False, "steps": 30, "seed": 42}}
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json",
                   "Prefer": f"wait={int(min(60, max(5, timeout - 5)))}"}
        r = requests.post(env("VTON_API_URL", "https://api.replicate.com/v1/predictions"),
                          json=payload, headers=headers, timeout=(5, timeout))
        r.raise_for_status()
        j = r.json()
        while j.get("status") in ("starting", "processing") and time.time() < deadline:
            time.sleep(1.5)
            j = requests.get(j["urls"]["get"], headers=headers, timeout=10).json()
        if j.get("status") != "succeeded":
            raise RuntimeError(f"status={j.get('status')} {str(j.get('error'))[:80]}")
        out = j.get("output")
        out = out[0] if isinstance(out, list) else out
        img = Image.open(io.BytesIO(requests.get(out, timeout=20).content)).convert("RGB")
        _t1["fails"] = 0
        return ImageOps.pad(img, person.size, color=(255, 255, 255))
    except Exception as e:
        _t1["fails"] += 1
        if _t1["fails"] >= 3:                                  # circuit breaker: stop paying the timeout every request
            _t1["skip_until"] = time.time() + 300
            _t1["fails"] = 0
        log.info("Tier 1 (diffusion) unavailable -> falling back: %s", e)
        return None


# =============================================================================
# VIRTUAL TRY-ON  -  PIPELINE (the zero-failure guarantee)
# =============================================================================
TIER_LABELS = {1: "AI diffusion try-on", 2: "Pose-guided fit", 3: "Smart fit - drag to adjust"}
_lm_cache = OrderedDict()     # token -> landmarks (or False when none found)
_lm_lock = threading.Lock()


def _cached_pose(token, rgb):
    with _lm_lock:
        if token in _lm_cache:
            _lm_cache.move_to_end(token)
            return _lm_cache[token]
    pts = detect_pose(rgb) or False
    with _lm_lock:
        _lm_cache[token] = pts
        while len(_lm_cache) > 60:
            _lm_cache.popitem(last=False)
    return pts


def run_tryon(person, token, product):
    """person: RGB PIL image. Returns dict(image=PIL, tier=int, placement=dict, notes=[...]).
    Each stage is isolated: whatever fails, the next layer takes over."""
    w, h = person.size
    rgb = np.array(person)
    notes = []
    garment, gsource = get_garment(product)
    aspect = garment.size[1] / max(garment.size[0], 1)
    gtype = product["garment_type"] if product["garment_type"] in GARMENT_CFG else "top"

    # geometry: pose -> (face) -> centred guess; always produces a placement for the studio sliders
    geo, quad = None, None
    try:
        pts = _cached_pose(token, rgb)
        if pts:
            geo = torso_geometry(w, h, pts=pts)
            quad = garment_quad(geo, gtype, aspect)
            if not quad_sane(quad, w, h):
                geo, quad = None, None
    except Exception as e:
        log.warning("pose geometry failed: %s", e)
    pose_ok = quad is not None
    if not pose_ok:
        try:
            geo = torso_geometry(w, h, pts=None, face=detect_face(rgb))
            quad = garment_quad(geo, gtype, aspect)
        except Exception as e:
            log.warning("fallback geometry failed: %s", e)
        if quad is None or not quad_sane(quad, w, h):    # absolute last resort: fixed centred box
            cw = 0.6 * w
            ch = min(cw * aspect, 0.7 * h)
            cx, cy = w / 2, 0.45 * h
            quad = np.array([[cx - cw / 2, cy - ch / 2], [cx + cw / 2, cy - ch / 2],
                             [cx + cw / 2, cy + ch / 2], [cx - cw / 2, cy + ch / 2]], dtype=np.float64)
            geo = dict(mode="center", estimated_hips=True, profile=False)
    placement = placement_from_quad(quad, w, h, aspect)
    placement["mode"] = geo.get("mode", "center") if geo else "center"

    result, tier = None, 3
    # ---- Tier 1 -------------------------------------------------------------------------
    try:
        img1 = tier1_diffusion(person, garment, product)
        if img1 is not None:
            result, tier = img1, 1
    except Exception as e:
        log.info("tier1 error: %s", e)
    # ---- Tier 2 -------------------------------------------------------------------------
    if result is None and pose_ok:
        try:
            result, tier = Image.fromarray(composite_quad(rgb, garment, quad, neck=gtype != 'bottom')), 2
            if geo.get("estimated_hips"):
                notes.append("Lower body not visible - fit estimated from your shoulders.")
            if geo.get("profile"):
                notes.append("Sideways pose detected - use Fine-tune if the fit looks off.")
        except Exception as e:
            log.warning("tier2 composite failed: %s", e)
    # ---- Tier 3 -------------------------------------------------------------------------
    if result is None:
        tier = 3
        try:
            result = Image.fromarray(composite_quad(rgb, garment, quad, neck=gtype != 'bottom'))
        except Exception as e:
            log.warning("tier3 composite failed: %s", e)
            try:
                result = person.copy()
                gw_ = max(8, int(placement["w"] * w))
                g2 = garment.resize((gw_, max(8, int(gw_ * aspect))), Image.LANCZOS)
                result.paste(g2, (int(placement["cx"] * w - g2.width / 2), int(placement["cy"] * h - g2.height / 2)), g2)
            except Exception:
                result = person.copy()
        notes.append("We couldn't lock onto your pose, so the outfit was placed on your upper body. "
                     "Drag, resize or rotate it to fit perfectly.")
    return dict(image=result, tier=tier, placement=placement, notes=notes, garment=garment, gsource=gsource)


# =============================================================================
# TEMP-FILE HOUSEKEEPING (user photos + results older than 1 hour)
# =============================================================================
_last_cleanup = [0.0]


def cleanup_temp_files(max_age=TEMP_MAX_AGE):
    now, removed = time.time(), 0
    for d in (DIR_USER, DIR_OUT):
        for f in d.glob("*"):
            try:
                if f.name != ".gitkeep" and f.is_file() and now - f.stat().st_mtime > max_age:
                    f.unlink()
                    removed += 1
            except OSError:
                pass
    _last_cleanup[0] = now
    return removed


def _cleanup_loop():
    while True:
        time.sleep(600)
        try:
            cleanup_temp_files()
        except Exception as e:
            log.warning("cleanup error: %s", e)


@app.before_request
def _opportunistic_cleanup():
    if time.time() - _last_cleanup[0] > 900:
        _last_cleanup[0] = time.time()
        threading.Thread(target=cleanup_temp_files, daemon=True).start()


# =============================================================================
# GMAIL SMTP (SSL 465) - never crashes the app; every attempt is logged to SQLite
# =============================================================================
def mail_configured():
    return bool(env("MAIL_USERNAME") and env("MAIL_APP_PASSWORD"))


def admin_email():
    return env("ADMIN_EMAIL") or env("MAIL_USERNAME")


def esc(v):
    return html.escape(str(v if v is not None else ""), quote=True)


def inr(v):
    try:
        return f"\u20b9{int(v):,}"
    except (TypeError, ValueError):
        return "\u20b90"


app.jinja_env.filters["inr"] = inr


def _clean_header(v):
    return re.sub(r"[\r\n]+", " ", str(v or "")).strip()


def email_shell(title, inner):
    return f"""<div style="background:#fbf3f3;padding:24px 0;font-family:Arial,Helvetica,sans-serif;color:#1d1417">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr><td align="center">
<table role="presentation" width="600" cellpadding="0" cellspacing="0" style="max-width:600px;background:#fff;border-radius:12px;overflow:hidden">
<tr><td style="background:#16110f;padding:18px 28px"><span style="color:#fff;font-size:22px;font-weight:700;letter-spacing:.5px">Style<span style="color:#ff4b5c">Sphere</span></span></td></tr>
<tr><td style="padding:28px"><h2 style="margin:0 0 14px;font-size:20px">{esc(title)}</h2>{inner}</td></tr>
<tr><td style="background:#faf0f0;padding:16px 28px;font-size:12px;color:#7a6a6e;text-align:center">
Style Sphere Pvt. Ltd. &middot; Warje Malwadi, Pune, India<br>{esc(CREDIT)}</td></tr>
</table></td></tr></table></div>"""


def _smtp_send(msg):
    ctx = ssl.create_default_context()
    with smtplib.SMTP_SSL(env("MAIL_SERVER", "smtp.gmail.com"), int(env("MAIL_PORT", "465")), timeout=20, context=ctx) as s:
        s.login(env("MAIL_USERNAME"), env("MAIL_APP_PASSWORD"))
        s.send_message(msg)


def _log_email(to, subject, status, detail=""):
    try:
        with standalone_db() as con:
            con.execute("INSERT INTO email_log(to_addr,subject,status,detail) VALUES(?,?,?,?)",
                        (to, subject, status, detail[:300]))
    except Exception:
        pass


def send_email(to, subject, html_body, text_body="", reply_to=None):
    """Fire-and-forget Gmail send. Returns immediately; outcome is stored in email_log."""
    to, subject = _clean_header(to), _clean_header(subject)
    if not to or "@" not in to:
        return False
    if not mail_configured():
        _log_email(to, subject, "skipped", "MAIL_USERNAME / MAIL_APP_PASSWORD not set in .env")
        return False

    def worker():
        try:
            msg = EmailMessage()
            msg["Subject"], msg["To"] = subject, to
            msg["From"] = f"Style Sphere <{env('MAIL_USERNAME')}>"
            if reply_to:
                msg["Reply-To"] = _clean_header(reply_to)
            msg.set_content(text_body or re.sub(r"<[^>]+>", " ", html_body))
            msg.add_alternative(html_body, subtype="html")
            _smtp_send(msg)
            _log_email(to, subject, "sent")
        except Exception as e:
            log.warning("email to %s failed: %s", to, e)
            _log_email(to, subject, "failed", str(e))

    if env("MAIL_SYNC") == "1":
        worker()
    else:
        threading.Thread(target=worker, daemon=True).start()
    return True


def order_items_html(items):
    rows = "".join(
        f"<tr><td style='padding:8px;border-bottom:1px solid #eee'>{esc(i['name'])}</td>"
        f"<td style='padding:8px;border-bottom:1px solid #eee;text-align:center'>{i['qty']}</td>"
        f"<td style='padding:8px;border-bottom:1px solid #eee;text-align:right'>{inr(i['price'] * i['qty'])}</td></tr>"
        for i in items)
    return ("<table width='100%' cellpadding='0' cellspacing='0' style='border-collapse:collapse;font-size:14px'>"
            "<tr style='background:#faf0f0'><th align='left' style='padding:8px'>Item</th><th style='padding:8px'>Qty</th>"
            f"<th align='right' style='padding:8px'>Amount</th></tr>{rows}</table>")


def mail_contact(name, email, message):
    safe = esc(message).replace("\n", "<br>")
    send_email(admin_email(), f"New contact query from {name}",
               email_shell("New contact query",
                           f"<p><b>Name:</b> {esc(name)}<br><b>Email:</b> {esc(email)}</p>"
                           f"<p style='background:#faf0f0;padding:14px;border-radius:8px'>{safe}</p>"),
               f"New contact query\nName: {name}\nEmail: {email}\n\n{message}", reply_to=email)
    send_email(email, "We received your message - Style Sphere",
               email_shell(f"Thanks for reaching out, {name}!",
                           "<p>We've received your message and will reply within one business day.</p>"
                           f"<p style='background:#faf0f0;padding:14px;border-radius:8px'>{safe}</p>"),
               f"Hi {name}, we received your message and will reply within one business day.")


def mail_order_placed(order, items):
    oid = f"#SS-{order['id']}"
    total_row = f"<p style='text-align:right;font-size:16px'><b>Total: {inr(order['total'])}</b> &middot; {esc(order['payment_method'])}</p>"
    ship = f"<p><b>Delivering to:</b><br>{esc(order['name'])}<br>{esc(order['address']).replace(chr(10), '<br>')}<br>{esc(order['phone'])}</p>"
    send_email(order["email"], f"Order {oid} confirmed - Style Sphere",
               email_shell(f"Thank you! Order {oid} is placed",
                           "<p>Here is your receipt.</p>" + order_items_html(items) + total_row + ship +
                           "<p>We'll email you again when the status changes.</p>"),
               f"Order {oid} placed. Total {inr(order['total'])}.")
    send_email(admin_email(), f"New Order Alert {oid} - {inr(order['total'])}",
               email_shell(f"New order {oid}",
                           f"<p><b>Customer:</b> {esc(order['name'])} &lt;{esc(order['email'])}&gt;</p>" +
                           order_items_html(items) + total_row + ship), f"New order {oid} {inr(order['total'])}")


def mail_status(order, old, new):
    oid = f"#SS-{order['id']}"
    blurb = {"Confirmed": "We've confirmed your order and are preparing it.",
             "Shipped": "Good news - your order is on its way!",
             "Delivered": "Your order has been delivered. We hope you love it!",
             "Cancelled": "Your order has been cancelled. Contact us if this wasn't expected.",
             "Pending": "Your order is pending confirmation."}.get(new, "")
    send_email(order["email"], f"Order {oid} is now {new}",
               email_shell(f"Order {oid}: {new}", f"<p>Hi {esc(order['name'])},</p><p>{blurb}</p>"
                           f"<p>Status: <b>{esc(old)}</b> &rarr; <b style='color:#e8283a'>{esc(new)}</b></p>"),
               f"Order {oid} status: {new}. {blurb}")


# =============================================================================
# TEMPLATE CONTEXT
# =============================================================================
CATEGORIES = [("men", "Men"), ("women", "Women"), ("kids", "Kids"), ("accessories", "Accessories")]


@app.context_processor
def inject_globals():
    return dict(me=current_user(), cart_count=cart_count(), csrf_token=csrf_token, CREDIT=CREDIT,
                DEVELOPER=DEVELOPER, CATEGORIES=CATEGORIES, year=datetime.now().year)


# =============================================================================
# PUBLIC PAGES
# =============================================================================
@app.route("/")
def index():
    featured = q("SELECT * FROM products WHERE active=1 AND tryon_enabled=1 ORDER BY id LIMIT 8")
    counts = {r["category"]: r["n"] for r in q("SELECT category, COUNT(*) n FROM products WHERE active=1 GROUP BY category")}
    return render_template("index.html", featured=featured, counts=counts)


@app.route("/shop")
def shop():
    cat = request.args.get("category", "")
    term = request.args.get("q", "").strip()[:60]
    sort = request.args.get("sort", "new")
    sale = request.args.get("sale") == "1"
    sql, args = "SELECT * FROM products WHERE active=1", []
    if cat in dict(CATEGORIES):
        sql += " AND category=?"
        args.append(cat)
    if term:
        sql += " AND (name LIKE ? OR description LIKE ?)"
        args += [f"%{term}%"] * 2
    if sale:
        sql += " AND mrp>price"
    sql += {"price_asc": " ORDER BY price ASC", "price_desc": " ORDER BY price DESC"}.get(sort, " ORDER BY id")
    return render_template("shop.html", products=q(sql, args), cat=cat, term=term, sort=sort, sale=sale)


@app.route("/gallery")
@app.route("/products")
def _legacy_shop():
    return redirect(url_for("shop"), 301)


@app.route("/discount")
def _legacy_discount():
    return redirect(url_for("shop", sale=1), 301)


@app.route("/product-image/<int:pid>.png")
def product_placeholder(pid):
    """Offline-safe thumbnail used when a product's remote photo fails to load."""
    p = q("SELECT garment_type, color FROM products WHERE id=?", (pid,), one=True)
    gtype, color = (p["garment_type"], p["color"]) if p else ("top", "#888888")
    f = DIR_GARMENTS / f"ph_{gtype}_{re.sub('[^0-9a-fA-F]', '', color)}.png"
    if not f.exists():
        make_placeholder_garment(gtype, color).save(f, "PNG")
    return send_file(f, mimetype="image/png", max_age=86400)


@app.route("/about")
def about():
    return render_template("about.html")


BLOG_POSTS = [
    ("Top summer trends this season", "Light cotton, breezy cord sets and pastel kurtas are leading the season. Mix relaxed tops with "
     "tapered bottoms and keep colours soft for Pune's heat."),
    ("New arrivals: fresh styles for you", "Our latest drop pairs everyday comfort with modern cuts for men, women and kids. "
     "Try anything on virtually before you buy using the Try-On studio."),
    ("How virtual try-on works", "Upload any photo - even a selfie - and Stylesphere finds your shoulders and hips, then fits the "
     "garment to you. If it can't find you, you can still drag, resize and rotate the outfit by hand."),
]


@app.route("/blog")
def blog():
    return render_template("blog.html", posts=BLOG_POSTS)


@app.route("/contact", methods=["GET", "POST"])
def contact():
    form = {}
    if request.method == "POST":
        form = {k: request.form.get(k, "").strip() for k in ("name", "email", "message")}
        if not form["name"] or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", form["email"]) or len(form["message"]) < 5:
            flash("Please enter your name, a valid email and a message.", "error")
        else:
            form["name"], form["message"] = form["name"][:80], form["message"][:3000]
            ex("INSERT INTO contact_messages(name,email,message) VALUES(?,?,?)", (form["name"], form["email"], form["message"]))
            mail_contact(form["name"], form["email"], form["message"])
            flash("Thanks! Your message was received. Check your inbox for a confirmation." if mail_configured()
                  else "Thanks! Your message was received and saved.", "success")
            return redirect(url_for("contact"))
    return render_template("contact.html", form=form)


# =============================================================================
# AUTH
# =============================================================================
@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        f = {k: request.form.get(k, "").strip() for k in ("username", "email", "full_name", "password")}
        err = None
        if not re.fullmatch(r"[A-Za-z0-9_.-]{3,30}", f["username"]):
            err = "Username must be 3-30 letters, numbers, dots, dashes or underscores."
        elif not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", f["email"]):
            err = "Enter a valid email address."
        elif len(f["password"]) < 6:
            err = "Password must be at least 6 characters."
        elif q("SELECT 1 FROM users WHERE username=? OR (email=? AND email!='')", (f["username"], f["email"]), one=True):
            err = "That username or email is already registered."
        if err:
            flash(err, "error")
            return render_template("register.html", form=f)
        ex("INSERT INTO users(username,email,password_hash,full_name) VALUES(?,?,?,?)",
           (f["username"], f["email"], generate_password_hash(f["password"]), f["full_name"][:80]))
        flash("Account created - you can log in now.", "success")
        return redirect(url_for("login"))
    return render_template("register.html", form={})


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        ident, pw = request.form.get("username", "").strip(), request.form.get("password", "")
        u = q("SELECT * FROM users WHERE username=? OR (email=? AND email!='')", (ident, ident), one=True)
        if u and check_password_hash(u["password_hash"], pw):
            guest = session.get("gcart")
            session.clear()
            session.permanent = True
            session["uid"] = u["id"]
            if guest:
                merge_guest_cart(f"g{guest}", f"u{u['id']}")
            nxt = request.form.get("next") or request.args.get("next")
            flash(f"Welcome back, {u['full_name'] or u['username']}!", "success")
            if is_safe_next(nxt):
                return redirect(nxt)
            return redirect(url_for("admin_dashboard" if u["role"] == "admin" else "index"))
        flash("Invalid username or password.", "error")
    return render_template("login.html", next=request.args.get("next", ""))


@app.post("/logout")
def logout():
    session.clear()
    flash("You have been logged out.", "info")
    return redirect(url_for("index"))


@app.route("/account", methods=["GET", "POST"])
@login_required
def account():
    u = current_user()
    if request.method == "POST":
        email = request.form.get("email", "").strip()
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            flash("Enter a valid email address.", "error")
        elif q("SELECT 1 FROM users WHERE email=? AND id!=?", (email, u["id"]), one=True):
            flash("That email is used by another account.", "error")
        else:
            ex("UPDATE users SET full_name=?, email=?, phone=?, address=? WHERE id=?",
               (request.form.get("full_name", "").strip()[:80], email, request.form.get("phone", "").strip()[:20],
                request.form.get("address", "").strip()[:400], u["id"]))
            flash("Profile updated.", "success")
        return redirect(url_for("account"))
    return render_template("account.html")


@app.post("/account/password")
@login_required
def account_password():
    u = current_user()
    old, new = request.form.get("old_password", ""), request.form.get("new_password", "")
    if not check_password_hash(u["password_hash"], old):
        flash("Current password is incorrect.", "error")
    elif len(new) < 6:
        flash("New password must be at least 6 characters.", "error")
    else:
        ex("UPDATE users SET password_hash=? WHERE id=?", (generate_password_hash(new), u["id"]))
        flash("Password changed.", "success")
    return redirect(url_for("account"))


# =============================================================================
# CART / CHECKOUT / ORDERS
# =============================================================================
def wants_json():
    return request.headers.get("X-Requested-With") == "fetch" or request.is_json


@app.post("/cart/add")
def cart_add():
    pid = request.form.get("product_id", type=int) or (request.get_json(silent=True) or {}).get("product_id")
    qty = max(1, min(request.form.get("qty", 1, type=int) or 1, 10))
    p = q("SELECT id, name FROM products WHERE id=? AND active=1", (pid,), one=True)
    if not p:
        if wants_json():
            return jsonify(ok=False, message="Product not found."), 404
        abort(404)
    ex("""INSERT INTO cart_items(cart_key,product_id,qty) VALUES(?,?,?)
          ON CONFLICT(cart_key,product_id) DO UPDATE SET qty=MIN(qty+excluded.qty,20)""", (cart_key(), p["id"], qty))
    if wants_json():
        return jsonify(ok=True, count=cart_count(), message=f"{p['name']} added to cart")
    flash(f"{p['name']} added to cart.", "success")
    if request.form.get("go") == "checkout":
        return redirect(url_for("checkout"))
    return redirect(request.form.get("back") if is_safe_next(request.form.get("back")) else url_for("cart"))


@app.route("/cart")
def cart():
    rows = cart_rows()
    return render_template("cart.html", rows=rows, total=sum(r["price"] * r["qty"] for r in rows))


@app.post("/cart/update")
def cart_update():
    pid, qty = request.form.get("product_id", type=int), request.form.get("qty", type=int) or 0
    if qty <= 0:
        ex("DELETE FROM cart_items WHERE cart_key=? AND product_id=?", (cart_key(), pid))
    else:
        ex("UPDATE cart_items SET qty=? WHERE cart_key=? AND product_id=?", (min(qty, 20), cart_key(), pid))
    return redirect(url_for("cart"))


@app.post("/cart/remove")
def cart_remove():
    ex("DELETE FROM cart_items WHERE cart_key=? AND product_id=?", (cart_key(), request.form.get("product_id", type=int)))
    return redirect(url_for("cart"))


@app.route("/checkout", methods=["GET", "POST"])
@login_required
def checkout():
    u, rows = current_user(), cart_rows()
    if not rows:
        flash("Your cart is empty.", "info")
        return redirect(url_for("shop"))
    total = sum(r["price"] * r["qty"] for r in rows)
    if request.method == "POST":
        f = {k: request.form.get(k, "").strip() for k in ("name", "email", "phone", "address", "payment_method")}
        if not f["name"] or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", f["email"]) or len(f["address"]) < 8 \
                or not re.fullmatch(r"[0-9+\-\s()]{7,20}", f["phone"]) or f["payment_method"] not in PAYMENT_METHODS:
            flash("Please fill in your name, a valid email, phone, full address and payment method.", "error")
            return render_template("checkout.html", rows=rows, total=total, form=f, methods=PAYMENT_METHODS)
        db = get_db()
        cur = db.execute("INSERT INTO orders(user_id,name,email,phone,address,payment_method,total) VALUES(?,?,?,?,?,?,?)",
                         (u["id"], f["name"][:80], f["email"], f["phone"], f["address"][:400], f["payment_method"], total))
        oid = cur.lastrowid
        for r in rows:   # prices are re-read from the DB at checkout - never trusted from the browser
            db.execute("INSERT INTO order_items(order_id,product_id,name,price,qty,image_url) VALUES(?,?,?,?,?,?)",
                       (oid, r["product_id"], r["name"], r["price"], r["qty"], r["image_url"]))
        db.execute("DELETE FROM cart_items WHERE cart_key=?", (cart_key(),))
        db.commit()
        order = q("SELECT * FROM orders WHERE id=?", (oid,), one=True)
        items = [dict(name=r["name"], price=r["price"], qty=r["qty"]) for r in rows]
        mail_order_placed(order, items)
        flash(f"Order #SS-{oid} placed! A receipt is on its way to {f['email']}." if mail_configured()
              else f"Order #SS-{oid} placed successfully!", "success")
        return redirect(url_for("orders"))
    form = dict(name=u["full_name"], email=u["email"], phone=u["phone"], address=u["address"], payment_method=PAYMENT_METHODS[0])
    return render_template("checkout.html", rows=rows, total=total, form=form, methods=PAYMENT_METHODS)


@app.route("/orders")
@login_required
def orders():
    rows = q("SELECT * FROM orders WHERE user_id=? ORDER BY id DESC", (current_user()["id"],))
    data = [dict(o=o, items=q("SELECT * FROM order_items WHERE order_id=?", (o["id"],))) for o in rows]
    return render_template("orders.html", data=data)


# =============================================================================
# VIRTUAL TRY-ON  -  ROUTES   (/tryon, /api/tryon/process, /tryon/download/<file>)
# =============================================================================
_demo = {"img": None}
TOKEN_RE = re.compile(r"^u_[0-9a-f]{16}$")
LOOK_RE = re.compile(r"^look_[0-9a-f]{16}\.(jpg|png)$")


def demo_person():
    if _demo["img"] is None:
        _demo["img"] = sanitize_image((STATIC_DIR / "images" / "boy_image.png").read_bytes())
    return _demo["img"].copy()


def store_person(img):
    token = "u_" + uuid.uuid4().hex[:16]
    img.save(DIR_USER / f"{token}.jpg", "JPEG", quality=92)
    return token


def load_person(token):
    if token == "demo":
        return demo_person()
    if TOKEN_RE.match(token or ""):
        f = DIR_USER / f"{token}.jpg"
        if f.exists():
            try:
                with Image.open(f) as im:
                    return im.convert("RGB")
            except Exception:
                return None
    return None


def store_result(img, ext="jpg"):
    name = f"look_{uuid.uuid4().hex[:16]}.{ext}"
    if ext == "png":
        img.save(DIR_OUT / name, "PNG")
    else:
        img.convert("RGB").save(DIR_OUT / name, "JPEG", quality=93)
    return name


def tryon_products():
    return q("SELECT * FROM products WHERE active=1 AND tryon_enabled=1 ORDER BY id")


@app.route("/tryon")
def tryon():
    prods = tryon_products()
    pid = request.args.get("product_id", type=int)
    sel = next((p for p in prods if p["id"] == pid), None) or (prods[0] if prods else None)
    return render_template("tryon.html", products=prods, selected=sel)


@app.post("/api/tryon/process")
def api_tryon_process():
    """Zero-failure pipeline: sanitize -> (Tier 1 AI | Tier 2 pose warp | Tier 3 smart fallback)."""
    t0 = time.time()
    notices = []
    try:
        pid = request.form.get("product_id", type=int)
        product = q("SELECT * FROM products WHERE active=1 AND id=?", (pid,), one=True)
        if product is None:
            product = next(iter(tryon_products()), None)
        if product is None:
            return jsonify(ok=False, message="No garments are available yet."), 404
        person, token, is_demo = None, None, False
        up = request.files.get("photo")
        if up is not None and up.filename:
            try:
                person = sanitize_image(up.stream)
                token = store_person(person)
            except UnreadableImage as e:
                log.info("unreadable upload (%s)", e)
                notices.append("We couldn't read that file, so we're showing our demo model. "
                               "Try a JPG, PNG, WEBP, HEIC or BMP photo.")
        if person is None:
            tk = request.form.get("person_token", "")
            person = load_person(tk) if tk else None
            if person is not None:
                token = tk
            elif tk:
                notices.append("Your earlier photo expired (photos are removed after 1 hour). Please upload it again.")
        if person is None:
            person, token, is_demo = demo_person(), "demo", True
        res = run_tryon(person, token, product)
        name = store_result(res["image"])
        gpath = garment_cache_path(product)
        if not gpath.exists():       # garment was served from the short-lived "source offline" cache
            gpath = DIR_GARMENTS / ("tmp_" + gpath.name)
            if not gpath.exists():
                res["garment"].save(gpath, "PNG")
        return jsonify(
            ok=True, tier=res["tier"], tier_label=TIER_LABELS[res["tier"]], notices=notices + res["notes"],
            person_token=token, is_demo=is_demo,
            person_url=(url_for("static", filename="images/boy_image.png") if is_demo else
                        url_for("static", filename=f"uploads/tryon_user/{token}.jpg")),
            result_url=url_for("static", filename=f"uploads/tryon_out/{name}"),
            download_url=url_for("tryon_download", filename=name),
            garment_url=url_for("static", filename=f"uploads/garments_clean/{gpath.name}"),
            placement=res["placement"], size=list(person.size),
            product=dict(id=product["id"], name=product["name"], price=product["price"], type=product["garment_type"]),
            ms=int((time.time() - t0) * 1000))
    except Exception:
        log.exception("tryon pipeline crashed - serving emergency fallback")
        try:
            person = demo_person()
            name = store_result(person)
            return jsonify(ok=True, tier=3, tier_label=TIER_LABELS[3], is_demo=True, person_token="demo",
                           notices=["Something went wrong while fitting the outfit - drag it into place manually."],
                           person_url=url_for("static", filename="images/boy_image.png"),
                           result_url=url_for("static", filename=f"uploads/tryon_out/{name}"),
                           download_url=url_for("tryon_download", filename=name),
                           garment_url=url_for("product_placeholder", pid=request.form.get("product_id", 0, type=int)),
                           placement=dict(cx=.5, cy=.38, w=.5, rot=0, aspect=1.0, mode="center"),
                           size=list(person.size), product=None, ms=int((time.time() - t0) * 1000))
        except Exception:
            return jsonify(ok=False, message="Try-on is temporarily unavailable. Please refresh and try again."), 200


@app.post("/api/tryon/save")
def api_tryon_save():
    """Stores the studio (hand-adjusted) canvas so it can be downloaded."""
    up = request.files.get("image")
    try:
        img = sanitize_image(up.stream, max_side=1600) if up else None
    except UnreadableImage:
        img = None
    if img is None:
        return jsonify(ok=False, message="Couldn't save that look."), 400
    name = store_result(img)
    return jsonify(ok=True, result_url=url_for("static", filename=f"uploads/tryon_out/{name}"),
                   download_url=url_for("tryon_download", filename=name))


@app.route("/tryon/download/<filename>")
def tryon_download(filename):
    if not LOOK_RE.match(filename):
        abort(404)
    f = DIR_OUT / filename
    if not f.exists():
        flash("That look has expired - try-on images are kept for 1 hour. Create it again to download.", "info")
        return redirect(url_for("tryon"))
    return send_file(f, as_attachment=True, download_name="stylesphere-final-look" + f.suffix, max_age=0)


# =============================================================================
# ADMIN
# =============================================================================
def save_product_upload(storage, keep_alpha=False):
    """Validate + store an admin-uploaded image; returns a /static/... path or ''."""
    if not storage or not storage.filename:
        return ""
    with Image.open(storage.stream) as im:
        im.load()
        im = ImageOps.exif_transpose(im)
        im.thumbnail((1600, 1600), Image.LANCZOS)
        has_alpha = im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info)
        name = f"{uuid.uuid4().hex[:12]}"
        if keep_alpha and has_alpha:
            name += ".png"
            im.convert("RGBA").save(DIR_PRODUCTS / name, "PNG")
        else:
            name += ".jpg"
            flat = Image.new("RGB", im.size, (255, 255, 255))
            rgba = im.convert("RGBA")
            flat.paste(rgba, mask=rgba.split()[-1])
            flat.save(DIR_PRODUCTS / name, "JPEG", quality=92)
    return f"/static/uploads/products/{name}"


@app.route("/admin")
@admin_required
def admin_dashboard():
    orders_ = q("SELECT * FROM orders ORDER BY id DESC LIMIT 100")
    data = [dict(o=o, items=q("SELECT * FROM order_items WHERE order_id=?", (o["id"],))) for o in orders_]
    stats = dict(
        orders=q("SELECT COUNT(*) n FROM orders", one=True)["n"],
        revenue=q("SELECT COALESCE(SUM(total),0) n FROM orders WHERE status!='Cancelled'", one=True)["n"],
        users=q("SELECT COUNT(*) n FROM users", one=True)["n"],
        messages=q("SELECT COUNT(*) n FROM contact_messages", one=True)["n"])
    return render_template(
        "admin.html", data=data, stats=stats, statuses=ORDER_STATUSES,
        products=q("SELECT * FROM products ORDER BY id DESC"), users=q("SELECT * FROM users ORDER BY id"),
        messages=q("SELECT * FROM contact_messages ORDER BY id DESC LIMIT 50"),
        emails=q("SELECT * FROM email_log ORDER BY id DESC LIMIT 25"),
        mail_ok=mail_configured(), vton_on=bool(env("VTON_API_TOKEN")), edit=q(
            "SELECT * FROM products WHERE id=?", (request.args.get("edit", type=int),), one=True))


@app.post("/admin/product/save")
@admin_required
def admin_product_save():
    f = request.form
    pid = f.get("id", type=int)
    try:
        price, mrp = max(0, int(float(f.get("price", 0)))), max(0, int(float(f.get("mrp") or 0)))
    except ValueError:
        flash("Price must be a number.", "error")
        return redirect(url_for("admin_dashboard"))
    name = f.get("name", "").strip()[:100]
    if not name or price <= 0:
        flash("Product name and a price above 0 are required.", "error")
        return redirect(url_for("admin_dashboard"))
    old = q("SELECT * FROM products WHERE id=?", (pid,), one=True) if pid else None
    try:
        img = save_product_upload(request.files.get("image_file")) or f.get("image_url", "").strip()
        gimg = save_product_upload(request.files.get("garment_file"), keep_alpha=True) or \
            (old["garment_image"] if old else "")
    except Exception as e:
        flash(f"That image could not be read: {e}", "error")
        return redirect(url_for("admin_dashboard"))
    gtype = f.get("garment_type") if f.get("garment_type") in GARMENT_CFG else "top"
    cat = f.get("category") if f.get("category") in dict(CATEGORIES) else "men"
    color = f.get("color", "#444444") if re.fullmatch(r"#[0-9a-fA-F]{6}", f.get("color", "")) else "#444444"
    vals = (name, price, mrp, cat, gtype, f.get("description", "").strip()[:400], img, gimg, color,
            1 if f.get("tryon_enabled") else 0, 1 if f.get("active", "1") else 0)
    if old:
        ex("""UPDATE products SET name=?,price=?,mrp=?,category=?,garment_type=?,description=?,image_url=?,
              garment_image=?,color=?,tryon_enabled=?,active=? WHERE id=?""", vals + (old["id"],))
        purge_garment_cache(old["id"])
        flash(f"Updated {name}.", "success")
    else:
        ex("""INSERT INTO products(name,price,mrp,category,garment_type,description,image_url,garment_image,color,
              tryon_enabled,active) VALUES(?,?,?,?,?,?,?,?,?,?,?)""", vals)
        flash(f"Added {name}.", "success")
    return redirect(url_for("admin_dashboard") + "#products")


@app.post("/admin/product/<int:pid>/delete")
@admin_required
def admin_product_delete(pid):
    ex("DELETE FROM products WHERE id=?", (pid,))
    purge_garment_cache(pid)
    flash("Product deleted.", "info")
    return redirect(url_for("admin_dashboard") + "#products")


@app.post("/admin/order-status/<int:oid>")
@admin_required
def admin_order_status(oid):
    order = q("SELECT * FROM orders WHERE id=?", (oid,), one=True)
    new = request.form.get("status", "")
    if order is None:
        abort(404)
    if new not in ORDER_STATUSES:
        flash("Unknown status.", "error")
    elif new != order["status"]:
        ex("UPDATE orders SET status=? WHERE id=?", (new, oid))
        mail_status(order, order["status"], new)
        flash(f"Order #SS-{oid} marked {new}." + (" Customer notified by email." if mail_configured() else ""), "success")
    return redirect(url_for("admin_dashboard") + "#orders")


@app.post("/admin/message/<int:mid>/delete")
@admin_required
def admin_message_delete(mid):
    ex("DELETE FROM contact_messages WHERE id=?", (mid,))
    return redirect(url_for("admin_dashboard") + "#messages")


@app.post("/admin/user/<int:uid>/role")
@admin_required
def admin_user_role(uid):
    me_ = current_user()
    u = q("SELECT * FROM users WHERE id=?", (uid,), one=True)
    if u and u["id"] != me_["id"]:
        ex("UPDATE users SET role=? WHERE id=?", ("user" if u["role"] == "admin" else "admin", uid))
    else:
        flash("You can't change your own role.", "error")
    return redirect(url_for("admin_dashboard") + "#users")


@app.post("/admin/user/<int:uid>/delete")
@admin_required
def admin_user_delete(uid):
    if uid == current_user()["id"]:
        flash("You can't delete your own account.", "error")
    else:
        ex("DELETE FROM users WHERE id=?", (uid,))
        ex("DELETE FROM cart_items WHERE cart_key=?", (f"u{uid}",))
    return redirect(url_for("admin_dashboard") + "#users")


@app.post("/admin/rebuild-garments")
@admin_required
def admin_rebuild_garments():
    for f in DIR_GARMENTS.glob("p*_*.png"):
        f.unlink(missing_ok=True)
    threading.Thread(target=prewarm_garments, daemon=True).start()
    flash("Garment cache cleared - cut-outs are being rebuilt in the background.", "success")
    return redirect(url_for("admin_dashboard"))


# =============================================================================
# ERRORS + SECURITY HEADERS
# =============================================================================
def _error(code, title, msg):
    if request.path.startswith("/api/"):
        return jsonify(ok=False, message=msg), code
    return render_template("error.html", code=code, title=title, msg=msg), code


@app.errorhandler(403)
def _e403(_e):
    return _error(403, "Access denied", "You don't have permission to view this page.")


@app.errorhandler(404)
def _e404(_e):
    return _error(404, "Page not found", "We couldn't find what you were looking for.")


@app.errorhandler(413)
def _e413(_e):
    return _error(413, "File too large", "That upload is over 25 MB. Please choose a smaller photo.")


@app.errorhandler(500)
def _e500(_e):
    return _error(500, "Something went wrong", "An unexpected error occurred. Please try again.")


@app.after_request
def _headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    resp.headers.setdefault("Permissions-Policy", "camera=(self)")
    return resp


# =============================================================================
# BOOTSTRAP
# =============================================================================
_boot_lock, _booted = threading.Lock(), [False]


def bootstrap():
    with _boot_lock:
        if _booted[0]:
            return
        _booted[0] = True
        init_db()
        cleanup_temp_files()
        threading.Thread(target=_cleanup_loop, daemon=True).start()
        if env("PREWARM_GARMENTS", "1") == "1":
            threading.Thread(target=prewarm_garments, daemon=True).start()


bootstrap()

if __name__ == "__main__":
    port = int(env("PORT", "5000"))
    print(f"\n  Stylesphere running at http://127.0.0.1:{port}\n  {CREDIT}\n")
    app.run(host=env("HOST", "127.0.0.1"), port=port, debug=env("FLASK_DEBUG") == "1", use_reloader=False, threaded=True)

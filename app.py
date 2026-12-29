"""MeshMaker: storefront for 3D printed items, plus an admin portal to manage products, orders and requests.

Data lives in data/ (SQLite database + uploaded product photos); back that folder up.
No online payments: checkout creates an order request that the shop confirms with the customer.
"""
import json
import os
import re
import secrets
import sqlite3
import string
import time
from contextlib import closing
from functools import wraps
from urllib.parse import quote

import click
from flask import (Flask, abort, flash, g, jsonify, redirect, render_template, request, send_from_directory,
                   session, url_for)
from PIL import Image, ImageOps, UnidentifiedImageError
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get('PRINTNEST_DATA', os.path.join(ROOT, 'data'))
UPLOADS = os.path.join(DATA, 'uploads')
DB = os.path.join(DATA, 'shop.db')
os.makedirs(UPLOADS, exist_ok=True)

IMAGE_MAX, THUMB_MAX = 1600, 640       # px, long side
MAX_IMAGES_PER_PRODUCT = 12
ORDER_STATUSES = ['new', 'confirmed', 'printing', 'shipped', 'completed', 'cancelled']
REQUEST_STATUSES = ['new', 'quoted', 'accepted', 'closed']
DEFAULT_SETTINGS = {
    'currency': 'AED',
    'shipping_fee': '0',          # flat fee, in major units
    'free_shipping_over': '0',    # 0 = off
    'whatsapp': '',               # e.g. 9198XXXXXXXX; 10-digit numbers get +91 (wa_number) -> order chat on WhatsApp
    'email': '',
    'tagline': 'Designed with care. Printed layer by layer.',
}


def secret_key():
    path = os.path.join(DATA, 'secret_key')
    if not os.path.exists(path):
        with open(path, 'w') as f:
            f.write(secrets.token_hex(32))
        os.chmod(path, 0o600)
    with open(path) as f:
        return f.read().strip()


app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)  # behind nginx: real client IP + https
app.secret_key = os.environ.get('PRINTNEST_SECRET') or secret_key()
app.config.update(MAX_CONTENT_LENGTH=60 * 1024 * 1024, SESSION_COOKIE_SAMESITE='Lax', SESSION_COOKIE_HTTPONLY=True)


# ---------------------------------------------------------------- database

def q(sql, *args, one=False):
    with closing(sqlite3.connect(DB)) as c, c:
        c.row_factory = sqlite3.Row
        c.execute('PRAGMA foreign_keys = ON')
        rows = [dict(r) for r in c.execute(sql, args)]
    return (rows[0] if rows else None) if one else rows


def init_db():
    with closing(sqlite3.connect(DB)) as c, c:
        c.execute('PRAGMA journal_mode = WAL')
        c.executescript('''
        CREATE TABLE IF NOT EXISTS admin_users (
            id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE COLLATE NOCASE, password_hash TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS categories (
            id INTEGER PRIMARY KEY, name TEXT NOT NULL, slug TEXT NOT NULL UNIQUE, position INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS products (
            id INTEGER PRIMARY KEY, slug TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
            short_desc TEXT NOT NULL DEFAULT '', description TEXT NOT NULL DEFAULT '',
            price INTEGER NOT NULL,                 -- minor units (fils/cents)
            compare_price INTEGER,                  -- "was" price, shown struck through
            category_id INTEGER REFERENCES categories(id) ON DELETE SET NULL,
            material TEXT NOT NULL DEFAULT '', dimensions TEXT NOT NULL DEFAULT '', print_time TEXT NOT NULL DEFAULT '',
            colors TEXT NOT NULL DEFAULT '',        -- comma separated
            stock INTEGER,                          -- NULL = made to order (unlimited)
            featured INTEGER NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS product_images (
            id INTEGER PRIMARY KEY, product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
            file TEXT NOT NULL, position INTEGER NOT NULL DEFAULT 0);
        CREATE INDEX IF NOT EXISTS product_images_product ON product_images (product_id, position);
        CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY, ref TEXT NOT NULL UNIQUE, name TEXT NOT NULL, email TEXT NOT NULL,
            phone TEXT NOT NULL, address TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
            items TEXT NOT NULL,                    -- JSON snapshot: name/price/qty/color at time of order
            subtotal INTEGER NOT NULL, shipping INTEGER NOT NULL, total INTEGER NOT NULL, currency TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'new', admin_note TEXT NOT NULL DEFAULT '', ip TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS requests (
            id INTEGER PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL, phone TEXT NOT NULL DEFAULT '',
            idea TEXT NOT NULL, size TEXT NOT NULL DEFAULT '', budget TEXT NOT NULL DEFAULT '', link TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'new', admin_note TEXT NOT NULL DEFAULT '', ip TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        -- seasonal backgrounds: images shown blurred behind the whole shop (e.g. Christmas)
        CREATE TABLE IF NOT EXISTS themes (
            id INTEGER PRIMARY KEY, name TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 0,
            start_date TEXT, end_date TEXT,          -- optional YYYY-MM-DD window (inclusive); empty = no limit
            blur INTEGER NOT NULL DEFAULT 8,         -- px
            dim INTEGER NOT NULL DEFAULT 60,         -- % of the page colour laid over the images (readability)
            interval INTEGER NOT NULL DEFAULT 8,     -- seconds per image when there are several
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS theme_images (
            id INTEGER PRIMARY KEY, theme_id INTEGER NOT NULL REFERENCES themes(id) ON DELETE CASCADE,
            file TEXT NOT NULL, position INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS login_attempts (ip TEXT NOT NULL, ts REAL NOT NULL);
        -- customer reviews: shown on the product page only after an admin approves them
        CREATE TABLE IF NOT EXISTS reviews (
            id INTEGER PRIMARY KEY, product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
            device_id TEXT NOT NULL,                -- browser device id (cookie + localStorage): one review per product
            name TEXT NOT NULL, rating INTEGER NOT NULL CHECK (rating BETWEEN 1 AND 5), body TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending', -- pending / approved / rejected
            ip TEXT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, reviewed_at TEXT,
            UNIQUE (product_id, device_id));
        CREATE INDEX IF NOT EXISTS reviews_product ON reviews (product_id, status);
        ''')
        # columns added after launch
        if 'pinned' not in {r[1] for r in c.execute('PRAGMA table_info(categories)')}:
            c.execute('ALTER TABLE categories ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0')


init_db()


def settings():
    if 'settings' not in g:
        g.settings = {**DEFAULT_SETTINGS, **{r['key']: r['value'] for r in q('SELECT key, value FROM settings')}}
    return g.settings


# ---------------------------------------------------------------- helpers

def slugify(text):
    return re.sub(r'[^a-z0-9]+', '-', text.lower()).strip('-')[:60] or 'item'


def unique_slug(table, base, exclude_id=None):
    slug, n = base, 2
    while q(f'SELECT 1 FROM {table} WHERE slug = ? AND id IS NOT ?', slug, exclude_id):
        slug, n = f'{base}-{n}', n + 1
    return slug


def to_minor(value):
    """'49.50' -> 4950. Returns None for blank, raises ValueError for junk/negative."""
    value = (value or '').strip().replace(',', '')
    if not value:
        return None
    m = re.fullmatch(r'(\d{1,9})(?:\.(\d{1,2}))?', value)
    if not m:
        raise ValueError(value)
    return int(m.group(1)) * 100 + int((m.group(2) or '0').ljust(2, '0'))


DEFAULT_COUNTRY_CODE = '91'   # the shop is in India: 10-digit numbers get +91


@app.template_filter('wa')
def wa_number(raw):
    """Phone number as wa.me wants it: digits with the country code (98765 43210 / 098765... -> 9198765...)."""
    digits = re.sub(r'\D', '', raw or '')
    if len(digits) == 11 and digits.startswith('0'):
        digits = digits[1:]
    return DEFAULT_COUNTRY_CODE + digits if len(digits) == 10 else digits


def order_whatsapp_text(o):
    """Message the buyer sends us right after ordering: order number, products (name + id), total."""
    lines = [f"Hi MeshMaker! I just placed order {o['ref']} and would like to pay.", '']
    for i in o['items']:
        extra = ', '.join(x for x in (i.get('color'), f"Qty {i['qty']}") if x)
        lines.append(f"• {i['name']} (ID {i['id']}) — {extra} — {money(i['line'])}")
    lines += ['', f"Total: {money(o['total'])}" + (' incl. delivery' if o['shipping'] else ' (free delivery)'),
              f"Name: {o['name']}", '', 'Please share the payment details.']
    return '\n'.join(lines)


@app.template_filter('money')
def money(minor):
    if minor is None:
        return ''
    amount = minor / 100
    text = f'{amount:,.0f}' if minor % 100 == 0 else f'{amount:,.2f}'
    return f"{settings()['currency']} {text}"


@app.template_filter('colors')
def color_list(text):
    return [c.strip() for c in (text or '').split(',') if c.strip()]


SWATCHES = {
    'black': '#1d1d1f', 'white': '#f7f7f5', 'grey': '#9a9a9f', 'gray': '#9a9a9f', 'silver': '#c4c6cc', 'red': '#e0352b',
    'orange': '#ff7a1a', 'yellow': '#ffd21f', 'gold': '#d4a72c', 'green': '#2fa84f', 'mint': '#8fe3c4',
    'teal': '#19b39b', 'blue': '#2f6fe0', 'navy': '#1f2f5c', 'sky': '#7cc4f5', 'purple': '#7a4ce0',
    'violet': '#7a5cff', 'pink': '#ff7eb6', 'brown': '#8a5a3b', 'wood': '#b98a5a', 'beige': '#e7d9bf',
    'cream': '#f3ead6', 'bronze': '#a8713a', 'copper': '#b8693d', 'transparent': '#dfe9ee', 'clear': '#dfe9ee',
    'rainbow': 'conic-gradient(#ff5a5a, #ffd21f, #2fa84f, #2f6fe0, #7a4ce0, #ff5a5a)',
    'marble': 'linear-gradient(135deg, #f2f2f0, #c9c9c7 45%, #f2f2f0 55%, #b9b9b7)',
    'glow': '#c6ff7a',
}


@app.template_filter('swatch')
def swatch(name):
    """'Matte Black' -> #1d1d1f; unknown names get a neutral grey."""
    words = re.findall(r'[a-z]+', (name or '').lower())
    for w in reversed(words):
        if w in SWATCHES:
            return SWATCHES[w]
    return '#c8c4ba'


def product_images(pid):
    return q('SELECT * FROM product_images WHERE product_id = ? ORDER BY position, id', pid)


def with_images(products):
    """Attach first two images (card shows the 2nd on hover) without N+1 queries."""
    if not products:
        return products
    ids = [p['id'] for p in products]
    rows = q(f'SELECT * FROM product_images WHERE product_id IN ({",".join("?" * len(ids))}) ORDER BY position, id', *ids)
    by = {}
    for r in rows:
        by.setdefault(r['product_id'], []).append(r)
    for p in products:
        p['images'] = by.get(p['id'], [])
    return products


def save_image(file_storage):
    """Validate an upload, auto-rotate, resize; store as WebP (+ thumbnail). Returns the base filename."""
    try:
        img = Image.open(file_storage.stream)
        img.verify()                      # rejects non-images / truncated files
        file_storage.stream.seek(0)
        img = ImageOps.exif_transpose(Image.open(file_storage.stream))
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        return None
    img = img.convert('RGBA' if img.mode in ('RGBA', 'LA', 'P') else 'RGB')
    name = secrets.token_hex(8)
    big = img.copy()
    big.thumbnail((IMAGE_MAX, IMAGE_MAX))
    big.save(os.path.join(UPLOADS, f'{name}.webp'), 'WEBP', quality=86, method=4)
    img.thumbnail((THUMB_MAX, THUMB_MAX))
    img.save(os.path.join(UPLOADS, f'{name}_t.webp'), 'WEBP', quality=82, method=4)
    return name


def delete_image_files(name):
    for suffix in ('.webp', '_t.webp'):
        try:
            os.remove(os.path.join(UPLOADS, name + suffix))
        except FileNotFoundError:
            pass


@app.template_global()
def asset(filename):
    """Static URL with the file's mtime, so browsers and Cloudflare pick up new CSS/JS right after a change."""
    return url_for('static', filename=filename, v=int(os.path.getmtime(os.path.join(app.static_folder, filename))))


@app.template_global()
def img_url(name, thumb=False):
    return url_for('media', filename=f"{name}{'_t' if thumb else ''}.webp")


# ---------------------------------------------------------------- CSRF + auth

def csrf_token():
    if 'csrf' not in session:
        session['csrf'] = secrets.token_urlsafe(32)
    return session['csrf']


app.jinja_env.globals['csrf_token'] = csrf_token


@app.before_request
def before():
    g.admin = q('SELECT id, username FROM admin_users WHERE id = ?', session['admin_id'], one=True) \
        if session.get('admin_id') else None
    if request.method == 'POST':
        sent = request.form.get('csrf') or request.headers.get('X-CSRF-Token')
        if not sent or not secrets.compare_digest(sent, session.get('csrf', '')):
            abort(400, 'Your session expired. Please go back, refresh the page and try again.')


def theme_images(tid):
    return q('SELECT * FROM theme_images WHERE theme_id = ? ORDER BY position, id', tid)


def current_theme_id():
    """Newest enabled theme whose date window includes today (server date, UTC), or None."""
    today = time.strftime('%Y-%m-%d', time.gmtime())
    row = q('SELECT t.id FROM themes t WHERE t.enabled = 1 AND (t.start_date IS NULL OR t.start_date <= ?) '
            'AND (t.end_date IS NULL OR t.end_date >= ?) AND EXISTS (SELECT 1 FROM theme_images i WHERE i.theme_id = t.id) '
            'ORDER BY t.id DESC LIMIT 1', today, today, one=True)
    return row['id'] if row else None


def seasonal_background():
    """Theme to draw behind the shop: an admin preview (?preview_theme=<id>) or the current one."""
    if request.path.startswith('/admin'):
        return None
    preview = request.args.get('preview_theme', '')
    tid = int(preview) if g.get('admin') and preview.isdigit() else current_theme_id()
    t = q('SELECT * FROM themes WHERE id = ?', tid, one=True) if tid else None
    if t:
        t['images'] = theme_images(t['id'])
        t['preview'] = tid != current_theme_id()
    return t if t and t['images'] else None


@app.context_processor
def inject():
    return {'store': settings(), 'now_year': time.gmtime().tm_year, 'seasonal': seasonal_background(), 'nav_categories': q(
        'SELECT c.*, COUNT(p.id) AS n FROM categories c JOIN products p ON p.category_id = c.id AND p.active = 1 '
        'GROUP BY c.id ORDER BY c.pinned DESC, c.position, c.name')}


DEVICE_COOKIE = 'mm_device'
DEVICE_RE = re.compile(r'[0-9a-f]{32}')


def device_id():
    """This browser's device id: from the cookie, else a new one that remember_device() saves."""
    if 'device_id' not in g:
        d = request.cookies.get(DEVICE_COOKIE, '')
        g.device_id = d if DEVICE_RE.fullmatch(d) else None
        g.new_device_id = None if g.device_id else secrets.token_hex(16)
    return g.device_id or g.new_device_id


@app.after_request
def remember_device(resp):
    if g.get('new_device_id'):
        # readable by JS (not HttpOnly) on purpose: site.js keeps a copy in localStorage and restores it from there
        resp.set_cookie(DEVICE_COOKIE, g.new_device_id, max_age=5 * 365 * 86400, samesite='Lax',
                        secure=request.is_secure)
    return resp


@app.template_global()
def admin_counts():
    """New orders / requests / reviews for the admin sidebar badges (once per request)."""
    if 'admin_counts' not in g:
        g.admin_counts = {
            'orders': q("SELECT COUNT(*) AS n FROM orders WHERE status = 'new'", one=True)['n'],
            'requests': q("SELECT COUNT(*) AS n FROM requests WHERE status = 'new'", one=True)['n'],
            'reviews': q("SELECT COUNT(*) AS n FROM reviews WHERE status = 'pending'", one=True)['n'],
        }
    return g.admin_counts


def admin_required(view):
    @wraps(view)
    def wrapped(*a, **kw):
        if not g.admin:
            return redirect(url_for('admin_login', next=request.full_path.rstrip('?')))
        return view(*a, **kw)
    return wrapped


def too_many_attempts(ip):
    q('DELETE FROM login_attempts WHERE ts < ?', time.time() - 900)
    return len(q('SELECT 1 FROM login_attempts WHERE ip = ?', ip)) >= 8   # 8 failures per 15 min


# ---------------------------------------------------------------- storefront

ACTIVE = 'p.active = 1'
PRODUCT_COLS = 'p.*, c.name AS category, c.slug AS category_slug'
PRODUCT_FROM = 'products p LEFT JOIN categories c ON c.id = p.category_id'


HOME_REVIEWS = 6


@app.get('/')
def home():
    featured = with_images(q(f'SELECT {PRODUCT_COLS} FROM {PRODUCT_FROM} WHERE {ACTIVE} AND p.featured = 1 '
                             'ORDER BY p.updated_at DESC LIMIT 8'))
    latest = with_images(q(f'SELECT {PRODUCT_COLS} FROM {PRODUCT_FROM} WHERE {ACTIVE} ORDER BY p.created_at DESC, p.id DESC LIMIT 8'))
    count = q(f'SELECT COUNT(*) AS n FROM products p WHERE {ACTIVE}', one=True)['n']
    # best approved reviews (ties: newest first) for the strip at the bottom of the page
    top_reviews = q("SELECT r.name, r.rating, r.body, p.name AS product_name, p.slug AS product_slug, "
                    '(SELECT file FROM product_images i WHERE i.product_id = p.id ORDER BY position, id LIMIT 1) AS image '
                    "FROM reviews r JOIN products p ON p.id = r.product_id "
                    f"WHERE r.status = 'approved' AND {ACTIVE} ORDER BY r.rating DESC, r.id DESC LIMIT {HOME_REVIEWS}")
    return render_template('index.html', featured=featured or latest, latest=latest, count=count, top_reviews=top_reviews)


SORTS = {'new': 'p.created_at DESC, p.id DESC', 'price-asc': 'p.price ASC', 'price-desc': 'p.price DESC',
         'name': 'p.name COLLATE NOCASE'}


@app.get('/shop')
@app.get('/shop/<category>')
def shop(category=None):
    term = request.args.get('q', '').strip()[:80]
    sort = request.args.get('sort', 'new')
    sort = sort if sort in SORTS else 'new'
    if 'category' in request.args:
        # the category dropdown submits ?category=<slug> ('' = All): redirect to the normal /shop/<slug> URL
        return redirect(url_for('shop', category=request.args['category'] or None,
                                q=term or None, sort=sort if sort != 'new' else None))
    cat = None
    where, args = [ACTIVE], []
    if category:
        cat = q('SELECT * FROM categories WHERE slug = ?', category, one=True) or abort(404)
        where.append('p.category_id = ?')
        args.append(cat['id'])
    if term:
        where.append('(p.name LIKE ? OR p.short_desc LIKE ? OR p.material LIKE ?)')
        args += [f'%{term}%'] * 3
    products = with_images(q(f'SELECT {PRODUCT_COLS} FROM {PRODUCT_FROM} WHERE {" AND ".join(where)} '
                             f'ORDER BY {SORTS[sort]}', *args))
    return render_template('shop.html', products=products, cat=cat, term=term, sort=sort)


@app.get('/product/<slug>')
def product(slug):
    p = q(f'SELECT {PRODUCT_COLS} FROM {PRODUCT_FROM} WHERE p.slug = ? AND {ACTIVE}', slug, one=True) or abort(404)
    p['images'] = product_images(p['id'])
    related = with_images(q(f'SELECT {PRODUCT_COLS} FROM {PRODUCT_FROM} WHERE {ACTIVE} AND p.id != ? '
                            'ORDER BY (p.category_id IS ?) DESC, RANDOM() LIMIT 4', p['id'], p['category_id']))
    reviews = q("SELECT name, rating, body, created_at FROM reviews WHERE product_id = ? AND status = 'approved' "
                'ORDER BY id DESC', p['id'])
    stats = {'n': len(reviews), 'avg': round(sum(r['rating'] for r in reviews) / len(reviews), 1) if reviews else 0}
    return render_template('product.html', p=p, related=related, reviews=reviews, stats=stats,
                           mine=my_review(p['id'], device_id()))


REVIEWS_PER_IP_HOUR = 6


def my_review(pid, dev):
    return q('SELECT name, rating, body, status FROM reviews WHERE product_id = ? AND device_id = ?', pid, dev, one=True)


@app.post('/product/<slug>/review')
def product_review(slug):
    """New review from the product page (fetch from site.js, or a plain form post without JS)."""
    p = q(f'SELECT p.id, p.slug FROM products p WHERE p.slug = ? AND {ACTIVE}', slug, one=True) or abort(404)
    f = request.form
    dev = device_id()
    if g.new_device_id and DEVICE_RE.fullmatch(f.get('device', '')):
        # the cookie was cleared but localStorage still had the id: keep using (and re-save) that one
        dev = g.device_id = f['device']
        g.new_device_id = dev
    name = ' '.join(f.get('name', '').split())[:60]
    body = f.get('body', '').strip()[:1500]
    rating = int(f['rating']) if f.get('rating', '').isdigit() and 1 <= int(f['rating']) <= 5 else 0

    def done(error=None, code=200):
        if request.headers.get('X-Requested-With') == 'fetch':
            return jsonify(ok=error is None, error=error, mine=my_review(p['id'], dev)), code
        if error:
            flash(error, 'error')
        return redirect(url_for('product', slug=p['slug']) + '#reviews')

    if my_review(p['id'], dev):
        return done('You have already reviewed this product.', 409)
    if not name or not rating or len(body) < 10:
        return done('Please add your name, a star rating and a review of at least 10 characters.', 400)
    if q("SELECT COUNT(*) AS n FROM reviews WHERE ip = ? AND created_at > datetime('now', '-1 hour')",
         request.remote_addr, one=True)['n'] >= REVIEWS_PER_IP_HOUR:
        return done('Too many reviews from your network. Please try again later.', 429)
    try:
        q('INSERT INTO reviews (product_id, device_id, name, rating, body, ip) VALUES (?, ?, ?, ?, ?, ?)',
          p['id'], dev, name, rating, body, request.remote_addr)
    except sqlite3.IntegrityError:          # double submit from the same device
        return done('You have already reviewed this product.', 409)
    return done()


@app.post('/api/cart')
def cart_lookup():
    """Current names/prices/images for the cart drawer (the browser only stores ids, colours and quantities)."""
    ids = [int(i) for i in (request.get_json(silent=True) or {}).get('ids', [])[:50] if str(i).isdigit()]
    if not ids:
        return jsonify({})
    rows = with_images(q(f'SELECT p.id, p.slug, p.name, p.price, p.stock FROM products p '
                         f'WHERE {ACTIVE} AND p.id IN ({",".join("?" * len(ids))})', *ids))
    return jsonify({str(r['id']): {'name': r['name'], 'price': r['price'], 'price_text': money(r['price']),
                                   'stock': r['stock'], 'url': url_for('product', slug=r['slug']),
                                   'image': img_url(r['images'][0]['file'], True) if r['images'] else None}
                    for r in rows})


def shipping_for(subtotal):
    s = settings()
    free_over = to_minor(s['free_shipping_over']) or 0
    if free_over and subtotal >= free_over:
        return 0
    return to_minor(s['shipping_fee']) or 0


@app.route('/checkout', methods=['GET', 'POST'])
def checkout():
    if request.method == 'GET':
        return render_template('checkout.html')
    f = request.form
    try:
        cart = json.loads(f.get('cart') or '[]')
        assert isinstance(cart, list)
    except (ValueError, AssertionError):
        cart = []
    errors, items = [], []
    for line in cart[:50]:
        try:
            pid, qty = int(line.get('id')), int(line.get('qty'))
        except (TypeError, ValueError, AttributeError):
            continue
        p = q(f'SELECT * FROM products p WHERE p.id = ? AND {ACTIVE}', pid, one=True)
        if not p or not 1 <= qty <= 50:
            continue
        color = str(line.get('color') or '')[:40]
        if color_list(p['colors']) and color not in color_list(p['colors']):
            color = color_list(p['colors'])[0]
        if p['stock'] is not None and qty > p['stock']:
            errors.append(f"Only {p['stock']} left of {p['name']}." if p['stock'] else f"{p['name']} is sold out.")
            continue
        items.append({'id': p['id'], 'name': p['name'], 'slug': p['slug'], 'price': p['price'], 'qty': qty,
                      'color': color, 'line': p['price'] * qty})
    name, email, phone, address = (f.get(k, '').strip()[:300] for k in ('name', 'email', 'phone', 'address'))
    if not items and not errors:
        errors.append('Your cart is empty.')
    if not name or not phone or not address:
        errors.append('Please fill in your name, phone and delivery address.')
    if not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', email):
        errors.append('Please enter a valid email address.')
    if errors:
        return render_template('checkout.html', errors=errors, form=f), 400

    subtotal = sum(i['line'] for i in items)
    shipping = shipping_for(subtotal)
    ref = 'MM-' + ''.join(secrets.choice(string.ascii_uppercase.replace('O', '').replace('I', '') + '23456789')
                          for _ in range(6))
    with closing(sqlite3.connect(DB)) as c, c:   # one transaction: order + stock
        for i in items:
            cur = c.execute('UPDATE products SET stock = stock - ? WHERE id = ? AND stock IS NOT NULL AND stock >= ?',
                            (i['qty'], i['id'], i['qty']))
            stocked = c.execute('SELECT stock FROM products WHERE id = ?', (i['id'],)).fetchone()
            if stocked and stocked[0] is not None and cur.rowcount == 0:
                c.rollback()
                return render_template('checkout.html', errors=[f"{i['name']} just sold out."], form=f), 409
        c.execute('INSERT INTO orders (ref, name, email, phone, address, note, items, subtotal, shipping, total, '
                  'currency, ip) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                  (ref, name, email, phone, address, f.get('note', '').strip()[:1000], json.dumps(items), subtotal,
                   shipping, subtotal + shipping, settings()['currency'], request.remote_addr))
    session['last_order'] = ref
    return redirect(url_for('order_done', ref=ref))


@app.get('/order/<ref>')
def order_done(ref):
    if session.get('last_order') != ref:   # only the buyer's own browser sees the receipt
        abort(404)
    o = q('SELECT * FROM orders WHERE ref = ?', ref, one=True) or abort(404)
    o['items'] = json.loads(o['items'])
    wa = wa_number(settings()['whatsapp'])
    return render_template('order_done.html', o=o, whatsapp=wa,
                           wa_url=f'https://wa.me/{wa}?text={quote(order_whatsapp_text(o))}' if wa else '')


@app.route('/custom', methods=['GET', 'POST'])
def custom():
    if request.method == 'POST':
        f = request.form
        name, email, idea = f.get('name', '').strip()[:200], f.get('email', '').strip()[:200], f.get('idea', '').strip()[:3000]
        if not name or not idea or not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', email):
            return render_template('custom.html', error='Please add your name, a valid email and describe your idea.',
                                   form=f), 400
        q('INSERT INTO requests (name, email, phone, idea, size, budget, link, ip) VALUES (?,?,?,?,?,?,?,?)',
          name, email, f.get('phone', '').strip()[:50], idea, f.get('size', '').strip()[:200],
          f.get('budget', '').strip()[:100], f.get('link', '').strip()[:500], request.remote_addr)
        return render_template('custom.html', sent=True)
    return render_template('custom.html')


@app.get('/media/<path:filename>')
def media(filename):
    return send_from_directory(UPLOADS, filename, max_age=31536000)   # names are random and never reused


@app.errorhandler(404)
def not_found(e):
    return render_template('404.html'), 404


# ---------------------------------------------------------------- admin: auth

@app.route('/admin/login', methods=['GET', 'POST'])
def admin_login():
    if g.admin:
        return redirect(url_for('admin_dashboard'))
    error = None
    if request.method == 'POST':
        ip = request.remote_addr
        if too_many_attempts(ip):
            error = 'Too many attempts. Try again in 15 minutes.'
        else:
            u = q('SELECT * FROM admin_users WHERE username = ?', request.form.get('username', '').strip(), one=True)
            if u and check_password_hash(u['password_hash'], request.form.get('password', '')):
                session.clear()
                session['admin_id'] = u['id']
                session.permanent = True
                nxt = request.form.get('next', '')
                return redirect(nxt if nxt.startswith('/admin') else url_for('admin_dashboard'))
            q('INSERT INTO login_attempts (ip, ts) VALUES (?, ?)', ip, time.time())
            error = 'Wrong username or password.'
    return render_template('admin/login.html', error=error, next=request.values.get('next', ''))


@app.post('/admin/logout')
def admin_logout():
    session.pop('admin_id', None)
    return redirect(url_for('admin_login'))


@app.route('/admin/password', methods=['GET', 'POST'])
@admin_required
def admin_password():
    if request.method == 'POST':
        u = q('SELECT * FROM admin_users WHERE id = ?', g.admin['id'], one=True)
        new = request.form.get('new', '')
        if not check_password_hash(u['password_hash'], request.form.get('current', '')):
            flash('Current password is wrong.', 'error')
        elif len(new) < 10 or new != request.form.get('confirm'):
            flash('New password must be at least 10 characters and match the confirmation.', 'error')
        else:
            q('UPDATE admin_users SET password_hash = ? WHERE id = ?', generate_password_hash(new), u['id'])
            flash('Password changed.', 'ok')
            return redirect(url_for('admin_dashboard'))
    return render_template('admin/password.html')


@app.cli.command('create-admin')
@click.argument('username')
@click.option('--password', default=None, help='Omit to be prompted')
def create_admin(username, password):
    """Create or reset an admin: flask --app app create-admin <username>"""
    pw = password or click.prompt('Password', hide_input=True, confirmation_prompt=True)
    if len(pw) < 10:
        raise click.ClickException('Password must be at least 10 characters.')
    h = generate_password_hash(pw)
    if q('SELECT 1 FROM admin_users WHERE username = ?', username):
        q('UPDATE admin_users SET password_hash = ? WHERE username = ?', h, username)
        click.echo(f'Password for {username} reset.')
    else:
        q('INSERT INTO admin_users (username, password_hash) VALUES (?, ?)', username, h)
        click.echo(f'Admin {username} created. Log in at /admin/login')


# ---------------------------------------------------------------- admin: dashboard

@app.get('/admin')
@admin_required
def admin_dashboard():
    one = lambda sql: q(sql, one=True)['n']
    stats = {
        'products': one('SELECT COUNT(*) AS n FROM products WHERE active = 1'),
        'new_orders': one("SELECT COUNT(*) AS n FROM orders WHERE status = 'new'"),
        'new_requests': one("SELECT COUNT(*) AS n FROM requests WHERE status = 'new'"),
        'revenue_30d': one("SELECT COALESCE(SUM(total), 0) AS n FROM orders WHERE status NOT IN ('cancelled') "
                           "AND created_at >= datetime('now', '-30 days')"),
        'orders_30d': one("SELECT COUNT(*) AS n FROM orders WHERE created_at >= datetime('now', '-30 days')"),
        'low_stock': q('SELECT id, name, stock FROM products WHERE active = 1 AND stock IS NOT NULL AND stock <= 2 '
                       'ORDER BY stock'),
    }
    orders = q('SELECT * FROM orders ORDER BY id DESC LIMIT 8')
    requests_ = q('SELECT * FROM requests ORDER BY id DESC LIMIT 5')
    return render_template('admin/dashboard.html', stats=stats, orders=orders, reqs=requests_)


# ---------------------------------------------------------------- admin: products

@app.get('/admin/products')
@admin_required
def admin_products():
    show = request.args.get('show', '')
    where = {'live': 'WHERE p.active = 1', 'hidden': 'WHERE p.active = 0'}.get(show, '')
    rows = with_images(q(f'SELECT {PRODUCT_COLS} FROM {PRODUCT_FROM} {where} ORDER BY p.active DESC, p.updated_at DESC'))
    counts = q('SELECT COUNT(*) AS all_, COALESCE(SUM(active = 1), 0) AS live, COALESCE(SUM(active = 0), 0) AS hidden FROM products', one=True)
    return render_template('admin/products.html', products=rows, show=show if where else '', counts=counts)


@app.post('/admin/products/<int:pid>/active')
@admin_required
def admin_product_active(pid):
    """Show/hide a product in the shop (the list's switch). Hidden products keep their data and photos."""
    p = q('SELECT id, name FROM products WHERE id = ?', pid, one=True) or abort(404)
    active = 1 if request.form.get('active') == '1' else 0
    q('UPDATE products SET active = ? WHERE id = ?', active, pid)   # updated_at untouched: keeps the list/home order
    if request.headers.get('X-CSRF-Token'):                         # fetch() from the list page
        return jsonify(ok=True, active=active)
    flash(f'"{p["name"]}" is now {"live in the shop" if active else "hidden from the shop"}.', 'ok')
    return redirect(request.referrer if (request.referrer or '').startswith(request.host_url) else url_for('admin_products'))


def product_form_values(f):
    errors = []
    name = f.get('name', '').strip()[:120]
    if not name:
        errors.append('Name is required.')
    price = compare = None
    try:
        price = to_minor(f.get('price'))
        if price is None:
            errors.append('Price is required.')
    except ValueError:
        errors.append('Price must be a number like 49 or 49.50.')
    try:
        compare = to_minor(f.get('compare_price'))
    except ValueError:
        errors.append('"Was" price must be a number.')
    if compare is not None and price is not None and compare <= price:
        compare = None   # only meaningful when higher than the price
    stock = f.get('stock', '').strip()
    if stock and not stock.isdigit():
        errors.append('Stock must be a whole number (leave empty for made-to-order).')
    cat = f.get('category_id') or None
    return errors, {
        'name': name, 'price': price, 'compare_price': compare,
        'short_desc': f.get('short_desc', '').strip()[:200], 'description': f.get('description', '').strip()[:8000],
        'category_id': int(cat) if cat and cat.isdigit() and q('SELECT 1 FROM categories WHERE id = ?', int(cat)) else None,
        'material': f.get('material', '').strip()[:80], 'dimensions': f.get('dimensions', '').strip()[:80],
        'print_time': f.get('print_time', '').strip()[:80],
        'colors': ', '.join(color_list(f.get('colors', '')))[:300],
        'stock': int(stock) if stock.isdigit() else None,
        'featured': 1 if f.get('featured') else 0, 'active': 1 if f.get('active') else 0,
    }


def save_uploads(pid):
    files = [f for f in request.files.getlist('images') if f and f.filename]
    have = len(product_images(pid))
    start = (q('SELECT MAX(position) AS m FROM product_images WHERE product_id = ?', pid, one=True)['m'] or 0) + 1
    saved, rejected = 0, 0
    for f in files:
        if have + saved >= MAX_IMAGES_PER_PRODUCT:
            rejected += 1
            continue
        name = save_image(f)
        if not name:
            rejected += 1
            continue
        q('INSERT INTO product_images (product_id, file, position) VALUES (?, ?, ?)', pid, name, start + saved)
        saved += 1
    if rejected:
        flash(f'{rejected} file(s) skipped (not an image, or over {MAX_IMAGES_PER_PRODUCT} photos).', 'error')


@app.route('/admin/products/new', methods=['GET', 'POST'])
@admin_required
def admin_product_new():
    p = {'active': 1, 'featured': 0, 'images': []}
    if request.method == 'POST':
        errors, v = product_form_values(request.form)
        if not errors:
            v['slug'] = unique_slug('products', slugify(v['name']))
            pid = q(f'INSERT INTO products ({", ".join(v)}) VALUES ({", ".join("?" * len(v))}) RETURNING id',
                    *v.values(), one=True)['id']
            save_uploads(pid)
            flash(f'"{v["name"]}" added.', 'ok')
            return redirect(url_for('admin_product_edit', pid=pid))
        for e in errors:
            flash(e, 'error')
        p.update(request.form.to_dict())
    return render_template('admin/product_form.html', p=p, categories=q('SELECT * FROM categories ORDER BY position, name'))


@app.route('/admin/products/<int:pid>', methods=['GET', 'POST'])
@admin_required
def admin_product_edit(pid):
    p = q('SELECT * FROM products WHERE id = ?', pid, one=True) or abort(404)
    if request.method == 'POST':
        errors, v = product_form_values(request.form)
        if not errors:
            v['slug'] = unique_slug('products', slugify(v['name']), exclude_id=pid) if v['name'] != p['name'] else p['slug']
            q(f'UPDATE products SET {", ".join(k + " = ?" for k in v)}, updated_at = CURRENT_TIMESTAMP WHERE id = ?',
              *v.values(), pid)
            # photo order from the drag-and-drop grid
            order = [int(x) for x in request.form.get('image_order', '').split(',') if x.isdigit()]
            for pos, iid in enumerate(order):
                q('UPDATE product_images SET position = ? WHERE id = ? AND product_id = ?', pos, iid, pid)
            save_uploads(pid)
            flash('Saved.', 'ok')
            return redirect(url_for('admin_product_edit', pid=pid))
        for e in errors:
            flash(e, 'error')
        p.update(request.form.to_dict())
    p['images'] = product_images(pid)
    return render_template('admin/product_form.html', p=p, categories=q('SELECT * FROM categories ORDER BY position, name'))


@app.post('/admin/products/<int:pid>/images/<int:iid>/delete')
@admin_required
def admin_image_delete(pid, iid):
    img = q('SELECT * FROM product_images WHERE id = ? AND product_id = ?', iid, pid, one=True) or abort(404)
    q('DELETE FROM product_images WHERE id = ?', iid)
    delete_image_files(img['file'])
    return jsonify(ok=True) if request.headers.get('X-CSRF-Token') else redirect(url_for('admin_product_edit', pid=pid))


@app.post('/admin/products/<int:pid>/delete')
@admin_required
def admin_product_delete(pid):
    p = q('SELECT * FROM products WHERE id = ?', pid, one=True) or abort(404)
    for img in product_images(pid):
        delete_image_files(img['file'])
    q('DELETE FROM products WHERE id = ?', pid)   # images rows cascade; orders keep their own snapshot
    flash(f'"{p["name"]}" deleted.', 'ok')
    return redirect(url_for('admin_products'))


# ---------------------------------------------------------------- admin: categories

@app.route('/admin/categories', methods=['GET', 'POST'])
@admin_required
def admin_categories():
    if request.method == 'POST':
        name = request.form.get('name', '').strip()[:60]
        cid = request.form.get('id', '')
        if not name:
            flash('Category name is required.', 'error')
        elif cid.isdigit():
            q('UPDATE categories SET name = ?, slug = ? WHERE id = ?', name,
              unique_slug('categories', slugify(name), exclude_id=int(cid)), int(cid))
            flash('Category renamed.', 'ok')
        else:
            pos = (q('SELECT MAX(position) AS m FROM categories', one=True)['m'] or 0) + 1
            q('INSERT INTO categories (name, slug, position) VALUES (?, ?, ?)', name, unique_slug('categories', slugify(name)), pos)
            flash(f'Category "{name}" added.', 'ok')
        return redirect(url_for('admin_categories', sort=request.args.get('sort')))
    # ?sort=name / -name / count / -count (leading '-' = descending); anything else keeps the default order
    sort = request.args.get('sort', '')
    order = {'name': 'c.name COLLATE NOCASE', '-name': 'c.name COLLATE NOCASE DESC',
             'count': 'n, c.name COLLATE NOCASE', '-count': 'n DESC, c.name COLLATE NOCASE'}.get(sort, 'c.pinned DESC, c.position, c.name')
    cats = q('SELECT c.*, COUNT(p.id) AS n FROM categories c LEFT JOIN products p ON p.category_id = c.id '
             f'GROUP BY c.id ORDER BY {order}')
    return render_template('admin/categories.html', cats=cats, sort=sort)


@app.post('/admin/categories/<int:cid>/pin')
@admin_required
def admin_category_pin(cid):
    q('UPDATE categories SET pinned = 1 - pinned WHERE id = ?', cid)
    return redirect(url_for('admin_categories', sort=request.args.get('sort')))


@app.post('/admin/categories/<int:cid>/delete')
@admin_required
def admin_category_delete(cid):
    q('DELETE FROM categories WHERE id = ?', cid)   # products in it become uncategorised
    flash('Category deleted. Its products are now uncategorised.', 'ok')
    return redirect(url_for('admin_categories'))


# ---------------------------------------------------------------- admin: orders + requests

@app.get('/admin/orders')
@admin_required
def admin_orders():
    status = request.args.get('status', '')
    rows = q("SELECT * FROM orders WHERE ? = '' OR status = ? ORDER BY id DESC LIMIT 500", status, status)
    counts = {r['status']: r['n'] for r in q('SELECT status, COUNT(*) AS n FROM orders GROUP BY status')}
    return render_template('admin/orders.html', orders=rows, status=status, counts=counts, statuses=ORDER_STATUSES)


@app.route('/admin/orders/<int:oid>', methods=['GET', 'POST'])
@admin_required
def admin_order(oid):
    o = q('SELECT * FROM orders WHERE id = ?', oid, one=True) or abort(404)
    if request.method == 'POST':
        status = request.form.get('status')
        if status in ORDER_STATUSES:
            if status == 'cancelled' and o['status'] != 'cancelled':   # put stock back
                for i in json.loads(o['items']):
                    q('UPDATE products SET stock = stock + ? WHERE id = ? AND stock IS NOT NULL', i['qty'], i['id'])
            q('UPDATE orders SET status = ?, admin_note = ? WHERE id = ?', status,
              request.form.get('admin_note', '').strip()[:2000], oid)
            flash('Order updated.', 'ok')
        return redirect(url_for('admin_order', oid=oid))
    o['items'] = json.loads(o['items'])
    for i in o['items']:   # link each line to the product as it is now (slug may have changed since the order)
        p = q('SELECT slug, active FROM products WHERE id = ?', i['id'], one=True)
        i['url'] = (url_for('product', slug=p['slug']) if p['active'] else url_for('admin_product_edit', pid=i['id'])) if p else None
        i['hidden'] = bool(p and not p['active'])
    return render_template('admin/order.html', o=o, statuses=ORDER_STATUSES,
                           whatsapp=wa_number(o['phone']))


@app.route('/admin/requests', methods=['GET', 'POST'])
@admin_required
def admin_requests():
    if request.method == 'POST':
        rid = request.form.get('id', '')
        if rid.isdigit() and request.form.get('status') in REQUEST_STATUSES:
            q('UPDATE requests SET status = ?, admin_note = ? WHERE id = ?', request.form['status'],
              request.form.get('admin_note', '').strip()[:2000], int(rid))
            flash('Request updated.', 'ok')
        return redirect(url_for('admin_requests'))
    return render_template('admin/requests.html', reqs=q('SELECT * FROM requests ORDER BY id DESC LIMIT 500'),
                           statuses=REQUEST_STATUSES)


# ---------------------------------------------------------------- admin: reviews

REVIEW_STATUSES = ['pending', 'approved', 'rejected']


@app.get('/admin/reviews')
@admin_required
def admin_reviews():
    status = request.args.get('status', 'pending')
    if status not in REVIEW_STATUSES + ['all']:
        status = 'pending'
    where = '' if status == 'all' else 'WHERE r.status = ?'
    reviews = q('SELECT r.*, p.name AS product_name, p.slug AS product_slug FROM reviews r '
                f'JOIN products p ON p.id = r.product_id {where} ORDER BY r.id DESC LIMIT 500',
                *([] if status == 'all' else [status]))
    counts = {r['status']: r['n'] for r in q('SELECT status, COUNT(*) AS n FROM reviews GROUP BY status')}
    return render_template('admin/reviews.html', reviews=reviews, status=status, counts=counts,
                           statuses=REVIEW_STATUSES)


@app.post('/admin/reviews/<int:rid>')
@admin_required
def admin_review_update(rid):
    action = request.form.get('action')
    if action == 'delete':
        q('DELETE FROM reviews WHERE id = ?', rid)
        flash('Review deleted. That device can review the product again.', 'ok')
    elif action in ('approved', 'rejected', 'pending'):
        q("UPDATE reviews SET status = ?, reviewed_at = CURRENT_TIMESTAMP WHERE id = ?", action, rid)
        flash({'approved': 'Review approved. It now shows on the product page.',
               'rejected': 'Review rejected. It stays hidden.', 'pending': 'Review moved back to pending.'}[action], 'ok')
    return redirect(url_for('admin_reviews', status=request.args.get('status', 'pending')))


# ---------------------------------------------------------------- admin: seasonal themes

MAX_THEME_IMAGES = 12


def theme_status(t, current_id, today):
    if t['id'] == current_id:
        return 'live', 'Showing now'
    if not t['n_images']:
        return 'off', 'No images yet'
    if not t['enabled']:
        return 'off', 'Off'
    if t['end_date'] and t['end_date'] < today:
        return 'off', f"Ended {t['end_date']}"
    if t['start_date'] and t['start_date'] > today:
        return 'scheduled', f"Starts {t['start_date']}"
    return 'waiting', 'On, but a newer theme is showing'


@app.route('/admin/themes', methods=['GET', 'POST'])
@admin_required
def admin_themes():
    if request.method == 'POST':
        name = request.form.get('name', '').strip()[:60]
        if not name:
            flash('Give the theme a name, e.g. Christmas.', 'error')
            return redirect(url_for('admin_themes'))
        tid = q('INSERT INTO themes (name) VALUES (?) RETURNING id', name, one=True)['id']
        flash(f'Theme "{name}" created. Add some images, then switch it on.', 'ok')
        return redirect(url_for('admin_theme_edit', tid=tid))
    today = time.strftime('%Y-%m-%d', time.gmtime())
    current = current_theme_id()
    themes = q('SELECT t.*, (SELECT COUNT(*) FROM theme_images i WHERE i.theme_id = t.id) AS n_images, '
               '(SELECT file FROM theme_images i WHERE i.theme_id = t.id ORDER BY position, id LIMIT 1) AS cover '
               'FROM themes t ORDER BY t.id DESC')
    for t in themes:
        t['state'], t['status'] = theme_status(t, current, today)
    return render_template('admin/themes.html', themes=themes)


def theme_form_values(f):
    errors = []
    name = f.get('name', '').strip()[:60]
    if not name:
        errors.append('Name is required.')
    dates = {}
    for key in ('start_date', 'end_date'):
        v = f.get(key, '').strip()
        if v and not re.fullmatch(r'\d{4}-\d{2}-\d{2}', v):
            errors.append('Dates must look like 2026-12-20.')
            v = ''
        dates[key] = v or None
    if dates['start_date'] and dates['end_date'] and dates['end_date'] < dates['start_date']:
        errors.append('The end date is before the start date.')
    clamp = lambda key, lo, hi, default: max(lo, min(hi, int(f.get(key)) if str(f.get(key, '')).lstrip('-').isdigit() else default))
    return errors, {'name': name, 'enabled': 1 if f.get('enabled') else 0, **dates,
                    'blur': clamp('blur', 0, 30, 8), 'dim': clamp('dim', 0, 90, 60), 'interval': clamp('interval', 3, 60, 8)}


@app.route('/admin/themes/<int:tid>', methods=['GET', 'POST'])
@admin_required
def admin_theme_edit(tid):
    t = q('SELECT * FROM themes WHERE id = ?', tid, one=True) or abort(404)
    if request.method == 'POST':
        errors, v = theme_form_values(request.form)
        if not errors:
            q(f'UPDATE themes SET {", ".join(k + " = ?" for k in v)} WHERE id = ?', *v.values(), tid)
            order = [int(x) for x in request.form.get('image_order', '').split(',') if x.isdigit()]
            for pos, iid in enumerate(order):
                q('UPDATE theme_images SET position = ? WHERE id = ? AND theme_id = ?', pos, iid, tid)
            files = [f for f in request.files.getlist('images') if f and f.filename]
            have = len(theme_images(tid))
            start = (q('SELECT MAX(position) AS m FROM theme_images WHERE theme_id = ?', tid, one=True)['m'] or 0) + 1
            saved = rejected = 0
            for f in files:
                name = save_image(f) if have + saved < MAX_THEME_IMAGES else None
                if not name:
                    rejected += 1
                    continue
                q('INSERT INTO theme_images (theme_id, file, position) VALUES (?, ?, ?)', tid, name, start + saved)
                saved += 1
            if rejected:
                flash(f'{rejected} file(s) skipped (not an image, or over {MAX_THEME_IMAGES} images).', 'error')
            if v['enabled'] and not theme_images(tid):
                flash('Saved, but the theme has no images yet, so nothing shows on the site.', 'error')
            else:
                flash('Theme saved.', 'ok')
            return redirect(url_for('admin_theme_edit', tid=tid))
        for e in errors:
            flash(e, 'error')
        t.update(request.form.to_dict())
        t['enabled'] = 1 if request.form.get('enabled') else 0
    t['images'] = theme_images(tid)
    today = time.strftime('%Y-%m-%d', time.gmtime())
    t['n_images'] = len(t['images'])
    t['state'], t['status'] = theme_status({**t, 'enabled': int(t['enabled'] or 0)}, current_theme_id(), today)
    return render_template('admin/theme_form.html', t=t, max_images=MAX_THEME_IMAGES)


@app.post('/admin/themes/<int:tid>/enabled')
@admin_required
def admin_theme_enabled(tid):
    t = q('SELECT id, name FROM themes WHERE id = ?', tid, one=True) or abort(404)
    on = 1 if request.form.get('enabled') == '1' else 0
    q('UPDATE themes SET enabled = ? WHERE id = ?', on, tid)
    flash(f'"{t["name"]}" switched {"on" if on else "off"}.', 'ok')
    return redirect(url_for('admin_themes'))


@app.post('/admin/themes/<int:tid>/images/<int:iid>/delete')
@admin_required
def admin_theme_image_delete(tid, iid):
    img = q('SELECT * FROM theme_images WHERE id = ? AND theme_id = ?', iid, tid, one=True) or abort(404)
    q('DELETE FROM theme_images WHERE id = ?', iid)
    delete_image_files(img['file'])
    return jsonify(ok=True) if request.headers.get('X-CSRF-Token') else redirect(url_for('admin_theme_edit', tid=tid))


@app.post('/admin/themes/<int:tid>/delete')
@admin_required
def admin_theme_delete(tid):
    t = q('SELECT * FROM themes WHERE id = ?', tid, one=True) or abort(404)
    for img in theme_images(tid):
        delete_image_files(img['file'])
    q('DELETE FROM themes WHERE id = ?', tid)
    flash(f'Theme "{t["name"]}" deleted.', 'ok')
    return redirect(url_for('admin_themes'))


@app.route('/admin/settings', methods=['GET', 'POST'])
@admin_required
def admin_settings():
    if request.method == 'POST':
        errors = []
        for key in ('shipping_fee', 'free_shipping_over'):
            try:
                to_minor(request.form.get(key) or '0')
            except ValueError:
                errors.append(f'{key.replace("_", " ").capitalize()} must be a number.')
        if errors:
            for e in errors:
                flash(e, 'error')
        else:
            for key in DEFAULT_SETTINGS:
                value = request.form.get(key, '').strip()[:200]
                if key == 'currency':
                    value = value.upper()[:5] or 'AED'
                q('INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value',
                  key, value)
            flash('Settings saved.', 'ok')
        return redirect(url_for('admin_settings'))
    return render_template('admin/settings.html')


if __name__ == '__main__':
    app.run(debug=True)

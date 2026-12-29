# python test_app.py — end-to-end checks against a throwaway data folder
import io
import json
import os
import re
import tempfile

os.environ['PRINTNEST_DATA'] = tempfile.mkdtemp()
import app as shop  # noqa: E402
from PIL import Image  # noqa: E402

c = shop.app.test_client()
cli = shop.app.test_cli_runner()


def token(client, url='/admin/login'):
    return re.search(r'name="csrf" value="([^"]+)"', client.get(url).get_data(as_text=True)).group(1)


def png(color=(255, 90, 31), size=(900, 700)):
    buf = io.BytesIO()
    Image.new('RGB', size, color).save(buf, 'PNG')
    buf.seek(0)
    return buf


# --- public pages work on an empty store
for url in ['/', '/shop', '/custom', '/checkout']:
    assert c.get(url).status_code == 200, url
assert c.get('/product/nope').status_code == 404 and c.get('/shop/nope').status_code == 404

# --- admin: created from the CLI; pages need login; CSRF is enforced
assert cli.invoke(args=['create-admin', 'owner', '--password', 'short']).exit_code != 0
assert cli.invoke(args=['create-admin', 'owner', '--password', 'correct-horse-1']).exit_code == 0
assert c.get('/admin').headers['Location'].startswith('/admin/login')
assert c.post('/admin/login', data={'username': 'owner', 'password': 'correct-horse-1'}).status_code == 400  # no csrf
t = token(c)
assert b'Wrong username' in c.post('/admin/login', data={'csrf': t, 'username': 'owner', 'password': 'nope'}).data
assert c.post('/admin/login', data={'csrf': t, 'username': 'owner', 'password': 'correct-horse-1'}).headers['Location'] == '/admin'
for url in ['/admin', '/admin/products', '/admin/products/new', '/admin/orders', '/admin/requests', '/admin/categories', '/admin/settings', '/admin/password']:
    assert c.get(url).status_code == 200, url
t = token(c, '/admin/categories')

# --- categories
c.post('/admin/categories', data={'csrf': t, 'name': 'Home Décor'})
cat = shop.q('SELECT * FROM categories', one=True)
assert cat['slug'] == 'home-d-cor' or cat['slug'].startswith('home')

# --- products: validation, create with photos (one fake photo rejected), edit, reorder, delete photo
r = c.post('/admin/products/new', data={'csrf': t, 'name': '', 'price': 'abc'})
assert b'Name is required' in r.data and b'Price must be a number' in r.data
r = c.post('/admin/products/new', content_type='multipart/form-data', data={
    'csrf': t, 'name': 'Twist Vase', 'price': '49.50', 'compare_price': '69', 'category_id': str(cat['id']),
    'colors': 'Matte Black, Silk Gold,, ', 'stock': '3', 'active': '1', 'featured': '1', 'material': 'PLA',
    'images': [(png(), 'a.png'), (png((10, 10, 10), (3000, 2000)), 'b.png'), (io.BytesIO(b'not an image'), 'evil.png')]})
pid = int(r.headers['Location'].rsplit('/', 1)[1])
p = shop.q('SELECT * FROM products WHERE id = ?', pid, one=True)
assert (p['price'], p['compare_price'], p['stock'], p['colors'], p['slug']) == (4950, 6900, 3, 'Matte Black, Silk Gold', 'twist-vase')
imgs = shop.product_images(pid)
assert len(imgs) == 2                                                        # fake image skipped
big = Image.open(os.path.join(shop.UPLOADS, imgs[1]['file'] + '.webp'))
assert max(big.size) == shop.IMAGE_MAX and big.format == 'WEBP'              # resized + converted
assert os.path.exists(os.path.join(shop.UPLOADS, imgs[0]['file'] + '_t.webp'))
c.post(f'/admin/products/{pid}', data={'csrf': t, 'name': 'Twist Vase', 'price': '49.50', 'compare_price': '69',
       'category_id': str(cat['id']), 'colors': 'Matte Black, Silk Gold', 'stock': '3', 'active': '1', 'featured': '1',
       'image_order': f"{imgs[1]['id']},{imgs[0]['id']}"})
assert [i['id'] for i in shop.product_images(pid)] == [imgs[1]['id'], imgs[0]['id']]
assert c.post(f"/admin/products/{pid}/images/{imgs[0]['id']}/delete", headers={'X-CSRF-Token': t}).json == {'ok': True}
assert len(shop.product_images(pid)) == 1 and not os.path.exists(os.path.join(shop.UPLOADS, imgs[0]['file'] + '.webp'))

# --- storefront shows it
home = c.get('/').get_data(as_text=True)
assert 'Twist Vase' in home and 'AED 49.50' in home and '-28%' in home
assert 'Twist Vase' in c.get('/shop?q=twist').get_data(as_text=True)
assert 'Twist Vase' not in c.get('/shop?q=zzz').get_data(as_text=True)
assert c.get('/product/twist-vase').status_code == 200 and c.get('/shop/' + cat['slug']).status_code == 200
assert c.post('/api/cart', json={'ids': [pid]}, headers={'X-CSRF-Token': t}).json[str(pid)]['price'] == 4950

# --- settings: shipping fee
c.post('/admin/settings', data={'csrf': t, 'currency': 'aed', 'shipping_fee': '15', 'free_shipping_over': '200',
       'whatsapp': '+971 50 123 4567', 'email': 'hi@example.com', 'tagline': 'x'})
assert shop.q("SELECT value FROM settings WHERE key = 'currency'", one=True)['value'] == 'AED'

# --- checkout: server prices (a tampered client price is ignored), stock goes down, colour validated
buyer = shop.app.test_client()
bt = token(buyer, '/checkout')
form = {'csrf': bt, 'name': 'Sam Buyer', 'email': 'sam@example.com', 'phone': '0501234567', 'address': 'Dubai Marina'}
r = buyer.post('/checkout', data={**form, 'cart': json.dumps([{'id': pid, 'qty': 2, 'color': 'Hacker Pink', 'price': 1}])})
ref = r.headers['Location'].rsplit('/', 1)[1]
o = shop.q('SELECT * FROM orders WHERE ref = ?', ref, one=True)
assert (o['subtotal'], o['shipping'], o['total']) == (9900, 1500, 11400)
assert json.loads(o['items'])[0]['color'] == 'Matte Black'                     # unknown colour -> first option
assert shop.q('SELECT stock FROM products WHERE id = ?', pid, one=True)['stock'] == 1
assert ref.encode() in buyer.get(f'/order/{ref}').data and c.get(f'/order/{ref}').status_code == 404  # receipt: buyer only
# admin order page: product names link to the live product page
oid = shop.q('SELECT id FROM orders WHERE ref = ?', ref, one=True)['id']
assert 'href="/product/twist-vase"' in c.get(f'/admin/orders/{oid}').get_data(as_text=True)
# after ordering, the page hands over to WhatsApp with the order number, product name + id and total
from urllib.parse import unquote  # noqa: E402
page = buyer.get(f'/order/{ref}').get_data(as_text=True)
wa = re.search(r'href="(https://wa\.me/[^"]+)"', page).group(1)
assert wa.startswith('https://wa.me/971501234567?text=')        # already international: unchanged
msg = unquote(wa.split('text=', 1)[1].replace('&amp;', '&'))
assert ref in msg and 'Twist Vase' in msg and f'(ID {pid})' in msg and 'Total:' in msg and 'payment' in msg
assert 'location.href' in page and 'wa-opened-' in page           # opens automatically, once per order
assert [shop.wa_number(x) for x in ('98765 43210', '098765-43210', '+91 98765 43210', '+971 50 123 4567', '')] == \
    ['919876543210', '919876543210', '919876543210', '971501234567', '']
assert b'Only 1 left' in buyer.post('/checkout', data={**form, 'cart': json.dumps([{'id': pid, 'qty': 2}])}).data
assert b'valid email' in buyer.post('/checkout', data={**form, 'email': 'x', 'cart': json.dumps([{'id': pid, 'qty': 1}])}).data
assert b'cart is empty' in buyer.post('/checkout', data={**form, 'cart': 'garbage'}).data

# --- admin order: cancelling restores stock
oid = o['id']
assert c.get(f'/admin/orders/{oid}').status_code == 200
c.post(f'/admin/orders/{oid}', data={'csrf': t, 'status': 'cancelled', 'admin_note': 'test'})
assert shop.q('SELECT stock FROM products WHERE id = ?', pid, one=True)['stock'] == 3
c.post(f'/admin/orders/{oid}', data={'csrf': t, 'status': 'cancelled'})       # cancelling twice doesn't double-restore
assert shop.q('SELECT stock FROM products WHERE id = ?', pid, one=True)['stock'] == 3

# --- custom requests
rt = token(buyer, '/custom')
assert b'describe your idea' in buyer.post('/custom', data={'csrf': rt, 'name': 'A', 'email': 'bad', 'idea': ''}).data
assert b'Request received' in buyer.post('/custom', data={'csrf': rt, 'name': 'Ana', 'email': 'ana@example.com', 'idea': 'A name plate'}).data
assert b'A name plate' in c.get('/admin/requests').data

# --- show/hide switch on the product list
r = c.post(f'/admin/products/{pid}/active', data={'csrf': t, 'active': '0'}, headers={'Referer': 'http://localhost/admin/products'})
assert r.status_code == 302 and shop.q('SELECT active FROM products WHERE id = ?', pid, one=True)['active'] == 0
assert c.get('/product/twist-vase').status_code == 404 and 'Twist Vase' not in c.get('/shop').get_data(as_text=True)
assert 'Twist Vase' not in c.get('/shop?q=twist').get_data(as_text=True)
lst = c.get('/admin/products?show=hidden').get_data(as_text=True)
assert 'Twist Vase' in lst and 'Hidden <span id="count-hidden">1</span>' in lst
assert 'Twist Vase' not in c.get('/admin/products?show=live').get_data(as_text=True)
assert c.post(f'/admin/products/{pid}/active', data={'csrf': t, 'active': '1'}, headers={'X-CSRF-Token': t}).json == {'ok': True, 'active': 1}
assert c.get('/product/twist-vase').status_code == 200
assert c.post(f'/admin/products/{pid}/active', data={'active': '0'}).status_code == 400            # no CSRF token
assert shop.app.test_client().post(f'/admin/products/{pid}/active', data={'csrf': 'x', 'active': '0'}).status_code == 400
anon = shop.app.test_client(); at = token(anon, '/custom')
assert anon.post(f'/admin/products/{pid}/active', data={'csrf': at, 'active': '0'}).headers['Location'].startswith('/admin/login')
assert c.post('/admin/products/99999/active', data={'csrf': t, 'active': '0'}).status_code == 404
assert shop.q('SELECT active FROM products WHERE id = ?', pid, one=True)['active'] == 1

# --- hiding and deleting products
c.post(f'/admin/products/{pid}', data={'csrf': t, 'name': 'Twist Vase', 'price': '49.50', 'stock': '3'})  # unticked = hidden
assert c.get('/product/twist-vase').status_code == 404
c.post(f'/admin/products/{pid}/delete', data={'csrf': t})
assert not shop.q('SELECT 1 FROM products') and not shop.q('SELECT 1 FROM product_images')
assert shop.q('SELECT COUNT(*) AS n FROM orders', one=True)['n'] == 1                # order history survives

# --- seasonal themes: background images behind the shop
assert c.get('/admin/themes').status_code == 200
r = c.post('/admin/themes', data={'csrf': t, 'name': 'Christmas'})
tid = int(r.headers['Location'].rsplit('/', 1)[1])
assert 'seasonal-bg' not in c.get('/').get_data(as_text=True)                       # no images, off
form = {'csrf': t, 'name': 'Christmas', 'blur': '99', 'dim': '-5', 'interval': '1'}
c.post(f'/admin/themes/{tid}', content_type='multipart/form-data',
       data={**form, 'images': [(png((200, 30, 30), (1800, 900)), 'a.png'), (png((30, 120, 40)), 'b.png'), (io.BytesIO(b'nope'), 'x.png')]})
th = shop.q('SELECT * FROM themes WHERE id = ?', tid, one=True)
assert (th['blur'], th['dim'], th['interval'], th['enabled']) == (30, 0, 3, 0)          # clamped; still off
imgs = shop.theme_images(tid)
assert len(imgs) == 2
assert 'seasonal-bg' not in c.get('/').get_data(as_text=True)                       # has images but switched off
c.post(f'/admin/themes/{tid}', data={**form, 'blur': '8', 'dim': '60', 'interval': '8', 'enabled': '1'})
for url in ['/', '/shop', '/custom', '/checkout']:
    page = c.get(url).get_data(as_text=True)
    assert 'class="has-seasonal"' in page and 'seasonal-bg' in page and imgs[0]['file'] in page, url
assert 'data-bg="/media/' + imgs[1]['file'] in c.get('/').get_data(as_text=True)    # 2nd image loads lazily
assert 'seasonal-bg' not in c.get('/admin').get_data(as_text=True)                  # never behind the admin
assert 'Showing now' in c.get('/admin/themes').get_data(as_text=True)
# date window: future -> hidden, past -> hidden, end before start -> rejected
c.post(f'/admin/themes/{tid}', data={**form, 'enabled': '1', 'start_date': '2999-12-20', 'end_date': '2999-12-31'})
assert 'seasonal-bg' not in buyer.get('/').get_data(as_text=True) and 'Starts 2999-12-20' in c.get('/admin/themes').get_data(as_text=True)
c.post(f'/admin/themes/{tid}', data={**form, 'enabled': '1', 'start_date': '2000-01-01', 'end_date': '2000-01-02'})
assert 'seasonal-bg' not in buyer.get('/').get_data(as_text=True)
assert b'end date is before' in c.post(f'/admin/themes/{tid}', data={**form, 'start_date': '2026-12-31', 'end_date': '2026-12-01'}).data
# preview: admins only
assert 'Previewing' in c.get(f'/?preview_theme={tid}').get_data(as_text=True)
assert 'seasonal-bg' not in buyer.get(f'/?preview_theme={tid}').get_data(as_text=True)
# quick on/off, delete one image, delete the theme (files removed)
c.post(f'/admin/themes/{tid}', data={**form, 'enabled': '1'})
assert 'seasonal-bg' in buyer.get('/').get_data(as_text=True)
c.post(f'/admin/themes/{tid}/enabled', data={'csrf': t, 'enabled': '0'})
assert 'seasonal-bg' not in buyer.get('/').get_data(as_text=True)
assert c.post(f"/admin/themes/{tid}/images/{imgs[1]['id']}/delete", headers={'X-CSRF-Token': t}).json == {'ok': True}
assert len(shop.theme_images(tid)) == 1
assert buyer.post(f'/admin/themes/{tid}/delete', data={'csrf': token(buyer, '/custom')}).headers['Location'].startswith('/admin/login')
c.post(f'/admin/themes/{tid}/delete', data={'csrf': t})
assert not shop.q('SELECT 1 FROM themes') and not shop.q('SELECT 1 FROM theme_images')
assert not os.path.exists(os.path.join(shop.UPLOADS, imgs[0]['file'] + '.webp'))

# --- reviews: one per device, hidden until approved, "under review" shown to the writer
shop.q("INSERT INTO products (slug, name, price, active) VALUES ('review-me', 'Review Me', 1000, 1)")
rp = shop.q("SELECT id FROM products WHERE slug = 'review-me'", one=True)['id']
u1 = shop.app.test_client()
page = u1.get('/product/review-me').get_data(as_text=True)
assert 'Write a review' in page and 'No reviews yet' in page
dev1 = u1.get_cookie('mm_device').value
assert re.fullmatch(r'[0-9a-f]{32}', dev1)
ut = token(u1, '/product/review-me')
form = {'csrf': ut, 'name': '  Priya   S ', 'rating': '4', 'body': 'Lovely finish and sturdy.'}
assert u1.post('/product/review-me/review', data={**form, 'body': 'short'}, headers={'X-Requested-With': 'fetch'}).status_code == 400
assert u1.post('/product/review-me/review', data={**form, 'rating': '9'}, headers={'X-Requested-With': 'fetch'}).status_code == 400
r = u1.post('/product/review-me/review', data=form, headers={'X-Requested-With': 'fetch'})
assert r.status_code == 200 and r.json['mine']['status'] == 'pending' and r.json['mine']['name'] == 'Priya S'
page = u1.get('/product/review-me').get_data(as_text=True)
assert 'Under review' in page and 'Write a review' not in page and 'Lovely finish' in page  # writer sees their own
other = shop.app.test_client()
page = other.get('/product/review-me').get_data(as_text=True)
assert 'Lovely finish' not in page and 'Write a review' in page                            # nobody else does yet
# same device again (also without JS): refused
assert u1.post('/product/review-me/review', data=form, headers={'X-Requested-With': 'fetch'}).status_code == 409
assert u1.post('/product/review-me/review', data=form).headers['Location'].endswith('/product/review-me#reviews')
assert len(shop.q('SELECT 1 FROM reviews WHERE product_id = ?', rp)) == 1
# cookie cleared but localStorage still has the id (site.js sends it): still refused, and the cookie comes back
u1.delete_cookie('mm_device')
r = u1.post('/product/review-me/review', data={**form, 'device': dev1}, headers={'X-Requested-With': 'fetch'})
assert r.status_code == 409 and u1.get_cookie('mm_device').value == dev1
# a junk device value can't be used to pick someone else's format
u3 = shop.app.test_client(); u3t = token(u3, '/product/review-me')
assert u3.post('/product/review-me/review', data={**form, 'csrf': u3t, 'device': 'x' * 32, 'name': 'Sam'},
               headers={'X-Requested-With': 'fetch'}).status_code == 200
assert u3.get_cookie('mm_device').value != 'x' * 32
# admin: pending badge, approve -> public with average; reject -> hidden again; delete -> can review again
assert 'Reviews<span class="n">2</span>' in c.get('/admin/reviews').get_data(as_text=True)
assert buyer.get('/admin/reviews').headers['Location'].startswith('/admin/login')
rid = shop.q("SELECT id FROM reviews WHERE name = 'Priya S'", one=True)['id']
c.post(f'/admin/reviews/{rid}', data={'csrf': t, 'action': 'approved'})
page = other.get('/product/review-me').get_data(as_text=True)
assert 'Lovely finish' in page and '1 review' in page and '4.0' in page
assert 'Published' in u1.get('/product/review-me').get_data(as_text=True)
assert 'Lovely finish' in other.get('/').get_data(as_text=True)                          # homepage strip
c.post(f'/admin/reviews/{rid}', data={'csrf': t, 'action': 'rejected'})
assert 'Lovely finish' not in other.get('/product/review-me').get_data(as_text=True)
assert 'Customer reviews' not in other.get('/').get_data(as_text=True)                   # hidden when none approved
assert 'Not published' in u1.get('/product/review-me').get_data(as_text=True)
assert c.post(f'/admin/reviews/{rid}', data={'action': 'approved'}).status_code == 400   # CSRF enforced
c.post(f'/admin/reviews/{rid}', data={'csrf': t, 'action': 'delete'})
assert 'Write a review' in u1.get('/product/review-me').get_data(as_text=True)
# per-network limit
shop.q('DELETE FROM reviews')
for i in range(shop.REVIEWS_PER_IP_HOUR + 1):
    ui = shop.app.test_client(); uit = token(ui, '/product/review-me')
    code = ui.post('/product/review-me/review', data={**form, 'csrf': uit}, headers={'X-Requested-With': 'fetch'}).status_code
assert code == 429
# homepage: at most HOME_REVIEWS, best rated first, approved only
shop.q('DELETE FROM reviews')
for i in range(8):
    shop.q("INSERT INTO reviews (product_id, device_id, name, rating, body, status) VALUES (?, ?, ?, ?, ?, 'approved')",
           rp, f'{i:032x}', f'Rev{i}', 5 if i in (2, 6) else 3, f'Body number {i} here')
shop.q("INSERT INTO reviews (product_id, device_id, name, rating, body) VALUES (?, 'f' || hex(randomblob(15)), 'Pend', 5, 'Pending one!')", rp)
home = other.get('/').get_data(as_text=True)
shown = re.findall(r'Body number (\d) here', home)
assert len(shown) == shop.HOME_REVIEWS and shown[:2] == ['6', '2'] and 'Pending one' not in home
# deleting the product removes its reviews
shop.q('DELETE FROM products WHERE id = ?', rp)
assert not shop.q('SELECT 1 FROM reviews')

# --- login throttling
x = shop.app.test_client()
xt = token(x)
for _ in range(8):
    x.post('/admin/login', data={'csrf': xt, 'username': 'owner', 'password': 'bad'})
assert b'Too many attempts' in x.post('/admin/login', data={'csrf': xt, 'username': 'owner', 'password': 'correct-horse-1'}).data
print('ok')

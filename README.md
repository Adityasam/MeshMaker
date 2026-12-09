# MeshMaker

A small storefront for 3D-printed items, with an admin portal for managing products, orders and custom print requests.

Built with Flask and SQLite. It has no build step and needs no external database.

## Features

**Storefront**
- Home page, a shop grouped by category, and product pages with photo galleries, colour swatches and prices
- A cart kept in the browser, and a checkout that creates an **order request**. There are no online payments: the shop confirms each order with the customer, and a WhatsApp link can be shown after checkout.
- A custom-print request form for one-off jobs
- Optional seasonal backgrounds (for example Christmas), shown within a date window

**Admin portal** (`/admin`)
- A dashboard showing new orders and requests
- Products: create, edit, hide or show, delete, and upload up to 12 photos each (resized automatically, with thumbnails)
- Categories, with pinning to the navigation bar
- Orders: `new → confirmed → printing → shipped → completed / cancelled`
- Custom requests: `new → quoted → accepted → closed`
- Seasonal themes, with images, an on/off switch and an optional start and end date
- Store settings: currency, flat shipping fee, free-shipping threshold, WhatsApp number, email and tagline
- CSRF protection on all forms, a login limit of 8 failed attempts per IP per 15 minutes, and password change

## Quick start

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt

# create the first admin (password must be at least 10 characters)
flask --app app create-admin owner

# run the development server
flask --app app run --debug
```

Open http://127.0.0.1:5000 for the shop and http://127.0.0.1:5000/admin for the admin portal.

Running `create-admin` again with an existing username resets that admin's password.

## Data

Everything the app stores lives in `data/`, which is excluded from git:

| Path | Contents |
|------|----------|
| `data/shop.db` | SQLite database (products, orders, requests, settings, admins) |
| `data/uploads/` | Uploaded product and theme images |
| `data/secret_key` | Session signing key, generated on first run |

**Back up this folder.** The database schema is created automatically on startup.

## Configuration

| Environment variable | Default | Purpose |
|---|---|---|
| `PRINTNEST_DATA` | `./data` | Where the database, uploads and secret key are kept |
| `PRINTNEST_SECRET` | contents of `data/secret_key` | Overrides the session signing key |

Store settings such as currency and shipping are edited in the admin portal under **Settings**, not in config files.

## Deployment

Run the app with gunicorn behind a reverse proxy such as nginx. The app trusts one proxy hop for the client IP and HTTPS scheme.

```bash
venv/bin/gunicorn --workers 3 --threads 4 --timeout 120 --bind 127.0.0.1:8016 app:app
```

Example systemd unit:

```ini
[Unit]
Description=MeshMaker Flask app
After=network.target

[Service]
User=www-data
WorkingDirectory=/path/to/MeshMaker
ExecStart=/path/to/MeshMaker/venv/bin/gunicorn --workers 3 --threads 4 --timeout 120 --bind 127.0.0.1:8016 app:app
Restart=always

[Install]
WantedBy=multi-user.target
```

Uploads can be up to 60 MB per request, so set `client_max_body_size` in nginx to match.

## Tests

```bash
python test_app.py
```

The tests run end to end against a temporary data folder and leave `data/` untouched.

## Project layout

```
app.py            # the whole application: routes, DB schema, image handling, CLI
test_app.py       # end-to-end tests
templates/        # storefront templates; admin/ holds the admin portal
static/           # css, js, images
requirements.txt
```

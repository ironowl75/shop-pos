# Shop POS — self-hosted sales & inventory

Simple retail POS: products with **variants (sizes etc.)**, barcode/SKU search,
customers, **bundle deals**, low-stock alerts, and PDF receipts.
FastAPI + SQLite (one file) behind a single web UI. No build step.

## Run with Docker

```bash
docker compose up -d --build
# open http://localhost:8000  (or http://<your-host-ip>:8000)
```

All data lives in `./data/shop.db` (bind-mounted volume). Back that folder up
and you back up the shop. `docker compose down` stops it without losing data.

> On Umbrel: change `SHOP_PORT` (or the left-hand port) if 8000 is taken.

## Remote access via VPN (recommended)

The app has a PIN login but no transport encryption, so **only use it over
your VPN** — never forward port 8000 on your router / expose it to the internet:

```bash
# on the host, e.g. WireGuard / Tailscale: pick a non-default port if you like
SHOP_PORT=8443 docker compose up -d --build
# then, from a VPN-connected device: http://<vpn-ip>:8443
```

If you later want public access, put it behind a reverse proxy with HTTPS
(and a real username/password), not plain port-forwarding.

## First use

1. **First run → setup screen:** create the owner username + a 4–8 digit PIN.
   Every later visit shows the PIN unlock screen (12-hour sessions, 🔒 Lock to
   sign out). PINs are salted + PBKDF2-hashed, never stored in plain text.
   Owner can add staff PINs via `POST /api/users` and change PINs via
   `POST /api/auth/change-pin` (change kills all sessions, forcing re-unlock).
   Staff can sell and adjust stock; only the owner edits products/bundles/customers.
2. Click **Seed demo data** (or Inventory → add your first product/variant).
2. Inventory: add products, then variants with SKU, barcode, price, stock.
   Low-stock threshold is per-product (overridable per variant).
3. Bundles: tick variants + quantities, set one bundle price
   (e.g. 3 × $15 shirts for $40). It appears as a one-tap card on the POS.
4. POS: scan/type barcode or SKU, tap bundle cards or items, pick a
   customer, complete sale. Stock decrements server-side; overselling
   is rejected. Sales → **PDF receipt**.

## API (bonus)

`GET /api/health` · `/api/products` · `/api/search?q=` · `/api/low-stock` ·
`/api/customers` · `/api/bundles` · `POST /api/sales` ·
`GET /api/sales/{id}/receipt.pdf` · `GET /api/reports/summary`

Money is integer cents everywhere in the API.

## Local (no Docker)

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
DATABASE_PATH=data/shop.db .venv/bin/python -m uvicorn app.main:app --port 8000
```

## Next ideas (not in v1)

Login / staff roles · suppliers & purchase orders · categories in UI ·
email receipts · remote access via Umbrel proxy / VPN

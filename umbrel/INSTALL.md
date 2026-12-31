# Installing Shop POS on umbrelOS

Murmur (this chat) runs inside its own container and **cannot reach the
host Docker daemon or install custom apps directly**. Umbrel's supported
route for custom containers is **Portainer** (per
umbrel.com/support/apps/running-custom-docker-containers).

## Option A — Portainer (recommended)

Portainer is already installed on this Umbrel (v2.45.6, ready).
Open it at `http://umbrel.local:9000` (sign in with your Umbrel password).

1. Create an **empty** repo on GitHub (e.g. `shop-pos`, public is fine).
   The project folder is already a git repo with one commit. On any
   machine with the folder, push it:
   ```bash
   git remote add origin https://github.com/<you>/shop-pos.git
   git push -u origin main
   ```
   (Download the folder first via Files → Apps → Murmur → data →
   projects/shop-pos if you don't have it locally.)
2. Portainer → **Stacks → + Create stack → Repository**
   → Repository URL: `https://github.com/<you>/shop-pos` → Reference:
   `portainer-stack.yml` → Deploy. Portainer builds the image from
   the `Dockerfile` in the repo root.
3. Open `http://umbrel.local:8000` (or `http://<your-vpn-ip>:8000` over
   your VPN). First visit: create the owner username + 4–8 digit PIN.

Notes:

- Data lives in the named volume `shop-pos-data`. Back it up with
  `docker volume inspect shop-pos-data` / Portainer's volume backup —
  do **not** use the `./data` bind-mount compose on Umbrel.
- Set `SHOP_PORT` in the stack environment if 8000 is taken.
- This is a **custom** container: it is not behind Umbrel's
  Require-Umbrel-login gate. The PIN login protects it, but it is still
  plain HTTP — VPN only, never port-forward it on your router.

## Option B — host Docker (no Portainer)

SSH into the umbrelOS host, copy this folder there, then:

```bash
docker compose up -d --build   # uses ./data bind mount — back that folder up
```

## Option C — let Murmur install Portainer for you

In umbrelOS: **Settings → AI agents (MCP) → on → Murmur → grant Apps/System
access → paste the message it shows into this chat**. Then ask again and
Murmur can install Portainer via the Umbrel MCP tools. (The custom stack
itself still needs the repo/file step in Option A.)

## After install

First run shows the owner PIN setup screen. Then use Inventory to add
products/variants, Bundles for deals (e.g. 3 × $15 shirts for $40),
and the POS to sell. Sales → PDF receipt.

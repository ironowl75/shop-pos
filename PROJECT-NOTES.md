# Shop POS

## What we know
- Retail business
- Inventory, sales, customers, low-stock alerts
- Product variants and bundle deals (3x $15 for $40)
- PIN login with owner/staff roles
- Remote access via VPN only, no public port-forward
- Docker, FastAPI + SQLite, port 8000 (SHOP_PORT configurable)
- Umbrel install via Portainer (named volume shop-pos-data, portainer-stack.yml); MCP connected, Portainer 2.45.6 installed/ready; last step is pushing the committed git repo to GitHub and creating a Portainer Git stack

## How to work on this

"""Small retail POS + inventory. FastAPI + SQLite. Money is integer cents."""
import os, sqlite3, io, hashlib, hmac, secrets
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, Depends, Header
from fastapi.responses import FileResponse, Response, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

DB_PATH = Path(os.environ.get("DATABASE_PATH", "data/shop.db"))
STATIC = Path(__file__).parent / "static"

def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

def db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    return con

def init_db():
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS products(
            id INTEGER PRIMARY KEY, name TEXT NOT NULL, category TEXT DEFAULT '',
            low_stock_threshold INTEGER NOT NULL DEFAULT 5, created_at TEXT NOT NULL DEFAULT '');
        CREATE TABLE IF NOT EXISTS variants(
            id INTEGER PRIMARY KEY, product_id INTEGER NOT NULL REFERENCES products(id),
            name TEXT NOT NULL DEFAULT '', sku TEXT UNIQUE, barcode TEXT UNIQUE,
            price_cents INTEGER NOT NULL DEFAULT 0, cost_cents INTEGER NOT NULL DEFAULT 0,
            stock INTEGER NOT NULL DEFAULT 0, low_stock_threshold INTEGER);
        CREATE TABLE IF NOT EXISTS customers(
            id INTEGER PRIMARY KEY, name TEXT NOT NULL, email TEXT DEFAULT '', phone TEXT DEFAULT '',
            notes TEXT DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
        CREATE TABLE IF NOT EXISTS bundles(
            id INTEGER PRIMARY KEY, name TEXT NOT NULL, price_cents INTEGER NOT NULL, created_at TEXT NOT NULL DEFAULT '');
        CREATE TABLE IF NOT EXISTS bundle_items(
            bundle_id INTEGER NOT NULL REFERENCES bundles(id), variant_id INTEGER NOT NULL REFERENCES variants(id),
            qty INTEGER NOT NULL DEFAULT 1, PRIMARY KEY(bundle_id, variant_id));
        CREATE TABLE IF NOT EXISTS sales(
            id INTEGER PRIMARY KEY, customer_id INTEGER REFERENCES customers(id),
            total_cents INTEGER NOT NULL, savings_cents INTEGER NOT NULL DEFAULT 0,
            payment TEXT DEFAULT 'cash', created_at TEXT NOT NULL DEFAULT '');
        CREATE TABLE IF NOT EXISTS sale_items(
            id INTEGER PRIMARY KEY, sale_id INTEGER NOT NULL REFERENCES sales(id),
            variant_id INTEGER REFERENCES variants(id), bundle_id INTEGER REFERENCES bundles(id),
            label TEXT NOT NULL, qty INTEGER NOT NULL, unit_price_cents INTEGER NOT NULL,
            line_total_cents INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS users(
            id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE,
            pin_hash TEXT NOT NULL, pin_salt TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'staff' CHECK(role IN ('owner','staff')),
            created_at TEXT NOT NULL DEFAULT '');
        CREATE TABLE IF NOT EXISTS sessions(
            token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
            expires_at TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT '');
        """)

# ---------- schemas ----------
class ProductIn(BaseModel):
    name: str; category: str = ""; low_stock_threshold: int = 5
class VariantIn(BaseModel):
    name: str = ""; sku: Optional[str] = None; barcode: Optional[str] = None
    price_cents: int = Field(ge=0); cost_cents: int = Field(ge=0, default=0)
    stock: int = Field(ge=0, default=0); low_stock_threshold: Optional[int] = None
class StockAdj(BaseModel):
    delta: int; note: str = ""  # + restock, - manual removal
class VariantPatch(BaseModel):
    name: Optional[str] = None; sku: Optional[str] = None; barcode: Optional[str] = None
    price_cents: Optional[int] = None; cost_cents: Optional[int] = None
    low_stock_threshold: Optional[int] = None
class CustomerIn(BaseModel):
    name: str; email: str = ""; phone: str = ""; notes: str = ""
class BundleItemIn(BaseModel):
    variant_id: int; qty: int = Field(ge=1, default=1)
class BundleIn(BaseModel):
    name: str; price_cents: int = Field(ge=0); items: list[BundleItemIn]
class CartLine(BaseModel):
    variant_id: Optional[int] = None; bundle_id: Optional[int] = None; qty: int = Field(ge=1, default=1)
class SaleIn(BaseModel):
    customer_id: Optional[int] = None; payment: str = "cash"; items: list[CartLine]
class SetupIn(BaseModel):
    username: str = Field(min_length=2, max_length=40); pin: str
class LoginIn(BaseModel):
    username: str; pin: str
class CreateUserIn(BaseModel):
    username: str = Field(min_length=2, max_length=40); pin: str; role: str = "staff"
class ChangePinIn(BaseModel):
    current_pin: str; new_pin: str

def valid_pin(pin: str) -> bool:
    return pin.isdigit() and 4 <= len(pin) <= 8

def hash_pin(pin: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", pin.encode(), salt.encode(), 200_000).hex()

def make_session(c, user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    c.execute("INSERT INTO sessions(token_hash,user_id,expires_at,created_at) VALUES(?,?,?,?)",
              (hashlib.sha256(token.encode()).hexdigest(), user_id,
               (datetime.now(timezone.utc) + timedelta(hours=12)).isoformat(timespec="seconds"), now()))
    return token

def get_current_user(authorization: str | None = Header(default=None)):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "login required")
    with db() as c:
        s = c.execute("SELECT * FROM sessions WHERE token_hash=?",
                      (hashlib.sha256(authorization[7:].encode()).hexdigest(),)).fetchone()
        if not s or s["expires_at"] <= now():
            if s: c.execute("DELETE FROM sessions WHERE token_hash=?", (s["token_hash"],))
            raise HTTPException(401, "session expired — enter your PIN")
        u = c.execute("SELECT id,username,role FROM users WHERE id=?", (s["user_id"],)).fetchone()
        if not u: raise HTTPException(401, "user not found")
        return dict(u)

def require_owner(user: dict = Depends(get_current_user)):
    if user["role"] != "owner": raise HTTPException(403, "owner only")
    return user

app = FastAPI(title="Shop POS")
init_db()

# ---------- helpers ----------
def rows(c, q, args=()):
    return [dict(r) for r in c.execute(q, args)]

def variant_view(c, v):
    d = dict(v)
    p = c.execute("SELECT * FROM products WHERE id=?", (v["product_id"],)).fetchone()
    d.update(product_name=p["name"], category=p["category"],
             effective_low=d["low_stock_threshold"] if d["low_stock_threshold"] is not None else p["low_stock_threshold"],
             low_stock=v["stock"] <= (d["low_stock_threshold"] if d["low_stock_threshold"] is not None else p["low_stock_threshold"]))
    return d

def all_variants(c):
    return [variant_view(c, r) for r in c.execute("SELECT * FROM variants ORDER BY product_id, id")]

# ---------- catalog ----------
@app.get("/api/health")
def health(): return {"ok": True, "time": now()}

# ---------- auth (PIN unlock) ----------
@app.get("/api/auth/status")
def auth_status():
    with db() as c:
        return {"setup_required": c.execute("SELECT COUNT(*) n FROM users").fetchone()["n"] == 0}

@app.post("/api/auth/setup", status_code=201)
def auth_setup(b: SetupIn):
    if not valid_pin(b.pin): raise HTTPException(400, "PIN must be 4–8 digits")
    with db() as c:
        if c.execute("SELECT 1 FROM users").fetchone(): raise HTTPException(409, "setup already done — use login")
        salt = secrets.token_hex(16)
        cur = c.execute("INSERT INTO users(username,pin_hash,pin_salt,role,created_at) VALUES(?,?,?,?,?)",
                        (b.username.strip(), hash_pin(b.pin, salt), salt, "owner", now()))
        return {"token": make_session(c, cur.lastrowid), "user": {"id": cur.lastrowid, "username": b.username, "role": "owner"}}

@app.post("/api/auth/login")
def auth_login(b: LoginIn):
    with db() as c:
        u = c.execute("SELECT * FROM users WHERE username=?", (b.username.strip(),)).fetchone()
        if not u or not hmac.compare_digest(hash_pin(b.pin, u["pin_salt"]), u["pin_hash"]):
            raise HTTPException(401, "wrong PIN or username")
        return {"token": make_session(c, u["id"]), "user": {"id": u["id"], "username": u["username"], "role": u["role"]}}

@app.post("/api/auth/logout")
def auth_logout(authorization: str | None = Header(default=None)):
    if authorization and authorization.startswith("Bearer "):
        with db() as c: c.execute("DELETE FROM sessions WHERE token_hash=?", (hashlib.sha256(authorization[7:].encode()).hexdigest(),))
    return {"ok": True}

@app.get("/api/auth/me")
def auth_me(user: dict = Depends(get_current_user)): return user

@app.get("/api/users")
def list_users(user: dict = Depends(require_owner)):
    with db() as c: return rows(c, "SELECT id,username,role,created_at FROM users ORDER BY id")

@app.post("/api/users", status_code=201)
def create_user(b: CreateUserIn, user: dict = Depends(require_owner)):
    if not valid_pin(b.pin): raise HTTPException(400, "PIN must be 4–8 digits")
    if b.role not in ("owner", "staff"): raise HTTPException(400, "role must be owner or staff")
    with db() as c:
        try:
            salt = secrets.token_hex(16)
            cur = c.execute("INSERT INTO users(username,pin_hash,pin_salt,role,created_at) VALUES(?,?,?,?,?)",
                            (b.username.strip(), hash_pin(b.pin, salt), salt, b.role, now()))
        except sqlite3.IntegrityError: raise HTTPException(409, "username already exists")
        return {"id": cur.lastrowid, "username": b.username, "role": b.role}

@app.post("/api/auth/change-pin")
def change_pin(b: ChangePinIn, user: dict = Depends(get_current_user)):
    if not valid_pin(b.new_pin): raise HTTPException(400, "new PIN must be 4–8 digits")
    with db() as c:
        u = c.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone()
        if not hmac.compare_digest(hash_pin(b.current_pin, u["pin_salt"]), u["pin_hash"]):
            raise HTTPException(401, "current PIN is wrong")
        salt = secrets.token_hex(16)
        c.execute("UPDATE users SET pin_hash=?, pin_salt=? WHERE id=?", (hash_pin(b.new_pin, salt), salt, user["id"]))
        c.execute("DELETE FROM sessions WHERE user_id=?", (user["id"],))  # force re-unlock on all devices
        return {"ok": True}

@app.get("/api/products")
def list_products(user: dict = Depends(get_current_user)):
    with db() as c:
        out = []
        for p in c.execute("SELECT * FROM products ORDER BY name"):
            vs = [variant_view(c, v) for v in c.execute("SELECT * FROM variants WHERE product_id=? ORDER BY id", (p["id"],))]
            out.append({**dict(p), "variants": vs, "total_stock": sum(v["stock"] for v in vs)})
        return out

@app.post("/api/products", status_code=201)
def create_product(b: ProductIn, user: dict = Depends(require_owner)):
    with db() as c:
        cur = c.execute("INSERT INTO products(name,category,low_stock_threshold,created_at) VALUES(?,?,?,?)",
                        (b.name, b.category, b.low_stock_threshold, now()))
        return {"id": cur.lastrowid, **b.model_dump()}

@app.post("/api/products/{pid}/variants", status_code=201)
def create_variant(pid: int, b: VariantIn, user: dict = Depends(require_owner)):
    with db() as c:
        if not c.execute("SELECT 1 FROM products WHERE id=?", (pid,)).fetchone():
            raise HTTPException(404, "product not found")
        try:
            cur = c.execute("INSERT INTO variants(product_id,name,sku,barcode,price_cents,cost_cents,stock,low_stock_threshold) VALUES(?,?,?,?,?,?,?,?)",
                            (pid, b.name, b.sku or None, b.barcode or None, b.price_cents, b.cost_cents, b.stock, b.low_stock_threshold))
        except sqlite3.IntegrityError as e:
            raise HTTPException(409, f"duplicate sku/barcode: {e}")
        return {"id": cur.lastrowid, **b.model_dump()}

@app.patch("/api/variants/{vid}")
def patch_variant(vid: int, b: VariantPatch, user: dict = Depends(require_owner)):
    data = {k: v for k, v in b.model_dump().items() if v is not None}
    if not data: raise HTTPException(400, "nothing to update")
    with db() as c:
        if not c.execute("SELECT 1 FROM variants WHERE id=?", (vid,)).fetchone():
            raise HTTPException(404, "variant not found")
        try:
            c.execute(f"UPDATE variants SET {', '.join(k+'=?' for k in data)} WHERE id=?", (*data.values(), vid))
        except sqlite3.IntegrityError as e:
            raise HTTPException(409, str(e))
        return variant_view(c, c.execute("SELECT * FROM variants WHERE id=?", (vid,)).fetchone())

@app.post("/api/variants/{vid}/stock")
def adjust_stock(vid: int, b: StockAdj, user: dict = Depends(get_current_user)):
    with db() as c:
        v = c.execute("SELECT * FROM variants WHERE id=?", (vid,)).fetchone()
        if not v: raise HTTPException(404, "variant not found")
        if v["stock"] + b.delta < 0: raise HTTPException(409, "stock would go negative")
        c.execute("UPDATE variants SET stock=stock+? WHERE id=?", (b.delta, vid))
        return variant_view(c, c.execute("SELECT * FROM variants WHERE id=?", (vid,)).fetchone())

@app.get("/api/search")
def search(q: str = "", user: dict = Depends(get_current_user)):
    q = q.strip().lower()
    with db() as c:
        vs = all_variants(c)
        if q:
            vs = [v for v in vs if q in (v.get("barcode") or "").lower() or q in (v.get("sku") or "").lower()
                  or q in v["product_name"].lower() or q in v["name"].lower()]
        return vs[:50]

@app.get("/api/low-stock")
def low_stock(user: dict = Depends(get_current_user)):
    with db() as c: return [v for v in all_variants(c) if v["low_stock"]]

# ---------- customers ----------
@app.get("/api/customers")
def list_customers(q: str = "", user: dict = Depends(get_current_user)):
    with db() as c:
        if q.strip():
            return rows(c, "SELECT * FROM customers WHERE lower(name) LIKE ? OR lower(email) LIKE ? OR phone LIKE ? ORDER BY name",
                        (f"%{q.lower()}%", f"%{q.lower()}%", f"%{q}%"))
        return rows(c, "SELECT * FROM customers ORDER BY name")

@app.post("/api/customers", status_code=201)
def create_customer(b: CustomerIn, user: dict = Depends(require_owner)):
    with db() as c:
        cur = c.execute("INSERT INTO customers(name,email,phone,notes,created_at) VALUES(?,?,?,?,?)",
                        (b.name, b.email, b.phone, b.notes, now()))
        return {"id": cur.lastrowid, **b.model_dump()}

# ---------- bundles ----------
@app.get("/api/bundles")
def list_bundles(user: dict = Depends(get_current_user)):
    with db() as c:
        out = []
        for b in c.execute("SELECT * FROM bundles ORDER BY name"):
            items, regular = [], 0
            for it in c.execute("SELECT bi.qty, v.* FROM bundle_items bi JOIN variants v ON v.id=bi.variant_id WHERE bi.bundle_id=?", (b["id"],)):
                items.append({**dict(it), "regular_total_cents": it["price_cents"] * it["qty"]})
                regular += it["price_cents"] * it["qty"]
            out.append({**dict(b), "items": items, "regular_total_cents": regular,
                        "savings_cents": regular - b["price_cents"]})
        return out

@app.post("/api/bundles", status_code=201)
def create_bundle(b: BundleIn, user: dict = Depends(require_owner)):
    with db() as c:
        if not b.items: raise HTTPException(400, "bundle needs at least one item")
        cur = c.execute("INSERT INTO bundles(name,price_cents,created_at) VALUES(?,?,?)", (b.name, b.price_cents, now()))
        for it in b.items:
            if not c.execute("SELECT 1 FROM variants WHERE id=?", (it.variant_id,)).fetchone():
                raise HTTPException(404, f"variant {it.variant_id} not found")
            c.execute("INSERT INTO bundle_items(bundle_id,variant_id,qty) VALUES(?,?,?)", (cur.lastrowid, it.variant_id, it.qty))
        return {"id": cur.lastrowid, **b.model_dump()}

# ---------- sales ----------
@app.post("/api/sales", status_code=201)
def create_sale(b: SaleIn, user: dict = Depends(get_current_user)):
    if not b.items: raise HTTPException(400, "cart is empty")
    with db() as c:
        if b.customer_id and not c.execute("SELECT 1 FROM customers WHERE id=?", (b.customer_id,)).fetchone():
            raise HTTPException(404, "customer not found")
        total, savings, lines = 0, 0, []
        for line in b.items:
            if line.bundle_id:
                bn = c.execute("SELECT * FROM bundles WHERE id=?", (line.bundle_id,)).fetchone()
                if not bn: raise HTTPException(404, "bundle not found")
                comps = rows(c, "SELECT bi.qty, v.id variant_id, v.stock, v.price_cents, v.product_id, v.name FROM bundle_items bi JOIN variants v ON v.id=bi.variant_id WHERE bi.bundle_id=?", (bn["id"],))
                for comp in comps:
                    if comp["stock"] < comp["qty"] * line.qty:
                        raise HTTPException(409, f"insufficient stock for variant {comp['variant_id']}")
                for comp in comps:
                    c.execute("UPDATE variants SET stock=stock-? WHERE id=?", (comp["qty"] * line.qty, comp["variant_id"]))
                regular = sum(x["price_cents"] * x["qty"] for x in comps) * line.qty
                lines.append({"variant_id": None, "bundle_id": bn["id"], "label": f"{bn['name']} x{line.qty}",
                              "qty": line.qty, "unit_price_cents": bn["price_cents"], "line_total_cents": bn["price_cents"] * line.qty})
                total += bn["price_cents"] * line.qty; savings += regular - bn["price_cents"] * line.qty
            elif line.variant_id:
                v = c.execute("SELECT * FROM variants WHERE id=?", (line.variant_id,)).fetchone()
                if not v: raise HTTPException(404, "variant not found")
                if v["stock"] < line.qty: raise HTTPException(409, f"insufficient stock: {v['sku'] or v['id']}")
                c.execute("UPDATE variants SET stock=stock-? WHERE id=?", (line.qty, v["id"]))
                label = v["sku"] or f"variant {v['id']}"
                lines.append({"variant_id": v["id"], "bundle_id": None, "label": f"{label} ({v['name']}) x{line.qty}",
                              "qty": line.qty, "unit_price_cents": v["price_cents"], "line_total_cents": v["price_cents"] * line.qty})
                total += v["price_cents"] * line.qty
            else:
                raise HTTPException(400, "line needs variant_id or bundle_id")
        cur = c.execute("INSERT INTO sales(customer_id,total_cents,savings_cents,payment,created_at) VALUES(?,?,?,?,?)",
                        (b.customer_id, total, savings, b.payment, now()))
        sid = cur.lastrowid
        for ln in lines:
            c.execute("INSERT INTO sale_items(sale_id,variant_id,bundle_id,label,qty,unit_price_cents,line_total_cents) VALUES(?,?,?,?,?,?,?)",
                      (sid, ln["variant_id"], ln["bundle_id"], ln["label"], ln["qty"], ln["unit_price_cents"], ln["line_total_cents"]))
        return {"id": sid, "total_cents": total, "savings_cents": savings, "lines": lines}

@app.get("/api/sales")
def list_sales(limit: int = 50, user: dict = Depends(get_current_user)):
    with db() as c:
        return rows(c, "SELECT s.*, cu.name customer_name FROM sales s LEFT JOIN customers cu ON cu.id=s.customer_id ORDER BY s.id DESC LIMIT ?", (limit,))

@app.get("/api/sales/{sid}")
def get_sale(sid: int, user: dict = Depends(get_current_user)):
    with db() as c:
        s = c.execute("SELECT s.*, cu.name customer_name FROM sales s LEFT JOIN customers cu ON cu.id=s.customer_id WHERE s.id=?", (sid,)).fetchone()
        if not s: raise HTTPException(404, "sale not found")
        return {**dict(s), "items": rows(c, "SELECT * FROM sale_items WHERE sale_id=? ORDER BY id", (sid,))}

@app.get("/api/sales/{sid}/receipt.pdf")
def receipt_pdf(sid: int, user: dict = Depends(get_current_user)):
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas
    sale = get_sale(sid, user)
    import tempfile
    tmp = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False)
    tmp.close()
    doc = canvas.Canvas(tmp.name, pagesize=A4)
    doc.setTitle(f"Receipt #{sid}")
    y = 800
    doc.setFont("Helvetica-Bold", 18); doc.drawString(50, y, f"Receipt #{sid}"); y -= 28
    doc.setFont("Helvetica", 11)
    doc.drawString(50, y, f"Date: {sale['created_at']}   Payment: {sale['payment']}"); y -= 18
    if sale["customer_name"]: doc.drawString(50, y, f"Customer: {sale['customer_name']}"); y -= 24
    for it in sale["items"]:
        doc.drawString(50, y, f"{it['label']}  —  ${it['line_total_cents']/100:.2f}"); y -= 18
    y -= 10; doc.setFont("Helvetica-Bold", 12)
    doc.drawString(50, y, f"Total: ${sale['total_cents']/100:.2f}")
    if sale["savings_cents"]: doc.drawString(50, y-18, f"Bundle savings: ${sale['savings_cents']/100:.2f}")
    doc.save()
    data = Path(tmp.name).read_bytes(); Path(tmp.name).unlink(missing_ok=True)
    return Response(data, media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="receipt-{sid}.pdf"'})

@app.get("/api/reports/summary")
def summary(user: dict = Depends(get_current_user)):
    with db() as c:
        today = now()[:10]
        rev = c.execute("SELECT COALESCE(SUM(total_cents),0) t, COUNT(*) n FROM sales WHERE substr(created_at,1,10)=?", (today,)).fetchone()
        total = c.execute("SELECT COALESCE(SUM(total_cents),0) t, COUNT(*) n FROM sales").fetchone()
        return {"today": {"revenue_cents": rev["t"], "sales": rev["n"]}, "all_time": {"revenue_cents": total["t"], "sales": total["n"]},
                "low_stock_count": len([v for v in all_variants(c) if v["low_stock"]])}

@app.post("/api/seed")
def seed(user: dict = Depends(require_owner)):
    with db() as c:
        if c.execute("SELECT COUNT(*) n FROM products").fetchone()["n"]:
            return {"seeded": False, "note": "already has data"}
        cur = c.execute("INSERT INTO products(name,category,low_stock_threshold,created_at) VALUES('T-Shirt','Apparel',3,?)", (now(),))
        pid = cur.lastrowid
        for name, sku, bc, price, stock in [("Small","TS-S","1111",1500,10),("Medium","TS-M","2222",1500,2),("Large","TS-L","3333",1500,0)]:
            c.execute("INSERT INTO variants(product_id,name,sku,barcode,price_cents,stock) VALUES(?,?,?,?,?,?)", (pid, name, sku, bc, price, stock))
        cur2 = c.execute("INSERT INTO products(name,category,low_stock_threshold,created_at) VALUES('Coffee Mug','Kitchen',2,?)", (now(),))
        mug = c.execute("INSERT INTO variants(product_id,name,sku,barcode,price_cents,stock) VALUES(?,?,?,?,?,?)", (cur2.lastrowid, "Standard", "MUG-1", "4444", 1200, 8)).lastrowid
        # Bundle example from spec: 3 x $15 items for $40 — uses TS variants
        vs = [r["id"] for r in c.execute("SELECT id FROM variants WHERE product_id=? ORDER BY id", (pid,))]
        bcur = c.execute("INSERT INTO bundles(name,price_cents,created_at) VALUES(?,?,?)", ("Trio Tee Bundle", 4000, now()))
        for vid in vs: c.execute("INSERT INTO bundle_items(bundle_id,variant_id,qty) VALUES(?,?,1)", (bcur.lastrowid, vid))
        return {"seeded": True, "bundle_example": "Trio Tee Bundle: 1x each Small/Medium/Large ($45 regular) for $40"}

@app.get("/", response_class=HTMLResponse)
def ui(): return FileResponse(STATIC / "index.html")
app.mount("/static", StaticFiles(directory=STATIC), name="static")
from flask import Flask, render_template, request, redirect, url_for, session, flash, jsonify, Response
from flask_socketio import SocketIO, emit
from werkzeug.security import generate_password_hash, check_password_hash
from datetime import datetime, timedelta
from dotenv import load_dotenv
import os
import io
import csv
import uuid
from config import FUEL_PRICES, get_total_pumps, get_db, init_db, REQUEST_TIMEOUT_MINUTES, MAX_LOGIN_ATTEMPTS, LOCKOUT_MINUTES, get_show_inventory
import requests as http_requests
from flask_wtf.csrf import CSRFProtect
from flask_talisman import Talisman
from utils import sanitize, log_notification, generate_qr_base64, expire_old_requests, get_fuel_prices, check_rate_limit, clear_rate_limit, verify_notify_secret

# Load .env
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

app = Flask(__name__, template_folder="templates/provider")
csrf = CSRFProtect(app)

# ── Hardcoded Admin Credentials ────────────────────────────────
ADMIN_USERNAME = "admin1"
ADMIN_PASSWORD = "admin1"

# ── Security Configuration ─────────────────────────────────────
app.secret_key = os.environ.get("PROVIDER_SECRET_KEY", "provider_secret_key_2026_!@#")
NOTIFY_SECRET = os.environ.get("NOTIFY_SECRET", "notify_shared_secret_2026")

app.config.update(
    SESSION_COOKIE_NAME="provider_session",
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=timedelta(hours=2),
)

# ── Security Headers ──────────────────────────────────────────
Talisman(app,
         force_https=False,
         content_security_policy=None,
         session_cookie_secure=False)

socketio = SocketIO(app, cors_allowed_origins=["http://localhost:5000", "http://localhost:5001"], async_mode="threading")

# ── Rate Limiting (in-memory) ──────────────────────────────────
_login_attempts = {}

# Track last expiry run
_last_expiry_check = {"time": None}


@app.before_request
def enforce_session_security():
    session.permanent = True
    now = datetime.now()
    if _last_expiry_check["time"] is None or (now - _last_expiry_check["time"]).total_seconds() > 60:
        expire_old_requests()
        _last_expiry_check["time"] = now


# ── Error Handlers ─────────────────────────────────────────────

@app.errorhandler(404)
def page_not_found(e):
    return render_template("errors.html", code=404, message="Page not found"), 404


@app.errorhandler(500)
def internal_error(e):
    return render_template("errors.html", code=500, message="Something went wrong"), 500


# ── Public Pages ───────────────────────────────────────────────

@app.route("/")
def index():
    return render_template("index.html")


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("index"))


@app.route("/operator_logout/<token>", methods=["POST"])
@csrf.exempt
def operator_logout(token):
    """Token-based operator logout — does NOT touch Flask session."""
    conn = get_db()
    try:
        op = conn.execute("SELECT username FROM operators WHERE session_token=?", (token,)).fetchone()
        if op:
            conn.execute(
                "UPDATE operators SET is_online=0, session_token=NULL, last_logout=? WHERE session_token=?",
                (datetime.now().isoformat(), token)
            )
            conn.commit()
    finally:
        conn.close()
    return redirect(url_for("index"))


# ── Operator Login ──────────────────────────────────

@app.route("/operator_login", methods=["GET", "POST"])
def operator_login():
    if request.method == "POST":
        client_ip = request.remote_addr or "unknown"
        if not check_rate_limit(_login_attempts, client_ip, MAX_LOGIN_ATTEMPTS, LOCKOUT_MINUTES * 60):
            flash(f"Too many login attempts. Please wait {LOCKOUT_MINUTES} minutes.", "error")
            return redirect(url_for("operator_login"))

        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")

        conn = get_db()
        try:
            operator = conn.execute("SELECT * FROM operators WHERE username=?", (username,)).fetchone()
        finally:
            conn.close()

        if operator and check_password_hash(operator["password"], password):
            if not operator["assigned_pump"]:
                flash("No pump assigned to your account. Contact admin.", "error")
                return redirect(url_for("operator_login"))
            clear_rate_limit(_login_attempts, client_ip)

            # Generate unique session token (enables multi-tab)
            token = uuid.uuid4().hex
            conn2 = get_db()
            try:
                conn2.execute(
                    "UPDATE operators SET is_online=1, session_token=?, last_login=? WHERE username=?",
                    (token, datetime.now().isoformat(), username)
                )
                conn2.commit()
            finally:
                conn2.close()

            return redirect(url_for("station", token=token))
        else:
            flash("Invalid username or password.", "error")

    return render_template("operator_login.html")


# ── Admin Login (hardcoded credentials) ────────────────────────

@app.route("/admin_login", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        client_ip = request.remote_addr or "unknown"
        if not check_rate_limit(_login_attempts, client_ip, MAX_LOGIN_ATTEMPTS, LOCKOUT_MINUTES * 60):
            flash(f"Too many login attempts. Please wait {LOCKOUT_MINUTES} minutes.", "error")
            return redirect(url_for("admin_login"))

        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")

        if username == ADMIN_USERNAME and password == ADMIN_PASSWORD:
            clear_rate_limit(_login_attempts, client_ip)
            session["role"] = "admin"
            session["username"] = ADMIN_USERNAME
            session["full_name"] = "Administrator"
            return redirect(url_for("admin"))
        else:
            flash("Invalid admin credentials.", "error")

    return render_template("admin_login.html")


# ── Admin Auth Helper ──────────────────────────────────────────

def _require_admin():
    """Return True if current session is admin, else False."""
    return session.get("role") == "admin"


def _get_operator_by_token(token):
    """Look up operator by session token. Returns row or None."""
    conn = get_db()
    try:
        return conn.execute(
            "SELECT * FROM operators WHERE session_token=? AND is_online=1", (token,)
        ).fetchone()
    finally:
        conn.close()


# ── Station Panel ──────────────────────────────────

@app.route("/station/<token>")
def station(token):
    operator = _get_operator_by_token(token)
    if not operator:
        flash("Session expired. Please login again.", "error")
        return redirect(url_for("operator_login"))

    assigned_pump = operator["assigned_pump"]
    conn = get_db()
    try:
        requests_list = conn.execute("""
            SELECT fuel_requests.*, vehicles.driver_name, vehicles.wallet_balance
            FROM fuel_requests
            JOIN vehicles ON fuel_requests.vehicle_id = vehicles.vehicle_id
            WHERE LOWER(fuel_requests.status) IN ('pending','processing')
              AND fuel_requests.pump_number = ?
            ORDER BY fuel_requests.created_at ASC
        """, (assigned_pump,)).fetchall()
    finally:
        conn.close()

    return render_template("station.html",
                           requests=requests_list,
                           pumps=[assigned_pump],
                           operator_name=operator["full_name"],
                           assigned_pump=assigned_pump,
                           token=token,
                           qr_data=None,
                           qr_amount=None,
                           qr_vehicle=None)


# ── Start Dispensing (POST only) ─────────────────────────────

@app.route("/start/<token>/<int:request_id>", methods=["POST"])
def start_dispense(token, request_id):
    operator = _get_operator_by_token(token)
    if not operator:
        flash("Session expired. Please login again.", "error")
        return redirect(url_for("operator_login"))

    conn = get_db()
    try:
        request_data = conn.execute(
            "SELECT * FROM fuel_requests WHERE id=? AND status='pending'",
            (request_id,)
        ).fetchone()

        if not request_data:
            flash("Request not found or already processed.", "error")
            return redirect(url_for("station", token=token))

        vehicle = conn.execute(
            "SELECT * FROM vehicles WHERE vehicle_id=?",
            (request_data["vehicle_id"],)
        ).fetchone()

        cost = request_data["amount"]
        now = datetime.now().isoformat()
        op_name = operator["full_name"]
        qr_data = None

        # Wallet-only payment
        if vehicle["wallet_balance"] >= cost:
            new_balance = round(vehicle["wallet_balance"] - cost, 2)
            conn.execute("UPDATE vehicles SET wallet_balance=? WHERE vehicle_id=?",
                         (new_balance, vehicle["vehicle_id"]))
            payment = "wallet"
            status = "completed"

            # Deduct fuel from inventory
            inv_fuel = request_data["fuel_type"]
            conn.execute("""
                UPDATE fuel_inventory SET current_stock = MAX(0, current_stock - ?), updated_at = ?
                WHERE fuel_type = ?
            """, (request_data["liters"], now, inv_fuel))

            log_notification(vehicle["vehicle_id"], vehicle["driver_name"], "fuel_dispensed",
                              f"Fuel dispensed: ₹{cost:.2f} deducted. Balance: ₹{new_balance:.2f}")
        else:
            payment = "none"
            status = "failed"
            new_balance = vehicle["wallet_balance"]
            deficit = round(cost - vehicle["wallet_balance"], 2)

            upi_str = f"upi://pay?pa=fuelpay@upi&pn=FuelPay&am={deficit}&cu=INR&tn=Fuel+Payment+{vehicle['vehicle_id']}"
            qr_data = generate_qr_base64(upi_str)

            log_notification(vehicle["vehicle_id"], vehicle["driver_name"], "payment_failed",
                              f"Insufficient balance for ₹{cost:.2f}. Wallet: ₹{vehicle['wallet_balance']:.2f}")

        conn.execute("""
            UPDATE fuel_requests SET status=?, payment_source=?, operator_name=?, updated_at=? WHERE id=?
        """, (status, payment, op_name, now, request_data["id"]))

        conn.commit()
    finally:
        conn.close()

    # Notify vehicle portal via HTTP
    try:
        http_requests.post("http://localhost:5000/api/notify", json={
            "event": "status_update",
            "request_id": request_data["id"],
            "vehicle_id": request_data["vehicle_id"],
            "status": status,
            "payment": payment,
            "amount": cost,
            "wallet_balance": new_balance,
            "pump": request_data["pump_number"],
            "time": now
        }, headers={"X-Notify-Secret": NOTIFY_SECRET}, timeout=2)
    except Exception:
        pass

    socketio.emit("status_update", {
        "request_id": request_data["id"],
        "status": status
    }, namespace="/provider")

    if status == "completed":
        flash(f"✅ Dispensing complete — ₹{cost:.2f} deducted from {request_data['vehicle_id']}'s wallet.", "success")
    else:
        flash(f"❌ Payment failed — {request_data['vehicle_id']} has insufficient wallet balance (₹{vehicle['wallet_balance']:.2f}). Need ₹{cost:.2f}.", "error")

    return redirect(url_for("station", token=token))


# ── Reject Request (POST only) ────────────────────────────────

@app.route("/reject/<token>/<int:request_id>", methods=["POST"])
def reject_request(token, request_id):
    operator = _get_operator_by_token(token)
    if not operator:
        flash("Session expired. Please login again.", "error")
        return redirect(url_for("operator_login"))

    conn = get_db()
    try:
        request_data = conn.execute(
            "SELECT * FROM fuel_requests WHERE id=? AND status='pending'",
            (request_id,)
        ).fetchone()

        if not request_data:
            flash("Request not found or already processed.", "error")
            return redirect(url_for("station", token=token))

        now = datetime.now().isoformat()
        conn.execute(
            "UPDATE fuel_requests SET status='rejected', payment_source='none', updated_at=? WHERE id=?",
            (now, request_id)
        )
        conn.commit()
    finally:
        conn.close()

    try:
        http_requests.post("http://localhost:5000/api/notify", json={
            "event": "status_update",
            "request_id": request_id,
            "vehicle_id": request_data["vehicle_id"],
            "status": "rejected",
            "payment": "none",
            "amount": request_data["amount"],
            "pump": request_data["pump_number"],
            "time": now
        }, headers={"X-Notify-Secret": NOTIFY_SECRET}, timeout=2)
    except Exception:
        pass

    socketio.emit("status_update", {
        "request_id": request_id,
        "status": "rejected"
    }, namespace="/provider")

    flash(f"Request from {request_data['vehicle_id']} rejected.", "info")
    return redirect(url_for("station", token=token))


# ── Station JSON API ──────────────────────────────────────────

@app.route("/api/station")
def api_station():
    if session.get("role") != "operator":
        return jsonify({"error": "unauthorized"}), 401

    assigned_pump = session.get("assigned_pump")
    conn = get_db()
    try:
        requests_list = conn.execute("""
            SELECT fuel_requests.*, vehicles.driver_name
            FROM fuel_requests
            JOIN vehicles ON fuel_requests.vehicle_id = vehicles.vehicle_id
            WHERE LOWER(fuel_requests.status) IN ('pending','processing')
              AND fuel_requests.pump_number = ?
            ORDER BY fuel_requests.created_at ASC
        """, (assigned_pump,)).fetchall()
    finally:
        conn.close()

    return jsonify([dict(r) for r in requests_list])


# ── Receive notifications from vehicle app ───────────────────

@app.route("/api/notify", methods=["POST"])
@csrf.exempt
def api_notify():
    if not verify_notify_secret(request, NOTIFY_SECRET):
        return jsonify({"error": "forbidden"}), 403

    data = request.get_json(silent=True)
    if not data:
        return jsonify({"error": "invalid"}), 400

    event = data.get("event", "new_request")
    socketio.emit(event, data, namespace="/provider")
    return jsonify({"ok": True})


# ── Admin Dashboard ────────────────────────────────

@app.route("/admin")
def admin():
    if not _require_admin():
        return redirect(url_for("admin_login"))

    conn = get_db()
    try:
        # Fuel transactions
        fuel_rows = conn.execute("""
            SELECT fuel_requests.*, vehicles.driver_name
            FROM fuel_requests
            JOIN vehicles ON fuel_requests.vehicle_id = vehicles.vehicle_id
            ORDER BY fuel_requests.created_at DESC
        """).fetchall()

        fuel_stats = conn.execute("""
            SELECT
                COALESCE(SUM(liters), 0) as total_liters,
                COALESCE(SUM(amount), 0) as total_fuel_revenue,
                COUNT(*) as completed_count
            FROM fuel_requests WHERE status='completed'
        """).fetchone()

        cancelled_rows = conn.execute("""
            SELECT fuel_requests.*, vehicles.driver_name
            FROM fuel_requests
            JOIN vehicles ON fuel_requests.vehicle_id = vehicles.vehicle_id
            WHERE fuel_requests.status IN ('cancelled', 'rejected', 'expired')
            ORDER BY fuel_requests.updated_at DESC
        """).fetchall()

        recharge_rows = conn.execute("SELECT * FROM recharges ORDER BY created_at DESC").fetchall()

        recharge_stats = conn.execute("""
            SELECT
                COALESCE(SUM(amount), 0) as total_recharge_amount,
                COUNT(*) as recharge_count
            FROM recharges
        """).fetchone()

        vehicles = conn.execute("""
            SELECT vehicle_id, driver_name, phone, wallet_balance, created_at
            FROM vehicles ORDER BY created_at DESC
        """).fetchall()

        # Fuel prices from DB
        fuel_prices_rows = conn.execute("SELECT * FROM fuel_prices ORDER BY id").fetchall()

        # Chart data: daily revenue (last 7 days)
        daily_revenue = [dict(r) for r in conn.execute("""
            SELECT DATE(created_at) as day, SUM(amount) as revenue, SUM(liters) as liters
            FROM fuel_requests WHERE status='completed'
            GROUP BY DATE(created_at) ORDER BY day DESC LIMIT 7
        """).fetchall()]

        # Fuel type breakdown
        fuel_type_breakdown = [dict(r) for r in conn.execute("""
            SELECT fuel_type, fuel_variant, SUM(liters) as total_liters, SUM(amount) as total_amount
            FROM fuel_requests WHERE status='completed'
            GROUP BY fuel_type, fuel_variant
        """).fetchall()]

        # Operator sales breakdown (for pie chart)
        operator_sales = [dict(r) for r in conn.execute("""
            SELECT operator_name, SUM(liters) as total_liters, SUM(amount) as total_amount
            FROM fuel_requests
            WHERE status='completed' AND operator_name != '' AND operator_name IS NOT NULL
            GROUP BY operator_name
        """).fetchall()]

        # Registered operators (with duty info)
        operators_list = conn.execute("""
            SELECT id, username, full_name, assigned_pump, is_online, last_login, last_logout, created_at
            FROM operators ORDER BY created_at DESC
        """).fetchall()

        # Find which pumps are already assigned
        assigned_pumps = set()
        for op in operators_list:
            if op["assigned_pump"]:
                assigned_pumps.add(op["assigned_pump"])
        total_pumps = get_total_pumps()
        available_pumps = [p for p in range(1, total_pumps + 1) if p not in assigned_pumps]

        # Fuel inventory
        fuel_inventory = [dict(r) for r in conn.execute(
            "SELECT * FROM fuel_inventory ORDER BY fuel_type"
        ).fetchall()]

        # Fuel orders
        fuel_orders = conn.execute(
            "SELECT * FROM fuel_orders ORDER BY ordered_at DESC"
        ).fetchall()

        # Notification log
        notifications = conn.execute("""
            SELECT * FROM notifications ORDER BY id DESC LIMIT 20
        """).fetchall()
    finally:
        conn.close()

    return render_template("admin.html",
                           requests=fuel_rows,
                           fuel_stats=fuel_stats,
                           cancelled_requests=cancelled_rows,
                           recharges=recharge_rows,
                           recharge_stats=recharge_stats,
                           vehicles=vehicles,
                           fuel_prices=fuel_prices_rows,
                           total_pumps=total_pumps,
                           daily_revenue=daily_revenue,
                           fuel_type_breakdown=fuel_type_breakdown,
                           operator_sales=operator_sales,
                           operators=operators_list,
                           available_pumps=available_pumps,
                           fuel_inventory=fuel_inventory,
                           fuel_orders=fuel_orders,
                           notifications=notifications,
                           show_inventory_to_users=get_show_inventory())


# ── Admin: Update Fuel Prices ──────────────────────────────────

@app.route("/admin/update_prices", methods=["POST"])
def admin_update_prices():
    if not _require_admin():
        return redirect(url_for("admin_login"))

    conn = get_db()
    try:
        now = datetime.now().isoformat()

        for key in ["petrol_normal", "petrol_performance", "diesel"]:
            price_str = request.form.get(key, "")
            if price_str:
                try:
                    price = round(float(price_str), 2)
                    if price > 0:
                        conn.execute(
                            "UPDATE fuel_prices SET price_per_litre=?, updated_at=? WHERE fuel_key=?",
                            (price, now, key)
                        )
                except ValueError:
                    pass

        conn.commit()
    finally:
        conn.close()

    # Reload prices into memory
    from config import _load_fuel_prices
    _load_fuel_prices()

    flash("Fuel prices updated successfully!", "success")
    return redirect(url_for("admin"))


# ── Admin: Update Station Settings ──────────────────────────────

@app.route("/admin/update_settings", methods=["POST"])
def admin_update_settings():
    if not _require_admin():
        return redirect(url_for("admin_login"))

    conn = get_db()
    try:
        total_pumps_str = request.form.get("total_pumps", "")
        if total_pumps_str.isdigit():
            total_pumps = int(total_pumps_str)
            if total_pumps > 0:
                conn.execute(
                    "UPDATE settings SET value=? WHERE key='total_pumps'",
                    (str(total_pumps),)
                )
                conn.commit()
                flash(f"Total pumps updated to {total_pumps} successfully!", "success")
            else:
                flash("Total pumps must be at least 1.", "error")
    finally:
        conn.close()

    return redirect(url_for("admin"))


# ── Admin: Toggle Inventory Visibility ────────────────────────

@app.route("/admin/toggle_inventory_visibility", methods=["POST"])
def admin_toggle_inventory_visibility():
    if not _require_admin():
        return redirect(url_for("admin_login"))

    conn = get_db()
    try:
        current = conn.execute("SELECT value FROM settings WHERE key='show_inventory_to_users'").fetchone()
        new_val = "0" if (current and current["value"] == "1") else "1"
        conn.execute(
            "UPDATE settings SET value=? WHERE key='show_inventory_to_users'",
            (new_val,)
        )
        conn.commit()
    finally:
        conn.close()

    state = "ON" if new_val == "1" else "OFF"
    flash(f"Fuel inventory visibility for users is now {state}.", "success")
    return redirect(url_for("admin"))


# ── Admin: Register Operator ────────────────────────────

@app.route("/admin/register_operator", methods=["POST"])
def admin_register_operator():
    if not _require_admin():
        return redirect(url_for("admin_login"))

    full_name = sanitize(request.form.get("full_name", ""))
    username = sanitize(request.form.get("username", ""))
    password = request.form.get("password", "")
    pump_str = request.form.get("assigned_pump", "")

    if not full_name or not username or not password or not pump_str:
        flash("All fields are required.", "error")
        return redirect(url_for("admin"))

    if len(username) < 3 or len(username) > 50:
        flash("Username must be 3–50 characters.", "error")
        return redirect(url_for("admin"))

    if len(password) < 6:
        flash("Password must be at least 6 characters.", "error")
        return redirect(url_for("admin"))

    try:
        assigned_pump = int(pump_str)
    except ValueError:
        flash("Invalid pump number.", "error")
        return redirect(url_for("admin"))

    if assigned_pump < 1 or assigned_pump > get_total_pumps():
        flash("Invalid pump number.", "error")
        return redirect(url_for("admin"))

    conn = get_db()
    try:
        # Check username uniqueness
        existing = conn.execute("SELECT id FROM operators WHERE username=?", (username,)).fetchone()
        if existing:
            flash("Username already taken!", "error")
            return redirect(url_for("admin"))

        # Check pump availability
        pump_taken = conn.execute("SELECT id FROM operators WHERE assigned_pump=?", (assigned_pump,)).fetchone()
        if pump_taken:
            flash(f"Pump {assigned_pump} is already assigned to another operator.", "error")
            return redirect(url_for("admin"))

        hashed_pw = generate_password_hash(password)
        conn.execute(
            "INSERT INTO operators (username, password, full_name, assigned_pump, created_at) VALUES (?,?,?,?,?)",
            (username, hashed_pw, full_name, assigned_pump, datetime.now().isoformat())
        )
        conn.commit()
    finally:
        conn.close()

    flash(f"Operator '{full_name}' registered and assigned to Pump {assigned_pump}.", "success")
    return redirect(url_for("admin"))


# ── Admin: Delete Operator ──────────────────────────────

@app.route("/admin/delete_operator/<int:operator_id>", methods=["POST"])
def admin_delete_operator(operator_id):
    if not _require_admin():
        return redirect(url_for("admin_login"))

    conn = get_db()
    try:
        op = conn.execute("SELECT full_name FROM operators WHERE id=?", (operator_id,)).fetchone()
        if not op:
            flash("Operator not found.", "error")
            return redirect(url_for("admin"))

        conn.execute("DELETE FROM operators WHERE id=?", (operator_id,))
        conn.commit()
    finally:
        conn.close()

    flash(f"Operator '{op['full_name']}' removed successfully.", "success")
    return redirect(url_for("admin"))


# ── Admin: Order Fuel ─────────────────────────────────

@app.route("/admin/order_fuel", methods=["POST"])
def admin_order_fuel():
    if not _require_admin():
        return redirect(url_for("admin_login"))

    fuel_type = request.form.get("fuel_type", "")
    qty_str = request.form.get("quantity", "")

    if fuel_type not in ("petrol", "diesel"):
        flash("Invalid fuel type.", "error")
        return redirect(url_for("admin"))

    try:
        quantity = float(qty_str)
    except ValueError:
        flash("Invalid quantity.", "error")
        return redirect(url_for("admin"))

    if quantity <= 0:
        flash("Quantity must be greater than zero.", "error")
        return redirect(url_for("admin"))

    conn = get_db()
    try:
        conn.execute(
            "INSERT INTO fuel_orders (fuel_type, quantity, order_status, ordered_at) VALUES (?,?,?,?)",
            (fuel_type, quantity, "pending", datetime.now().isoformat())
        )
        conn.commit()
    finally:
        conn.close()

    flash(f"Fuel order placed: {quantity:.0f}L of {fuel_type.capitalize()}.", "success")
    return redirect(url_for("admin"))


# ── Admin: Deliver Fuel Order ─────────────────────────

@app.route("/admin/deliver_order/<int:order_id>", methods=["POST"])
def admin_deliver_order(order_id):
    if not _require_admin():
        return redirect(url_for("admin_login"))

    now = datetime.now().isoformat()
    conn = get_db()
    try:
        order = conn.execute("SELECT * FROM fuel_orders WHERE id=? AND order_status='pending'", (order_id,)).fetchone()
        if not order:
            flash("Order not found or already delivered.", "error")
            return redirect(url_for("admin"))

        # Add fuel to inventory
        inv = conn.execute("SELECT * FROM fuel_inventory WHERE fuel_type=?", (order["fuel_type"],)).fetchone()
        if inv:
            new_stock = min(inv["current_stock"] + order["quantity"], inv["max_capacity"])
            conn.execute(
                "UPDATE fuel_inventory SET current_stock=?, updated_at=? WHERE fuel_type=?",
                (new_stock, now, order["fuel_type"])
            )
        else:
            conn.execute(
                "INSERT INTO fuel_inventory (fuel_type, current_stock, max_capacity, updated_at) VALUES (?,?,?,?)",
                (order["fuel_type"], order["quantity"], 10000, now)
            )

        # Mark order as delivered
        conn.execute(
            "UPDATE fuel_orders SET order_status='delivered', delivered_at=? WHERE id=?",
            (now, order_id)
        )
        conn.commit()
    finally:
        conn.close()

    flash(f"Order #{order_id} delivered! {order['quantity']:.0f}L of {order['fuel_type'].capitalize()} added to inventory.", "success")
    return redirect(url_for("admin"))


# ── Admin: CSV Export ──────────────────────────────────────────

@app.route("/admin/export/csv")
def admin_export_csv():
    if not _require_admin():
        return redirect(url_for("admin_login"))

    export_type = request.args.get("type", "fuel")

    conn = get_db()
    try:
        output = io.StringIO()
        writer = csv.writer(output)

        if export_type == "recharges":
            writer.writerow(["ID", "Vehicle ID", "Driver Name", "Amount", "Date"])
            rows = conn.execute("SELECT * FROM recharges ORDER BY id DESC").fetchall()
            for r in rows:
                writer.writerow([r["id"], r["vehicle_id"], r["driver_name"], r["amount"], r["created_at"]])
            filename = "recharges_export.csv"
        else:
            writer.writerow(["ID", "Vehicle ID", "Driver", "Pump", "Fuel Type", "Variant", "Liters", "Amount", "Status", "Payment", "Created", "Updated"])
            rows = conn.execute("""
                SELECT fuel_requests.*, vehicles.driver_name
                FROM fuel_requests
                JOIN vehicles ON fuel_requests.vehicle_id = vehicles.vehicle_id
                ORDER BY fuel_requests.id DESC
            """).fetchall()
            for r in rows:
                writer.writerow([r["id"], r["vehicle_id"], r["driver_name"], r["pump_number"],
                                 r["fuel_type"], r["fuel_variant"], r["liters"], r["amount"],
                                 r["status"], r["payment_source"], r["created_at"], r["updated_at"]])
            filename = "fuel_transactions_export.csv"
    finally:
        conn.close()

    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"}
    )


# ── Admin: Reset Vehicle Password ──────────────────────────────

@app.route("/admin/reset_password", methods=["POST"])
def admin_reset_password():
    if not _require_admin():
        return redirect(url_for("admin_login"))

    vehicle_id = request.form.get("vehicle_id", "").strip().upper()
    new_password = request.form.get("new_password", "")

    if not vehicle_id or not new_password:
        flash("Vehicle ID and new password are required.", "error")
        return redirect(url_for("admin"))

    if len(new_password) < 6:
        flash("Password must be at least 6 characters.", "error")
        return redirect(url_for("admin"))

    conn = get_db()
    try:
        vehicle = conn.execute("SELECT * FROM vehicles WHERE vehicle_id=?", (vehicle_id,)).fetchone()

        if not vehicle:
            flash(f"Vehicle '{vehicle_id}' not found.", "error")
            return redirect(url_for("admin"))

        hashed = generate_password_hash(new_password)
        conn.execute("UPDATE vehicles SET password=? WHERE vehicle_id=?", (hashed, vehicle_id))
        conn.commit()
    finally:
        conn.close()

    log_notification(vehicle_id, vehicle["driver_name"], "password_reset",
                      f"Password reset by admin for {vehicle_id}")

    flash(f"Password reset for {vehicle_id} successfully.", "success")
    return redirect(url_for("admin"))


# ── Admin JSON API ─────────────────────────────────────────────

@app.route("/api/admin/stats")
def api_admin_stats():
    if not _require_admin():
        return jsonify({"error": "unauthorized"}), 401

    conn = get_db()
    try:
        fuel_stats = conn.execute("""
            SELECT
                COALESCE(SUM(liters), 0) as total_liters,
                COALESCE(SUM(amount), 0) as total_fuel_revenue,
                COUNT(*) as completed_count
            FROM fuel_requests WHERE status='completed'
        """).fetchone()

        recharge_stats = conn.execute("""
            SELECT
                COALESCE(SUM(amount), 0) as total_recharge_amount,
                COUNT(*) as recharge_count
            FROM recharges
        """).fetchone()

        request_counts = conn.execute("""
            SELECT
                COUNT(*) as total,
                SUM(CASE WHEN status='completed' THEN 1 ELSE 0 END) as completed,
                SUM(CASE WHEN status='pending' THEN 1 ELSE 0 END) as pending,
                SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END) as failed,
                SUM(CASE WHEN status IN ('cancelled','rejected','expired') THEN 1 ELSE 0 END) as cancelled
            FROM fuel_requests
        """).fetchone()
    finally:
        conn.close()

    return jsonify({
        "fuel": dict(fuel_stats),
        "recharges": dict(recharge_stats),
        "counts": dict(request_counts)
    })


# ── WebSocket Events ───────────────────────────────────────────

@socketio.on("connect", namespace="/provider")
def provider_connect():
    if session.get("role") in ("operator", "admin"):
        emit("connected", {"msg": "Connected to provider updates"})


@socketio.on("connect", namespace="/vehicle")
def vehicle_connect():
    emit("connected", {"msg": "Vehicle listener connected on provider server"})


if __name__ == "__main__":
    init_db()
    print("=" * 50)
    print("  PROVIDER PORTAL — http://localhost:5001")
    print("  🔒 Password hashing + WebSocket real-time")
    print("=" * 50)
    socketio.run(app, host="0.0.0.0", port=5001, debug=True, allow_unsafe_werkzeug=True)
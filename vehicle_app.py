from flask import Flask, render_template, request, redirect, url_for, session, flash, jsonify
from flask_socketio import SocketIO, emit
from werkzeug.security import generate_password_hash, check_password_hash
from datetime import datetime, timedelta
from dotenv import load_dotenv
import os
import re
from config import FUEL_PRICES, get_total_pumps, get_db, init_db, REQUEST_TIMEOUT_MINUTES, MAX_LOGIN_ATTEMPTS, LOCKOUT_MINUTES, get_show_inventory
from flask_wtf.csrf import CSRFProtect
from flask_talisman import Talisman
from utils import sanitize, log_notification, generate_qr_base64, expire_old_requests, get_fuel_prices, check_rate_limit, clear_rate_limit, verify_notify_secret

# Load .env
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

import requests as http_requests

app = Flask(__name__, template_folder="templates/vehicle")
csrf = CSRFProtect(app)

# ── Valid Indian State / UT RTO Codes ──────────────────────────
VALID_STATE_CODES = {
    "AN", "AP", "AR", "AS", "BR", "CG", "CH", "DD", "DL", "GA", "GJ", "HP", "HR",
    "JH", "JK", "KA", "KL", "LA", "LD", "MH", "ML", "MN", "MP", "MZ", "NL", "OD",
    "PB", "PY", "RJ", "SK", "TN", "TR", "TS", "UK", "UP", "WB",
}

# ── Security Configuration ─────────────────────────────────────
app.secret_key = os.environ.get("VEHICLE_SECRET_KEY", "vehicle_secret_key_2026_!@#")
NOTIFY_SECRET = os.environ.get("NOTIFY_SECRET", "notify_shared_secret_2026")

app.config.update(
    SESSION_COOKIE_NAME="vehicle_session",
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=timedelta(hours=2),
)

# ── Security Headers ──────────────────────────────────────────
Talisman(app,
         force_https=False,  # set True in production
         content_security_policy=None,  # customise for production
         session_cookie_secure=False)  # set True when using HTTPS

socketio = SocketIO(app, cors_allowed_origins=["http://localhost:5000", "http://localhost:5001"], async_mode="threading")

# ── Rate Limiting (in-memory) ──────────────────────────────────
_login_attempts = {}  # {ip: [(timestamp, ...)] }


# ── Helpers ────────────────────────────────────────────────────

# Track last expiry run to avoid running on every request
_last_expiry_check = {"time": None}

@app.before_request
def enforce_session_security():
    session.permanent = True
    # Only expire old requests every 60 seconds instead of every request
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


# ── Registration ───────────────────────────────────────────────

@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        vehicle_id = request.form.get("vehicle_id", "").strip().upper()
        driver_name = sanitize(request.form.get("driver_name", ""))
        phone = request.form.get("phone", "").strip()
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")
        pin = request.form.get("pin", "").strip()
        wallet_str = request.form.get("wallet", "0")

        # ── Validations ──
        if not vehicle_id or not driver_name or not password:
            flash("Vehicle number, driver name and password are required.", "error")
            return redirect(url_for("register"))

        # Strict Indian plate format: XX00X(X)(X)0000
        indian_plate_regex = r'^[A-Z]{2}[0-9]{2}[A-Z]{1,3}[0-9]{4}$'
        if not re.match(indian_plate_regex, vehicle_id):
            flash("Invalid vehicle number. Use Indian plate format: e.g. MH12AB1234, DL01C1234, TS09ABC1234", "error")
            return redirect(url_for("register"))

        state_code = vehicle_id[:2]
        if state_code not in VALID_STATE_CODES:
            flash(f"Invalid state code '{state_code}'. Must start with a valid Indian state code.", "error")
            return redirect(url_for("register"))

        if len(password) < 6:
            flash("Password must be at least 6 characters.", "error")
            return redirect(url_for("register"))

        if password != confirm_password:
            flash("Passwords do not match.", "error")
            return redirect(url_for("register"))

        if pin and (not pin.isdigit() or len(pin) != 4):
            flash("PIN must be exactly 4 digits.", "error")
            return redirect(url_for("register"))

        if phone and (not phone.isdigit() or len(phone) != 10):
            flash("Phone number must be exactly 10 digits.", "error")
            return redirect(url_for("register"))

        try:
            wallet = max(0, float(wallet_str))
        except ValueError:
            flash("Wallet must be a valid number.", "error")
            return redirect(url_for("register"))

        conn = get_db()
        try:
            existing = conn.execute("SELECT id FROM vehicles WHERE vehicle_id=?", (vehicle_id,)).fetchone()

            if existing:
                flash("Vehicle already registered!", "error")
                return redirect(url_for("register"))

            hashed_pw = generate_password_hash(password)
            hashed_pin = generate_password_hash(pin) if pin else ""

            conn.execute(
                "INSERT INTO vehicles (vehicle_id, driver_name, phone, password, pin, wallet_balance, created_at) VALUES (?,?,?,?,?,?,?)",
                (vehicle_id, driver_name, phone, hashed_pw, hashed_pin, round(wallet, 2), datetime.now().isoformat())
            )
            conn.commit()
        finally:
            conn.close()

        log_notification(vehicle_id, driver_name, "registration",
                          f"Vehicle {vehicle_id} registered successfully.")

        flash("Registration successful! Please login.", "success")
        return redirect(url_for("login"))

    return render_template("register.html")


# ── Login ──────────────────────────────────────────────────────

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        # Rate limiting
        client_ip = request.remote_addr or "unknown"
        if not check_rate_limit(_login_attempts, client_ip, MAX_LOGIN_ATTEMPTS, LOCKOUT_MINUTES * 60):
            flash(f"Too many login attempts. Please wait {LOCKOUT_MINUTES} minutes.", "error")
            return redirect(url_for("login"))

        vehicle_id = request.form.get("vehicle_id", "").strip().upper()
        password = request.form.get("password", "")

        if not vehicle_id:
            flash("Please enter a vehicle number.", "error")
            return redirect(url_for("login"))

        conn = get_db()
        try:
            vehicle = conn.execute("SELECT * FROM vehicles WHERE vehicle_id=?", (vehicle_id,)).fetchone()
        finally:
            conn.close()

        if not vehicle:
            flash("Vehicle not found. Please register first.", "error")
            return redirect(url_for("login"))

        if vehicle["password"]:
            if not password:
                flash("Please enter your password.", "error")
                return redirect(url_for("login"))
            if not check_password_hash(vehicle["password"], password):
                flash("Invalid password.", "error")
                return redirect(url_for("login"))

        session["role"] = "vehicle"
        session["vehicle_id"] = vehicle_id
        session["driver_name"] = vehicle["driver_name"]
        
        clear_rate_limit(_login_attempts, client_ip)
        
        return redirect(url_for("dashboard"))

    return render_template("login.html")


# ── Dashboard ──────────────────────────────────────────────────

@app.route("/dashboard", methods=["GET", "POST"])
def dashboard():
    if session.get("role") != "vehicle":
        return redirect(url_for("login"))

    vehicle_id = session["vehicle_id"]
    conn = get_db()
    fuel_prices = get_fuel_prices()

    try:
        vehicle = conn.execute("SELECT * FROM vehicles WHERE vehicle_id=?", (vehicle_id,)).fetchone()
        if not vehicle:
            session.clear()
            flash("Vehicle not found.", "error")
            return redirect(url_for("login"))

        qr_data = None  # QR code for insufficient balance

        # Get active operator pumps (only pumps with online operators)
        active_pumps = conn.execute("""
            SELECT assigned_pump, full_name FROM operators
            WHERE is_online = 1 AND assigned_pump IS NOT NULL
            ORDER BY assigned_pump
        """).fetchall()

        # Get fuel inventory
        fuel_inventory = {}
        for row in conn.execute("SELECT fuel_type, current_stock FROM fuel_inventory").fetchall():
            fuel_inventory[row["fuel_type"]] = row["current_stock"]

        if request.method == "POST":
            try:
                pump = int(request.form.get("pump", 0))
                fuel_type = request.form.get("fuel_type", "petrol")
                variant = request.form.get("variant", "normal")
                mode = request.form.get("mode", "liters")
                value = float(request.form.get("value", 0))
                entered_pin = request.form.get("pin", "").strip()
            except (ValueError, TypeError):
                flash("Invalid input values.", "error")
                return redirect(url_for("dashboard"))

            # Validate pump has an active operator
            valid_pumps = [p["assigned_pump"] for p in active_pumps]
            if pump not in valid_pumps:
                flash("Selected pump is not available. Please choose a pump with an active operator.", "error")
                return redirect(url_for("dashboard"))

            if value <= 0:
                flash("Value must be greater than zero.", "error")
                return redirect(url_for("dashboard"))

            if fuel_type not in ("petrol", "diesel"):
                flash("Invalid fuel type.", "error")
                return redirect(url_for("dashboard"))

            if variant not in ("normal", "performance"):
                flash("Invalid fuel variant.", "error")
                return redirect(url_for("dashboard"))

            # PIN verification
            if vehicle["pin"]:
                if not entered_pin:
                    flash("Please enter your 4-digit transaction PIN.", "error")
                    return redirect(url_for("dashboard"))
                if not check_password_hash(vehicle["pin"], entered_pin):
                    flash("Invalid transaction PIN.", "error")
                    return redirect(url_for("dashboard"))

            key = f"{fuel_type}_{variant}" if fuel_type == "petrol" else "diesel"
            price = fuel_prices.get(key, FUEL_PRICES.get(key, 0))

            if mode == "liters":
                liters = value
                amount = liters * price
            else:
                amount = value
                liters = amount / price

            # Check fuel stock availability
            available_stock = fuel_inventory.get(fuel_type, 0)
            if liters > available_stock:
                flash(f"Insufficient fuel stock. Only {available_stock:.1f}L of {fuel_type} available.", "error")
                return redirect(url_for("dashboard"))

            # Check sufficient balance
            if vehicle["wallet_balance"] < round(amount, 2):
                deficit = round(amount - vehicle["wallet_balance"], 2)
                # Generate QR for UPI payment
                upi_str = f"upi://pay?pa=fuelpay@upi&pn=FuelPay&am={deficit}&cu=INR&tn=Wallet+Recharge+{vehicle_id}"
                qr_data = generate_qr_base64(upi_str)
                flash(f"Insufficient wallet balance. Need ₹{amount:.2f} but have ₹{vehicle['wallet_balance']:.2f}. Deficit: ₹{deficit:.2f}", "error")
            else:
                now = datetime.now().isoformat()
                conn.execute("""
                    INSERT INTO fuel_requests
                    (vehicle_id, pump_number, fuel_type, fuel_variant, input_mode,
                     liters, amount, status, payment_source, created_at, updated_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?)
                """, (
                    vehicle_id, pump, fuel_type, variant, mode,
                    round(liters, 2), round(amount, 2), "pending", None, now, now
                ))
                conn.commit()

                flash("Fuel request submitted successfully!", "success")

                log_notification(vehicle_id, vehicle["driver_name"], "fuel_request",
                                  f"Fuel request: {round(liters, 2)}L {fuel_type} ({variant}) at Pump {pump} — ₹{round(amount, 2)}")

                # Notify provider portal via HTTP
                try:
                    http_requests.post("http://localhost:5001/api/notify", json={
                        "event": "new_request",
                        "vehicle_id": vehicle_id,
                        "driver_name": vehicle["driver_name"],
                        "pump": pump,
                        "fuel_type": fuel_type,
                        "variant": variant,
                        "liters": round(liters, 2),
                        "amount": round(amount, 2),
                        "time": now
                    }, headers={"X-Notify-Secret": NOTIFY_SECRET}, timeout=2)
                except Exception:
                    pass

                return redirect(url_for("dashboard"))

        # Refresh vehicle data
        vehicle = conn.execute("SELECT * FROM vehicles WHERE vehicle_id=?", (vehicle_id,)).fetchone()

        # Refresh active pumps after POST
        active_pumps = conn.execute("""
            SELECT assigned_pump, full_name FROM operators
            WHERE is_online = 1 AND assigned_pump IS NOT NULL
            ORDER BY assigned_pump
        """).fetchall()

        # Refresh fuel inventory
        fuel_inventory = {}
        for row in conn.execute("SELECT fuel_type, current_stock FROM fuel_inventory").fetchall():
            fuel_inventory[row["fuel_type"]] = row["current_stock"]

        recent_requests = conn.execute("""
            SELECT * FROM fuel_requests
            WHERE vehicle_id=?
            ORDER BY id DESC LIMIT 5
        """, (vehicle_id,)).fetchall()

        request_data = recent_requests[0] if recent_requests else None
    finally:
        conn.close()

    show_inventory = get_show_inventory()

    return render_template(
        "dashboard.html",
        vehicle=vehicle,
        request_data=request_data,
        recent_requests=recent_requests,
        active_pumps=active_pumps,
        fuel_inventory=fuel_inventory if show_inventory else {},
        fuel_prices=fuel_prices,
        has_pin=bool(vehicle["pin"]),
        qr_data=qr_data,
        show_inventory=show_inventory
    )



# ── Cancel Fuel Request ───────────────────────────────────────

@app.route("/cancel_request/<int:request_id>", methods=["POST"])
def cancel_request(request_id):
    if session.get("role") != "vehicle":
        return redirect(url_for("login"))

    vehicle_id = session["vehicle_id"]
    conn = get_db()

    try:
        req = conn.execute(
            "SELECT * FROM fuel_requests WHERE id=? AND vehicle_id=?",
            (request_id, vehicle_id)
        ).fetchone()

        if not req:
            flash("Request not found.", "error")
            return redirect(url_for("dashboard"))

        if req["status"] != "pending":
            flash("Only pending requests can be cancelled.", "error")
            return redirect(url_for("dashboard"))

        now = datetime.now().isoformat()
        conn.execute(
            "UPDATE fuel_requests SET status='cancelled', updated_at=? WHERE id=?",
            (now, request_id)
        )
        conn.commit()
    finally:
        conn.close()

    try:
        http_requests.post("http://localhost:5001/api/notify", json={
            "event": "request_cancelled",
            "request_id": request_id,
            "vehicle_id": vehicle_id,
            "pump": req["pump_number"],
            "time": now
        }, headers={"X-Notify-Secret": NOTIFY_SECRET}, timeout=2)
    except Exception:
        pass

    flash("Fuel request cancelled successfully.", "success")
    return redirect(url_for("dashboard"))


# ── Wallet Recharge ────────────────────────────────────────────

@app.route("/recharge", methods=["GET", "POST"])
def recharge():
    if session.get("role") != "vehicle":
        return redirect(url_for("login"))

    vehicle_id = session["vehicle_id"]
    conn = get_db()

    try:
        vehicle = conn.execute("SELECT * FROM vehicles WHERE vehicle_id=?", (vehicle_id,)).fetchone()
        if not vehicle:
            session.clear()
            flash("Vehicle not found.", "error")
            return redirect(url_for("login"))

        if request.method == "POST":
            try:
                amount = float(request.form.get("amount", 0))
            except (ValueError, TypeError):
                flash("Please enter a valid amount.", "error")
                return redirect(url_for("recharge"))

            if amount <= 0:
                flash("Recharge amount must be greater than zero.", "error")
                return redirect(url_for("recharge"))

            if amount > 50000:
                flash("Maximum recharge is ₹50,000 at a time.", "error")
                return redirect(url_for("recharge"))

            new_balance = vehicle["wallet_balance"] + amount
            conn.execute("UPDATE vehicles SET wallet_balance=? WHERE vehicle_id=?",
                         (round(new_balance, 2), vehicle_id))

            conn.execute(
                "INSERT INTO recharges (vehicle_id, driver_name, amount, created_at) VALUES (?,?,?,?)",
                (vehicle_id, vehicle["driver_name"], round(amount, 2), datetime.now().isoformat())
            )
            conn.commit()

            log_notification(vehicle_id, vehicle["driver_name"], "recharge",
                              f"Wallet recharged with ₹{amount:.2f}. New balance: ₹{new_balance:.2f}")

            flash(f"₹{amount:.2f} recharged successfully! New balance: ₹{new_balance:.2f}", "success")
            return redirect(url_for("recharge"))

        recharge_history = conn.execute("""
            SELECT * FROM recharges WHERE vehicle_id=?
            ORDER BY id DESC LIMIT 10
        """, (vehicle_id,)).fetchall()
    finally:
        conn.close()

    return render_template("recharge.html", vehicle=vehicle, recharge_history=recharge_history)


# ── Transaction History ────────────────────────────────────────

@app.route("/history")
def history():
    if session.get("role") != "vehicle":
        return redirect(url_for("login"))

    vehicle_id = session["vehicle_id"]
    status_filter = request.args.get("status", "all")

    conn = get_db()
    try:
        vehicle = conn.execute("SELECT * FROM vehicles WHERE vehicle_id=?", (vehicle_id,)).fetchone()

        query = "SELECT * FROM fuel_requests WHERE vehicle_id=?"
        params = [vehicle_id]

        if status_filter != "all":
            query += " AND status=?"
            params.append(status_filter)

        query += " ORDER BY id DESC"
        transactions = conn.execute(query, params).fetchall()

        stats = conn.execute("""
            SELECT
                COUNT(*) as total,
                COALESCE(SUM(CASE WHEN status='completed' THEN 1 ELSE 0 END), 0) as completed,
                COALESCE(SUM(CASE WHEN status='completed' THEN amount ELSE 0 END), 0) as total_spent,
                COALESCE(SUM(CASE WHEN status='completed' THEN liters ELSE 0 END), 0) as total_liters
            FROM fuel_requests WHERE vehicle_id=?
        """, (vehicle_id,)).fetchone()
    finally:
        conn.close()

    return render_template("history.html",
                           vehicle=vehicle,
                           transactions=transactions,
                           stats=stats,
                           current_filter=status_filter)


# ── Receipt ────────────────────────────────────────────────────

@app.route("/receipt/<int:request_id>")
def receipt(request_id):
    if session.get("role") != "vehicle":
        return redirect(url_for("login"))

    vehicle_id = session["vehicle_id"]
    conn = get_db()
    fuel_prices = get_fuel_prices()

    try:
        req = conn.execute(
            "SELECT * FROM fuel_requests WHERE id=? AND vehicle_id=?",
            (request_id, vehicle_id)
        ).fetchone()

        if not req:
            flash("Receipt not found.", "error")
            return redirect(url_for("history"))

        # Only allow receipts for completed transactions
        if req["status"] != "completed":
            flash("Receipt is only available for completed transactions.", "error")
            return redirect(url_for("history"))

        vehicle = conn.execute("SELECT * FROM vehicles WHERE vehicle_id=?", (vehicle_id,)).fetchone()
    finally:
        conn.close()

    key = f"{req['fuel_type']}_{req['fuel_variant']}" if req["fuel_type"] == "petrol" else "diesel"
    price_per_litre = fuel_prices.get(key, 0)

    return render_template("receipt.html",
                           req=req,
                           vehicle=vehicle,
                           price_per_litre=price_per_litre)


# ── JSON APIs ──────────────────────────────────────────────────

@app.route("/api/status")
def api_status():
    if session.get("role") != "vehicle":
        return jsonify({"error": "unauthorized"}), 401

    vehicle_id = session["vehicle_id"]
    conn = get_db()

    try:
        vehicle = conn.execute("SELECT wallet_balance FROM vehicles WHERE vehicle_id=?", (vehicle_id,)).fetchone()

        latest = conn.execute("""
            SELECT id, status, amount, liters, fuel_type, fuel_variant, pump_number, payment_source, updated_at
            FROM fuel_requests WHERE vehicle_id=?
            ORDER BY id DESC LIMIT 1
        """, (vehicle_id,)).fetchone()
    finally:
        conn.close()

    return jsonify({
        "wallet_balance": vehicle["wallet_balance"] if vehicle else 0,
        "latest_request": dict(latest) if latest else None
    })


@app.route("/api/history")
def api_history():
    if session.get("role") != "vehicle":
        return jsonify({"error": "unauthorized"}), 401

    vehicle_id = session["vehicle_id"]
    page = request.args.get("page", 1, type=int)
    per_page = 10

    conn = get_db()
    try:
        rows = conn.execute("""
            SELECT * FROM fuel_requests WHERE vehicle_id=?
            ORDER BY id DESC LIMIT ? OFFSET ?
        """, (vehicle_id, per_page, (page - 1) * per_page)).fetchall()
    finally:
        conn.close()

    return jsonify([dict(r) for r in rows])


# ── Receive notifications from provider app ────────────────────

@app.route("/api/notify", methods=["POST"])
@csrf.exempt
def api_notify():
    """Receive cross-app notifications from the provider portal."""
    if not verify_notify_secret(request, NOTIFY_SECRET):
        return jsonify({"error": "forbidden"}), 403

    data = request.get_json(silent=True)
    if not data:
        return jsonify({"error": "invalid"}), 400

    event = data.get("event", "status_update")
    socketio.emit(event, data, namespace="/vehicle")
    return jsonify({"ok": True})


# ── WebSocket Events ───────────────────────────────────────────

@socketio.on("connect", namespace="/vehicle")
def vehicle_connect():
    if session.get("role") == "vehicle":
        emit("connected", {"msg": "Connected to vehicle updates"})


@socketio.on("check_status", namespace="/vehicle")
def check_status():
    if session.get("role") != "vehicle":
        return

    vehicle_id = session["vehicle_id"]
    conn = get_db()
    try:
        vehicle = conn.execute("SELECT wallet_balance FROM vehicles WHERE vehicle_id=?", (vehicle_id,)).fetchone()
        latest = conn.execute("""
            SELECT id, status, amount, pump_number, payment_source
            FROM fuel_requests WHERE vehicle_id=?
            ORDER BY id DESC LIMIT 1
        """, (vehicle_id,)).fetchone()
    finally:
        conn.close()

    emit("status_update", {
        "wallet_balance": vehicle["wallet_balance"] if vehicle else 0,
        "latest": dict(latest) if latest else None
    })


if __name__ == "__main__":
    init_db()
    print("=" * 50)
    print("  VEHICLE PORTAL — http://localhost:5000")
    print("  🔒 Passwords + PIN + WebSocket real-time")
    print("=" * 50)
    socketio.run(app, host="0.0.0.0", port=5000, debug=True, allow_unsafe_werkzeug=True)

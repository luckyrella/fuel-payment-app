"""Vehicle Portal — Flask + SocketIO web app backed by PostgreSQL (SQLite dev fallback)."""
from datetime import datetime, timedelta
import logging
import os
import re
import uuid

from flask import Flask, flash, jsonify, redirect, render_template, request, session, url_for
from flask_socketio import SocketIO, emit
from flask_talisman import Talisman
from flask_wtf.csrf import CSRFProtect
import requests as http_requests
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

from config import (
    CORS_ALLOWED_ORIGINS,
    FORCE_HTTPS,
    FUEL_PRICES,
    IS_PRODUCTION,
    LOCKOUT_MINUTES,
    MAX_LOGIN_ATTEMPTS,
    MAX_RECHARGE_AMOUNT,
    NOTIFY_SECRET,
    PAYMENT_PROVIDER,
    PROVIDER_APP_URL,
    RAZORPAY_KEY_ID,
    SANDBOX_PAYMENT_SECRET,
    SESSION_COOKIE_SECURE,
    TRUST_PROXY,
    VEHICLE_SECRET_KEY,
    check_db_health,
    get_db,
    get_show_inventory,
    init_db,
    validate_production_config,
)
from payment_service import (
    PaymentGatewayError,
    SignatureVerificationError,
    complete_payment_order,
    compute_checkout_signature,
    create_payment_order,
    fail_payment_order,
    get_payment_order,
    verify_webhook_signature,
)
from utils import (
    check_rate_limit,
    clear_rate_limit,
    expire_old_requests,
    generate_qr_base64,
    get_fuel_prices,
    normalize_json,
    sanitize,
    verify_notify_secret,
)
from wallet_service import (
    DuplicateResourceError,
    InsufficientBalanceError,
    InsufficientStockError,
    InvalidStateError,
    ResourceNotFoundError,
    ValidationError,
    cancel_fuel_request,
    create_fuel_request,
    recharge_wallet,
    register_vehicle,
)

logger = logging.getLogger("fuelpay.vehicle")

validate_production_config("vehicle")

app = Flask(__name__, template_folder="templates/vehicle")
if TRUST_PROXY:
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

csrf = CSRFProtect(app)

# ── Valid Indian State / UT RTO Codes ──────────────────────────
VALID_STATE_CODES = {
    "AN", "AP", "AR", "AS", "BR", "CG", "CH", "DD", "DL", "GA", "GJ", "HP", "HR",
    "JH", "JK", "KA", "KL", "LA", "LD", "MH", "ML", "MN", "MP", "MZ", "NL", "OD",
    "PB", "PY", "RJ", "SK", "TN", "TR", "TS", "UK", "UP", "WB",
}

# ── Security Configuration ─────────────────────────────────────
app.secret_key = VEHICLE_SECRET_KEY

app.config.update(
    SESSION_COOKIE_NAME="vehicle_session",
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=SESSION_COOKIE_SECURE,
    PERMANENT_SESSION_LIFETIME=timedelta(hours=2),
)

Talisman(
    app,
    force_https=FORCE_HTTPS,
    content_security_policy=None,
    session_cookie_secure=SESSION_COOKIE_SECURE,
)

socketio = SocketIO(app, cors_allowed_origins=CORS_ALLOWED_ORIGINS, async_mode="threading")

# ── Rate Limiting (in-memory, thread-safe) ─────────────────────
_login_attempts = {}
_last_expiry_check = {"time": None}


def _notify_provider(payload: dict) -> None:
    try:
        http_requests.post(
            f"{PROVIDER_APP_URL}/api/notify",
            json=payload,
            headers={"X-Notify-Secret": NOTIFY_SECRET},
            timeout=2,
        )
    except Exception as exc:
        logger.debug("Provider notification failed: %s", exc)


@app.before_request
def enforce_session_security():
    if request.endpoint in ("healthz", "readyz"):
        return
    session.permanent = True
    now = datetime.now()
    if _last_expiry_check["time"] is None or (now - _last_expiry_check["time"]).total_seconds() > 60:
        expire_old_requests()
        _last_expiry_check["time"] = now


# ── Health Probes ──────────────────────────────────────────────

@app.route("/healthz")
def healthz():
    return jsonify({"status": "ok", "service": "vehicle"}), 200


@app.route("/readyz")
def readyz():
    ok, info = check_db_health()
    code = 200 if ok else 503
    return jsonify({"status": "ready" if ok else "unavailable", "service": "vehicle", "db": info}), code


# ── Error Handlers ─────────────────────────────────────────────

@app.errorhandler(404)
def page_not_found(e):
    return render_template("errors.html", code=404, message="Page not found"), 404


@app.errorhandler(500)
def internal_error(e):
    logger.exception("Unhandled error in vehicle portal")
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

        if not vehicle_id or not driver_name or not password:
            flash("Vehicle number, driver name and password are required.", "error")
            return redirect(url_for("register"))

        indian_plate_regex = r"^[A-Z]{2}[0-9]{2}[A-Z]{1,3}[0-9]{4}$"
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
            wallet = max(0.0, float(wallet_str))
        except ValueError:
            flash("Wallet must be a valid number.", "error")
            return redirect(url_for("register"))

        hashed_pw = generate_password_hash(password)
        hashed_pin = generate_password_hash(pin) if pin else ""

        try:
            register_vehicle(
                vehicle_id=vehicle_id,
                driver_name=driver_name,
                phone=phone,
                hashed_password=hashed_pw,
                hashed_pin=hashed_pin,
                initial_wallet=wallet,
            )
        except DuplicateResourceError as exc:
            flash(str(exc), "error")
            return redirect(url_for("register"))
        except ValidationError as exc:
            flash(str(exc), "error")
            return redirect(url_for("register"))

        flash("Registration successful! Please login.", "success")
        return redirect(url_for("login"))

    return render_template("register.html")


# ── Login ──────────────────────────────────────────────────────

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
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
    fuel_prices = get_fuel_prices()
    qr_data = None

    if request.method == "POST":
        conn = get_db()
        try:
            vehicle = conn.execute("SELECT * FROM vehicles WHERE vehicle_id=?", (vehicle_id,)).fetchone()
            if not vehicle:
                session.clear()
                flash("Vehicle not found.", "error")
                return redirect(url_for("login"))
            active_pumps = conn.execute(
                """
                SELECT assigned_pump, full_name FROM operators
                WHERE is_online = 1 AND assigned_pump IS NOT NULL
                ORDER BY assigned_pump
                """
            ).fetchall()
        finally:
            conn.close()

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

        valid_pumps = [int(p["assigned_pump"]) for p in active_pumps]
        if pump not in valid_pumps:
            flash("Selected pump is not available. Please choose a pump with an active operator.", "error")
            return redirect(url_for("dashboard"))

        if vehicle["pin"]:
            if not entered_pin:
                flash("Please enter your 4-digit transaction PIN.", "error")
                return redirect(url_for("dashboard"))
            if not check_password_hash(vehicle["pin"], entered_pin):
                flash("Invalid transaction PIN.", "error")
                return redirect(url_for("dashboard"))

        key = f"{fuel_type}_{variant}" if fuel_type == "petrol" else "diesel"
        price = fuel_prices.get(key, FUEL_PRICES.get(key, 0))

        try:
            created = create_fuel_request(
                vehicle_id=vehicle_id,
                pump_number=pump,
                fuel_type=fuel_type,
                fuel_variant=variant,
                mode=mode,
                value=value,
                price_per_litre=price,
            )
        except InsufficientStockError as exc:
            flash(str(exc), "error")
            return redirect(url_for("dashboard"))
        except ValidationError as exc:
            flash(str(exc), "error")
            return redirect(url_for("dashboard"))
        except InsufficientBalanceError as exc:
            upi_str = f"upi://pay?pa=fuelpay@upi&pn=FuelPay&am={exc.deficit:.2f}&cu=INR&tn=Wallet+Recharge+{vehicle_id}"
            qr_data = generate_qr_base64(upi_str)
            flash(str(exc), "error")
        else:
            flash("Fuel request submitted successfully!", "success")
            _notify_provider({
                "event": "new_request",
                "request_id": created["id"],
                "vehicle_id": created["vehicle_id"],
                "driver_name": created["driver_name"],
                "pump": created["pump"],
                "fuel_type": created["fuel_type"],
                "variant": created["variant"],
                "liters": float(created["liters"]),
                "amount": float(created["amount"]),
                "time": created["time"],
            })
            return redirect(url_for("dashboard"))

    conn = get_db()
    try:
        vehicle = conn.execute("SELECT * FROM vehicles WHERE vehicle_id=?", (vehicle_id,)).fetchone()
        if not vehicle:
            session.clear()
            flash("Vehicle not found.", "error")
            return redirect(url_for("login"))

        active_pumps = conn.execute(
            """
            SELECT assigned_pump, full_name FROM operators
            WHERE is_online = 1 AND assigned_pump IS NOT NULL
            ORDER BY assigned_pump
            """
        ).fetchall()

        fuel_inventory = {
            row["fuel_type"]: float(row["current_stock"])
            for row in conn.execute("SELECT fuel_type, current_stock FROM fuel_inventory").fetchall()
        }

        recent_requests = conn.execute(
            "SELECT * FROM fuel_requests WHERE vehicle_id=? ORDER BY id DESC LIMIT 5",
            (vehicle_id,),
        ).fetchall()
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
        fuel_prices=normalize_json(fuel_prices),
        has_pin=bool(vehicle["pin"]),
        qr_data=qr_data,
        show_inventory=show_inventory,
    )


# ── Cancel Fuel Request ───────────────────────────────────────

@app.route("/cancel_request/<int:request_id>", methods=["POST"])
def cancel_request(request_id):
    if session.get("role") != "vehicle":
        return redirect(url_for("login"))

    vehicle_id = session["vehicle_id"]
    try:
        cancelled = cancel_fuel_request(request_id=request_id, vehicle_id=vehicle_id)
    except (ResourceNotFoundError, InvalidStateError) as exc:
        flash(str(exc), "error")
        return redirect(url_for("dashboard"))

    _notify_provider({
        "event": "request_cancelled",
        "request_id": cancelled["request_id"],
        "vehicle_id": cancelled["vehicle_id"],
        "pump": cancelled["pump"],
        "time": cancelled["time"],
    })

    flash("Fuel request cancelled successfully.", "success")
    return redirect(url_for("dashboard"))


# ── Wallet Recharge ────────────────────────────────────────────

@app.route("/recharge", methods=["GET", "POST"])
def recharge():
    if session.get("role") != "vehicle":
        return redirect(url_for("login"))

    vehicle_id = session["vehicle_id"]
    if request.method == "POST":
        idempotency_key = (
            request.form.get("idempotency_key")
            or request.headers.get("Idempotency-Key")
            or None
        )
        try:
            result = recharge_wallet(
                vehicle_id=vehicle_id,
                amount=request.form.get("amount", 0),
                max_amount=MAX_RECHARGE_AMOUNT,
                idempotency_key=idempotency_key,
            )
        except ResourceNotFoundError:
            session.clear()
            flash("Vehicle not found.", "error")
            return redirect(url_for("login"))
        except ValidationError as exc:
            flash(str(exc), "error")
            return redirect(url_for("recharge"))

        if result.duplicate:
            flash(f"Duplicate recharge ignored. Current balance: ₹{result.new_balance:.2f}", "info")
        else:
            flash(f"₹{result.amount:.2f} recharged successfully! New balance: ₹{result.new_balance:.2f}", "success")
        return redirect(url_for("recharge"))

    conn = get_db()
    try:
        vehicle = conn.execute("SELECT * FROM vehicles WHERE vehicle_id=?", (vehicle_id,)).fetchone()
        if not vehicle:
            session.clear()
            flash("Vehicle not found.", "error")
            return redirect(url_for("login"))

        recharge_history = conn.execute(
            "SELECT * FROM recharges WHERE vehicle_id=? ORDER BY id DESC LIMIT 10",
            (vehicle_id,),
        ).fetchall()
    finally:
        conn.close()

    return render_template(
        "recharge.html",
        vehicle=vehicle,
        recharge_history=recharge_history,
        idempotency_key=uuid.uuid4().hex,
        payment_provider=PAYMENT_PROVIDER,
    )


# ── End-to-End Payment Gateway Flow (Razorpay-compatible) ─────

@app.route("/api/payments/create_order", methods=["POST"])
def api_create_payment_order():
    if session.get("role") != "vehicle":
        return jsonify({"error": "unauthorized"}), 401

    payload = request.get_json(silent=True) or request.form
    amount = payload.get("amount", 0)
    idempotency_key = (
        payload.get("idempotency_key")
        or request.headers.get("Idempotency-Key")
        or None
    )
    try:
        order = create_payment_order(
            vehicle_id=session["vehicle_id"],
            amount=amount,
            currency="INR",
            idempotency_key=idempotency_key,
        )
    except (ValidationError, ResourceNotFoundError) as exc:
        return jsonify({"error": str(exc)}), 400
    except PaymentGatewayError as exc:
        return jsonify({"error": str(exc)}), 502

    return jsonify(
        normalize_json(
            {
                **order,
                "checkout_url": url_for("payment_checkout", order_id=order["order_id"]),
            }
        )
    ), 201


@app.route("/payment/checkout/<order_id>")
def payment_checkout(order_id):
    if session.get("role") != "vehicle":
        return redirect(url_for("login"))

    try:
        order = get_payment_order(order_id, vehicle_id=session["vehicle_id"])
    except ResourceNotFoundError:
        flash("Payment order not found.", "error")
        return redirect(url_for("recharge"))

    sandbox_payment_id = None
    sandbox_signature = None
    if order["provider"] == "sandbox" and order["status"] == "created":
        sandbox_payment_id = f"pay_sbx_{uuid.uuid4().hex[:14]}"
        sandbox_signature = compute_checkout_signature(
            order["order_id"], sandbox_payment_id, SANDBOX_PAYMENT_SECRET
        )

    return render_template(
        "payment_checkout.html",
        order=order,
        razorpay_key_id=RAZORPAY_KEY_ID,
        sandbox_payment_id=sandbox_payment_id,
        sandbox_signature=sandbox_signature,
    )


@app.route("/api/payments/verify", methods=["POST"])
def api_verify_payment():
    if session.get("role") != "vehicle":
        return jsonify({"error": "unauthorized"}), 401

    data = request.get_json(silent=True) or request.form
    order_id = (data.get("order_id") or data.get("razorpay_order_id") or "").strip()
    payment_id = (data.get("payment_id") or data.get("razorpay_payment_id") or "").strip()
    signature = (data.get("signature") or data.get("razorpay_signature") or "").strip()

    try:
        order = get_payment_order(order_id, vehicle_id=session["vehicle_id"])
    except ResourceNotFoundError:
        return jsonify({"error": "Payment order not found."}), 404

    if data.get("simulate_failure") in ("1", "true", True) and order["provider"] == "sandbox":
        fail_payment_order(order_id=order_id, reason="Payment declined in sandbox checkout")
        if request.is_json:
            return jsonify({"status": "failed", "order_id": order_id}), 200
        flash("Payment failed/cancelled. Your wallet was not charged.", "error")
        return redirect(url_for("recharge"))

    try:
        settled = complete_payment_order(
            order_id=order["order_id"],
            payment_id=payment_id,
            signature=signature,
            verify_sig=True,
            source="checkout",
        )
    except SignatureVerificationError as exc:
        if request.is_json:
            return jsonify({"error": str(exc)}), 403
        flash("Payment signature verification failed.", "error")
        return redirect(url_for("recharge"))
    except (ValidationError, InvalidStateError, ResourceNotFoundError) as exc:
        if request.is_json:
            return jsonify({"error": str(exc)}), 400
        flash(str(exc), "error")
        return redirect(url_for("recharge"))

    if request.is_json:
        return jsonify(
            {
                "status": "paid",
                "order_id": settled.order_id,
                "payment_id": settled.payment_id,
                "amount": float(settled.amount),
                "wallet_balance": float(settled.new_balance),
                "already_paid": settled.already_paid,
            }
        ), 200

    if settled.already_paid:
        flash(f"Payment already verified. Current balance: ₹{settled.new_balance:.2f}", "info")
    else:
        flash(
            f"Payment verified! ₹{settled.amount:.2f} added to wallet. New balance: ₹{settled.new_balance:.2f}",
            "success",
        )
    return redirect(url_for("recharge"))


@app.route("/api/payments/webhook", methods=["POST"])
@csrf.exempt
def api_payment_webhook():
    """Razorpay-compatible webhook endpoint with HMAC-SHA256 verification and idempotency."""
    raw_body = request.get_data(cache=True)
    signature = (
        request.headers.get("X-Razorpay-Signature")
        or request.headers.get("X-Payment-Signature")
        or ""
    )
    if not verify_webhook_signature(raw_body, signature):
        return jsonify({"error": "invalid webhook signature"}), 403

    payload = request.get_json(silent=True) or {}
    event = payload.get("event", "")
    entity = (payload.get("payload") or {}).get("payment", {}).get("entity", {})
    order_id = entity.get("order_id", "")
    payment_id = entity.get("id", "")

    if not order_id:
        return jsonify({"error": "missing order_id"}), 400

    try:
        if event == "payment.captured":
            settled = complete_payment_order(
                order_id=order_id,
                payment_id=payment_id or f"wh_{uuid.uuid4().hex[:12]}",
                signature="",
                verify_sig=False,  # Webhook HMAC-SHA256 already verified over raw body
                source="webhook",
            )
            return jsonify(
                {
                    "ok": True,
                    "event": event,
                    "order_id": settled.order_id,
                    "already_paid": settled.already_paid,
                    "wallet_balance": float(settled.new_balance),
                }
            ), 200
        elif event == "payment.failed":
            reason = entity.get("error_description") or "Payment failed via webhook"
            fail_payment_order(order_id=order_id, reason=reason)
            return jsonify({"ok": True, "event": event, "order_id": order_id, "status": "failed"}), 200
    except (ResourceNotFoundError, InvalidStateError, ValidationError) as exc:
        return jsonify({"error": str(exc)}), 400

    return jsonify({"ok": True, "ignored_event": event}), 200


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

        stats = conn.execute(
            """
            SELECT
                COUNT(*) as total,
                COALESCE(SUM(CASE WHEN status='completed' THEN 1 ELSE 0 END), 0) as completed,
                COALESCE(SUM(CASE WHEN status='completed' THEN amount ELSE 0 END), 0) as total_spent,
                COALESCE(SUM(CASE WHEN status='completed' THEN liters ELSE 0 END), 0) as total_liters
            FROM fuel_requests WHERE vehicle_id=?
            """,
            (vehicle_id,),
        ).fetchone()
    finally:
        conn.close()

    return render_template(
        "history.html",
        vehicle=vehicle,
        transactions=transactions,
        stats=stats,
        current_filter=status_filter,
    )


# ── Receipt ────────────────────────────────────────────────────

@app.route("/receipt/<int:request_id>")
def receipt(request_id):
    if session.get("role") != "vehicle":
        return redirect(url_for("login"))

    vehicle_id = session["vehicle_id"]
    fuel_prices = get_fuel_prices()
    conn = get_db()
    try:
        req = conn.execute(
            "SELECT * FROM fuel_requests WHERE id=? AND vehicle_id=?",
            (request_id, vehicle_id),
        ).fetchone()
        if not req:
            flash("Receipt not found.", "error")
            return redirect(url_for("history"))
        if req["status"] != "completed":
            flash("Receipt is only available for completed transactions.", "error")
            return redirect(url_for("history"))
        vehicle = conn.execute("SELECT * FROM vehicles WHERE vehicle_id=?", (vehicle_id,)).fetchone()
    finally:
        conn.close()

    key = f"{req['fuel_type']}_{req['fuel_variant']}" if req["fuel_type"] == "petrol" else "diesel"
    price_per_litre = fuel_prices.get(key, 0)
    return render_template("receipt.html", req=req, vehicle=vehicle, price_per_litre=price_per_litre)


# ── JSON APIs ──────────────────────────────────────────────────

@app.route("/api/status")
def api_status():
    if session.get("role") != "vehicle":
        return jsonify({"error": "unauthorized"}), 401

    vehicle_id = session["vehicle_id"]
    conn = get_db()
    try:
        vehicle = conn.execute("SELECT wallet_balance FROM vehicles WHERE vehicle_id=?", (vehicle_id,)).fetchone()
        latest = conn.execute(
            """
            SELECT id, status, amount, liters, fuel_type, fuel_variant, pump_number, payment_source, updated_at
            FROM fuel_requests WHERE vehicle_id=?
            ORDER BY id DESC LIMIT 1
            """,
            (vehicle_id,),
        ).fetchone()
    finally:
        conn.close()

    return jsonify(
        normalize_json(
            {
                "wallet_balance": vehicle["wallet_balance"] if vehicle else 0,
                "latest_request": latest if latest else None,
            }
        )
    )


@app.route("/api/history")
def api_history():
    if session.get("role") != "vehicle":
        return jsonify({"error": "unauthorized"}), 401

    vehicle_id = session["vehicle_id"]
    page = max(1, request.args.get("page", 1, type=int))
    per_page = 10

    conn = get_db()
    try:
        rows = conn.execute(
            "SELECT * FROM fuel_requests WHERE vehicle_id=? ORDER BY id DESC LIMIT ? OFFSET ?",
            (vehicle_id, per_page, (page - 1) * per_page),
        ).fetchall()
    finally:
        conn.close()

    return jsonify(normalize_json(rows))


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
        latest = conn.execute(
            """
            SELECT id, status, amount, pump_number, payment_source
            FROM fuel_requests WHERE vehicle_id=?
            ORDER BY id DESC LIMIT 1
            """,
            (vehicle_id,),
        ).fetchone()
    finally:
        conn.close()

    emit(
        "status_update",
        normalize_json(
            {
                "wallet_balance": vehicle["wallet_balance"] if vehicle else 0,
                "latest": latest if latest else None,
            }
        ),
    )


if __name__ == "__main__":
    init_db()
    logger.info("Starting VEHICLE PORTAL on http://0.0.0.0:5000 (prod=%s)", IS_PRODUCTION)
    socketio.run(app, host="0.0.0.0", port=5000, debug=not IS_PRODUCTION, allow_unsafe_werkzeug=not IS_PRODUCTION)

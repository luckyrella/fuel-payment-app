"""Provider Portal — Operator & Admin Flask + SocketIO web app backed by PostgreSQL."""
import csv
from datetime import datetime, timedelta
import io
import logging
import os
import uuid

from flask import Flask, Response, flash, jsonify, redirect, render_template, request, session, url_for
from flask_socketio import SocketIO, emit
from flask_talisman import Talisman
from flask_wtf.csrf import CSRFProtect
import requests as http_requests
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

from config import (
    ADMIN_PASSWORD,
    ADMIN_USERNAME,
    CORS_ALLOWED_ORIGINS,
    FORCE_HTTPS,
    IS_PRODUCTION,
    LOCKOUT_MINUTES,
    MAX_LOGIN_ATTEMPTS,
    NOTIFY_SECRET,
    PROVIDER_SECRET_KEY,
    SESSION_COOKIE_SECURE,
    TRUST_PROXY,
    VEHICLE_APP_URL,
    _load_fuel_prices,
    check_db_health,
    db_transaction,
    get_db,
    get_show_inventory,
    get_total_pumps,
    init_db,
    validate_production_config,
)
from utils import (
    check_rate_limit,
    clear_rate_limit,
    expire_old_requests,
    log_notification,
    normalize_json,
    sanitize,
    verify_notify_secret,
)
from wallet_service import (
    InvalidStateError,
    PumpOwnershipError,
    ResourceNotFoundError,
    deliver_fuel_order,
    dispense_fuel_request,
    reconcile_all_wallets,
    reject_fuel_request,
    to_decimal,
)

logger = logging.getLogger("fuelpay.provider")

validate_production_config("provider")

app = Flask(__name__, template_folder="templates/provider")
if TRUST_PROXY:
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

csrf = CSRFProtect(app)

# ── Security Configuration ─────────────────────────────────────
app.secret_key = PROVIDER_SECRET_KEY

app.config.update(
    SESSION_COOKIE_NAME="provider_session",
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

_login_attempts = {}
_last_expiry_check = {"time": None}


def _notify_vehicle(payload: dict) -> None:
    try:
        http_requests.post(
            f"{VEHICLE_APP_URL}/api/notify",
            json=payload,
            headers={"X-Notify-Secret": NOTIFY_SECRET},
            timeout=2,
        )
    except Exception as exc:
        logger.debug("Vehicle notification failed: %s", exc)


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
    return jsonify({"status": "ok", "service": "provider"}), 200


@app.route("/readyz")
def readyz():
    ok, info = check_db_health()
    code = 200 if ok else 503
    return jsonify({"status": "ready" if ok else "unavailable", "service": "provider", "db": info}), code


# ── Error Handlers ─────────────────────────────────────────────

@app.errorhandler(404)
def page_not_found(e):
    return render_template("errors.html", code=404, message="Page not found"), 404


@app.errorhandler(500)
def internal_error(e):
    logger.exception("Unhandled error in provider portal")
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
    with db_transaction() as conn:
        op = conn.execute("SELECT username FROM operators WHERE session_token=?", (token,)).fetchone()
        if op:
            conn.execute(
                "UPDATE operators SET is_online=0, session_token=NULL, last_logout=? WHERE session_token=?",
                (datetime.now().isoformat(), token),
            )
    return redirect(url_for("index"))


# ── Operator Login ─────────────────────────────────────────────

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

            token = uuid.uuid4().hex
            with db_transaction() as conn2:
                conn2.execute(
                    "UPDATE operators SET is_online=1, session_token=?, last_login=? WHERE username=?",
                    (token, datetime.now().isoformat(), username),
                )
            return redirect(url_for("station", token=token))
        else:
            flash("Invalid username or password.", "error")

    return render_template("operator_login.html")


# ── Admin Login (DB-backed hashed password) ────────────────────

@app.route("/admin_login", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        client_ip = request.remote_addr or "unknown"
        if not check_rate_limit(_login_attempts, client_ip, MAX_LOGIN_ATTEMPTS, LOCKOUT_MINUTES * 60):
            flash(f"Too many login attempts. Please wait {LOCKOUT_MINUTES} minutes.", "error")
            return redirect(url_for("admin_login"))

        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")

        authenticated = False
        full_name = "Administrator"

        conn = get_db()
        try:
            admin_row = conn.execute("SELECT * FROM admins WHERE username=?", (username,)).fetchone()
        finally:
            conn.close()

        if admin_row and check_password_hash(admin_row["password"], password):
            authenticated = True
            full_name = admin_row["full_name"] or "Administrator"
        elif (
            not IS_PRODUCTION
            and username == ADMIN_USERNAME
            and ADMIN_PASSWORD
            and password == ADMIN_PASSWORD
            and admin_row is None
        ):
            authenticated = True

        if authenticated:
            clear_rate_limit(_login_attempts, client_ip)
            session["role"] = "admin"
            session["username"] = username
            session["full_name"] = full_name
            return redirect(url_for("admin"))
        else:
            flash("Invalid admin credentials.", "error")

    return render_template("admin_login.html")


# ── Auth Helpers ───────────────────────────────────────────────

def _require_admin():
    return session.get("role") == "admin"


def _get_operator_by_token(token):
    if not token:
        return None
    conn = get_db()
    try:
        return conn.execute(
            "SELECT * FROM operators WHERE session_token=? AND is_online=1", (token,)
        ).fetchone()
    finally:
        conn.close()


# ── Station Panel ──────────────────────────────────────────────

@app.route("/station/<token>")
def station(token):
    operator = _get_operator_by_token(token)
    if not operator:
        flash("Session expired. Please login again.", "error")
        return redirect(url_for("operator_login"))

    assigned_pump = operator["assigned_pump"]
    conn = get_db()
    try:
        requests_list = conn.execute(
            """
            SELECT fuel_requests.*, vehicles.driver_name, vehicles.wallet_balance
            FROM fuel_requests
            JOIN vehicles ON fuel_requests.vehicle_id = vehicles.vehicle_id
            WHERE LOWER(fuel_requests.status) IN ('pending','processing')
              AND fuel_requests.pump_number = ?
            ORDER BY fuel_requests.created_at ASC
            """,
            (assigned_pump,),
        ).fetchall()
    finally:
        conn.close()

    return render_template(
        "station.html",
        requests=requests_list,
        pumps=[assigned_pump],
        operator_name=operator["full_name"],
        assigned_pump=assigned_pump,
        token=token,
        qr_data=None,
        qr_amount=None,
        qr_vehicle=None,
    )


# ── Start Dispensing (POST only, atomic) ───────────────────────

@app.route("/start/<token>/<int:request_id>", methods=["POST"])
def start_dispense(token, request_id):
    operator = _get_operator_by_token(token)
    if not operator:
        flash("Session expired. Please login again.", "error")
        return redirect(url_for("operator_login"))

    try:
        result = dispense_fuel_request(
            request_id=request_id,
            operator_name=operator["full_name"],
            assigned_pump=operator["assigned_pump"],
        )
    except (ResourceNotFoundError, InvalidStateError, PumpOwnershipError) as exc:
        flash(str(exc), "error")
        return redirect(url_for("station", token=token))

    _notify_vehicle({
        "event": "status_update",
        "request_id": result.request_id,
        "vehicle_id": result.vehicle_id,
        "status": result.status,
        "payment": result.payment,
        "amount": float(result.cost),
        "wallet_balance": float(result.new_balance),
        "pump": result.pump_number,
        "time": result.time,
    })

    socketio.emit("status_update", {"request_id": result.request_id, "status": result.status}, namespace="/provider")

    if result.status == "completed":
        flash(f"✅ Dispensing complete — ₹{result.cost:.2f} deducted from {result.vehicle_id}'s wallet.", "success")
    else:
        flash(
            f"❌ Payment failed — {result.vehicle_id} has insufficient wallet balance "
            f"(₹{result.previous_balance:.2f}). Need ₹{result.cost:.2f}.",
            "error",
        )

    return redirect(url_for("station", token=token))


# ── Reject Request (POST only, atomic) ─────────────────────────

@app.route("/reject/<token>/<int:request_id>", methods=["POST"])
def reject_request(token, request_id):
    operator = _get_operator_by_token(token)
    if not operator:
        flash("Session expired. Please login again.", "error")
        return redirect(url_for("operator_login"))

    try:
        rejected = reject_fuel_request(
            request_id=request_id,
            assigned_pump=operator["assigned_pump"],
            operator_name=operator["full_name"],
        )
    except (InvalidStateError, PumpOwnershipError) as exc:
        flash(str(exc), "error")
        return redirect(url_for("station", token=token))

    _notify_vehicle({
        "event": "status_update",
        "request_id": rejected["request_id"],
        "vehicle_id": rejected["vehicle_id"],
        "status": "rejected",
        "payment": "none",
        "amount": float(rejected["amount"]),
        "pump": rejected["pump"],
        "time": rejected["time"],
    })

    socketio.emit("status_update", {"request_id": request_id, "status": "rejected"}, namespace="/provider")
    flash(f"Request from {rejected['vehicle_id']} rejected.", "info")
    return redirect(url_for("station", token=token))


# ── Station JSON API ───────────────────────────────────────────

@app.route("/api/station")
def api_station():
    token = request.headers.get("X-Operator-Token") or request.args.get("token")
    assigned_pump = None
    if token:
        op = _get_operator_by_token(token)
        if not op:
            return jsonify({"error": "unauthorized"}), 401
        assigned_pump = op["assigned_pump"]
    elif session.get("role") == "operator":
        assigned_pump = session.get("assigned_pump")
    else:
        return jsonify({"error": "unauthorized"}), 401

    conn = get_db()
    try:
        requests_list = conn.execute(
            """
            SELECT fuel_requests.*, vehicles.driver_name
            FROM fuel_requests
            JOIN vehicles ON fuel_requests.vehicle_id = vehicles.vehicle_id
            WHERE LOWER(fuel_requests.status) IN ('pending','processing')
              AND fuel_requests.pump_number = ?
            ORDER BY fuel_requests.created_at ASC
            """,
            (assigned_pump,),
        ).fetchall()
    finally:
        conn.close()

    return jsonify(normalize_json(requests_list))


# ── Receive notifications from vehicle app ─────────────────────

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


# ── Admin Dashboard ────────────────────────────────────────────

@app.route("/admin")
def admin():
    if not _require_admin():
        return redirect(url_for("admin_login"))

    conn = get_db()
    try:
        day_expr = conn.date_expr("created_at")

        fuel_rows = conn.execute(
            """
            SELECT fuel_requests.*, vehicles.driver_name
            FROM fuel_requests
            JOIN vehicles ON fuel_requests.vehicle_id = vehicles.vehicle_id
            ORDER BY fuel_requests.created_at DESC
            """
        ).fetchall()

        fuel_stats = conn.execute(
            """
            SELECT
                COALESCE(SUM(liters), 0) as total_liters,
                COALESCE(SUM(amount), 0) as total_fuel_revenue,
                COUNT(*) as completed_count
            FROM fuel_requests WHERE status='completed'
            """
        ).fetchone()

        cancelled_rows = conn.execute(
            """
            SELECT fuel_requests.*, vehicles.driver_name
            FROM fuel_requests
            JOIN vehicles ON fuel_requests.vehicle_id = vehicles.vehicle_id
            WHERE fuel_requests.status IN ('cancelled', 'rejected', 'expired')
            ORDER BY fuel_requests.updated_at DESC
            """
        ).fetchall()

        recharge_rows = conn.execute("SELECT * FROM recharges ORDER BY created_at DESC").fetchall()

        recharge_stats = conn.execute(
            """
            SELECT
                COALESCE(SUM(amount), 0) as total_recharge_amount,
                COUNT(*) as recharge_count
            FROM recharges
            """
        ).fetchone()

        vehicles = conn.execute(
            "SELECT vehicle_id, driver_name, phone, wallet_balance, created_at FROM vehicles ORDER BY created_at DESC"
        ).fetchall()

        fuel_prices_rows = conn.execute("SELECT * FROM fuel_prices ORDER BY id").fetchall()

        daily_revenue = normalize_json(
            conn.execute(
                f"""
                SELECT {day_expr} as day, SUM(amount) as revenue, SUM(liters) as liters
                FROM fuel_requests WHERE status='completed'
                GROUP BY {day_expr} ORDER BY day DESC LIMIT 7
                """
            ).fetchall()
        )

        fuel_type_breakdown = normalize_json(
            conn.execute(
                """
                SELECT fuel_type, fuel_variant, SUM(liters) as total_liters, SUM(amount) as total_amount
                FROM fuel_requests WHERE status='completed'
                GROUP BY fuel_type, fuel_variant
                """
            ).fetchall()
        )

        operator_sales = normalize_json(
            conn.execute(
                """
                SELECT operator_name, SUM(liters) as total_liters, SUM(amount) as total_amount
                FROM fuel_requests
                WHERE status='completed' AND operator_name != '' AND operator_name IS NOT NULL
                GROUP BY operator_name
                """
            ).fetchall()
        )

        operators_list = conn.execute(
            """
            SELECT id, username, full_name, assigned_pump, is_online, last_login, last_logout, created_at
            FROM operators ORDER BY created_at DESC
            """
        ).fetchall()

        assigned_pumps = {op["assigned_pump"] for op in operators_list if op["assigned_pump"]}
        total_pumps = get_total_pumps()
        available_pumps = [p for p in range(1, total_pumps + 1) if p not in assigned_pumps]

        fuel_inventory = normalize_json(
            conn.execute("SELECT * FROM fuel_inventory ORDER BY fuel_type").fetchall()
        )

        fuel_orders = conn.execute("SELECT * FROM fuel_orders ORDER BY ordered_at DESC").fetchall()
        notifications = conn.execute("SELECT * FROM notifications ORDER BY id DESC LIMIT 20").fetchall()
    finally:
        conn.close()

    return render_template(
        "admin.html",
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
        show_inventory_to_users=get_show_inventory(),
    )


# ── Admin: Update Fuel Prices ──────────────────────────────────

@app.route("/admin/update_prices", methods=["POST"])
def admin_update_prices():
    if not _require_admin():
        return redirect(url_for("admin_login"))

    now = datetime.now().isoformat()
    with db_transaction() as conn:
        for key in ["petrol_normal", "petrol_performance", "diesel"]:
            price_str = request.form.get(key, "")
            if price_str:
                try:
                    price = to_decimal(price_str, "price")
                    if price > 0:
                        conn.execute(
                            "UPDATE fuel_prices SET price_per_litre=?, updated_at=? WHERE fuel_key=?",
                            (price, now, key),
                        )
                except Exception:
                    pass

    _load_fuel_prices()
    flash("Fuel prices updated successfully!", "success")
    return redirect(url_for("admin"))


# ── Admin: Update Station Settings ─────────────────────────────

@app.route("/admin/update_settings", methods=["POST"])
def admin_update_settings():
    if not _require_admin():
        return redirect(url_for("admin_login"))

    total_pumps_str = request.form.get("total_pumps", "")
    if total_pumps_str.isdigit():
        total_pumps = int(total_pumps_str)
        if total_pumps > 0:
            with db_transaction() as conn:
                conn.execute(
                    "UPDATE settings SET value=? WHERE key='total_pumps'",
                    (str(total_pumps),),
                )
            flash(f"Total pumps updated to {total_pumps} successfully!", "success")
        else:
            flash("Total pumps must be at least 1.", "error")

    return redirect(url_for("admin"))


# ── Admin: Toggle Inventory Visibility ─────────────────────────

@app.route("/admin/toggle_inventory_visibility", methods=["POST"])
def admin_toggle_inventory_visibility():
    if not _require_admin():
        return redirect(url_for("admin_login"))

    with db_transaction() as conn:
        current = conn.execute("SELECT value FROM settings WHERE key='show_inventory_to_users'").fetchone()
        new_val = "0" if (current and str(current["value"]) == "1") else "1"
        conn.execute(
            "UPDATE settings SET value=? WHERE key='show_inventory_to_users'",
            (new_val,),
        )

    state = "ON" if new_val == "1" else "OFF"
    flash(f"Fuel inventory visibility for users is now {state}.", "success")
    return redirect(url_for("admin"))


# ── Admin: Register Operator ───────────────────────────────────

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

    with db_transaction() as conn:
        if conn.execute("SELECT id FROM operators WHERE username=?", (username,)).fetchone():
            flash("Username already taken!", "error")
            return redirect(url_for("admin"))
        if conn.execute("SELECT id FROM operators WHERE assigned_pump=?", (assigned_pump,)).fetchone():
            flash(f"Pump {assigned_pump} is already assigned to another operator.", "error")
            return redirect(url_for("admin"))

        conn.execute(
            "INSERT INTO operators (username, password, full_name, assigned_pump, created_at) VALUES (?,?,?,?,?)",
            (username, generate_password_hash(password), full_name, assigned_pump, datetime.now().isoformat()),
        )

    flash(f"Operator '{full_name}' registered and assigned to Pump {assigned_pump}.", "success")
    return redirect(url_for("admin"))


# ── Admin: Delete Operator ─────────────────────────────────────

@app.route("/admin/delete_operator/<int:operator_id>", methods=["POST"])
def admin_delete_operator(operator_id):
    if not _require_admin():
        return redirect(url_for("admin_login"))

    with db_transaction() as conn:
        op = conn.execute("SELECT full_name FROM operators WHERE id=?", (operator_id,)).fetchone()
        if not op:
            flash("Operator not found.", "error")
            return redirect(url_for("admin"))
        conn.execute("DELETE FROM operators WHERE id=?", (operator_id,))

    flash(f"Operator '{op['full_name']}' removed successfully.", "success")
    return redirect(url_for("admin"))


# ── Admin: Order Fuel ──────────────────────────────────────────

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
        quantity = to_decimal(qty_str, "quantity")
    except Exception:
        flash("Invalid quantity.", "error")
        return redirect(url_for("admin"))

    if quantity <= 0:
        flash("Quantity must be greater than zero.", "error")
        return redirect(url_for("admin"))

    with db_transaction() as conn:
        conn.execute(
            "INSERT INTO fuel_orders (fuel_type, quantity, order_status, ordered_at) VALUES (?,?,?,?)",
            (fuel_type, quantity, "pending", datetime.now().isoformat()),
        )

    flash(f"Fuel order placed: {quantity:.0f}L of {fuel_type.capitalize()}.", "success")
    return redirect(url_for("admin"))


# ── Admin: Deliver Fuel Order (atomic) ─────────────────────────

@app.route("/admin/deliver_order/<int:order_id>", methods=["POST"])
def admin_deliver_order(order_id):
    if not _require_admin():
        return redirect(url_for("admin_login"))

    try:
        delivered = deliver_fuel_order(order_id)
    except InvalidStateError as exc:
        flash(str(exc), "error")
        return redirect(url_for("admin"))

    flash(
        f"Order #{delivered['order_id']} delivered! {delivered['quantity']:.0f}L of "
        f"{delivered['fuel_type'].capitalize()} added to inventory.",
        "success",
    )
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
            rows = conn.execute(
                """
                SELECT fuel_requests.*, vehicles.driver_name
                FROM fuel_requests
                JOIN vehicles ON fuel_requests.vehicle_id = vehicles.vehicle_id
                ORDER BY fuel_requests.id DESC
                """
            ).fetchall()
            for r in rows:
                writer.writerow([
                    r["id"], r["vehicle_id"], r["driver_name"], r["pump_number"],
                    r["fuel_type"], r["fuel_variant"], r["liters"], r["amount"],
                    r["status"], r["payment_source"], r["created_at"], r["updated_at"],
                ])
            filename = "fuel_transactions_export.csv"
    finally:
        conn.close()

    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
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

    with db_transaction() as conn:
        vehicle = conn.execute("SELECT * FROM vehicles WHERE vehicle_id=?", (vehicle_id,)).fetchone()
        if not vehicle:
            flash(f"Vehicle '{vehicle_id}' not found.", "error")
            return redirect(url_for("admin"))
        conn.execute(
            "UPDATE vehicles SET password=? WHERE vehicle_id=?",
            (generate_password_hash(new_password), vehicle_id),
        )
        log_notification(
            vehicle_id,
            vehicle["driver_name"],
            "password_reset",
            f"Password reset by admin for {vehicle_id}",
            conn=conn,
        )

    flash(f"Password reset for {vehicle_id} successfully.", "success")
    return redirect(url_for("admin"))


# ── Admin JSON APIs ────────────────────────────────────────────

@app.route("/api/admin/stats")
def api_admin_stats():
    if not _require_admin():
        return jsonify({"error": "unauthorized"}), 401

    conn = get_db()
    try:
        fuel_stats = conn.execute(
            """
            SELECT
                COALESCE(SUM(liters), 0) as total_liters,
                COALESCE(SUM(amount), 0) as total_fuel_revenue,
                COUNT(*) as completed_count
            FROM fuel_requests WHERE status='completed'
            """
        ).fetchone()
        recharge_stats = conn.execute(
            """
            SELECT
                COALESCE(SUM(amount), 0) as total_recharge_amount,
                COUNT(*) as recharge_count
            FROM recharges
            """
        ).fetchone()
        request_counts = conn.execute(
            """
            SELECT
                COUNT(*) as total,
                SUM(CASE WHEN status='completed' THEN 1 ELSE 0 END) as completed,
                SUM(CASE WHEN status='pending' THEN 1 ELSE 0 END) as pending,
                SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END) as failed,
                SUM(CASE WHEN status IN ('cancelled','rejected','expired') THEN 1 ELSE 0 END) as cancelled
            FROM fuel_requests
            """
        ).fetchone()
    finally:
        conn.close()

    return jsonify(normalize_json({"fuel": fuel_stats, "recharges": recharge_stats, "counts": request_counts}))


@app.route("/api/admin/wallet_integrity")
def api_admin_wallet_integrity():
    if not _require_admin():
        return jsonify({"error": "unauthorized"}), 401
    audit = reconcile_all_wallets()
    return jsonify(audit), 200 if audit["all_consistent"] else 409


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
    logger.info("Starting PROVIDER PORTAL on http://0.0.0.0:5001 (prod=%s)", IS_PRODUCTION)
    socketio.run(app, host="0.0.0.0", port=5001, debug=not IS_PRODUCTION, allow_unsafe_werkzeug=not IS_PRODUCTION)

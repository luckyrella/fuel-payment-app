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
from services.admin_service import (
    build_export_csv,
    create_fuel_order,
    delete_operator,
    get_admin_dashboard_context,
    get_admin_stats,
    register_operator,
    toggle_inventory_visibility,
    update_fuel_prices,
    update_total_pumps,
)
from services.auth_service import (
    AuthenticationError,
    authenticate_admin,
    authenticate_operator,
    get_operator_by_token as _get_operator_by_token,
    logout_operator_by_token,
    reset_vehicle_password,
)
from wallet_service import (
    DuplicateResourceError,
    InvalidStateError,
    PumpOwnershipError,
    ResourceNotFoundError,
    ValidationError,
    deliver_fuel_order,
    dispense_fuel_request,
    reconcile_all_wallets,
    reject_fuel_request,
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
    logout_operator_by_token(token)
    return redirect(url_for("index"))


# ── Operator Login ─────────────────────────────────────────────

@app.route("/operator_login", methods=["GET", "POST"])
def operator_login():
    if request.method == "POST":
        client_ip = request.remote_addr or "unknown"
        if not check_rate_limit(_login_attempts, client_ip, MAX_LOGIN_ATTEMPTS, LOCKOUT_MINUTES * 60):
            flash(f"Too many login attempts. Please wait {LOCKOUT_MINUTES} minutes.", "error")
            return redirect(url_for("operator_login"))

        try:
            operator = authenticate_operator(
                request.form.get("username", ""),
                request.form.get("password", ""),
            )
        except AuthenticationError as exc:
            flash(str(exc), "error")
            return redirect(url_for("operator_login"))

        clear_rate_limit(_login_attempts, client_ip)
        return redirect(url_for("station", token=operator["session_token"]))

    return render_template("operator_login.html")


# ── Admin Login (DB-backed hashed password) ────────────────────

@app.route("/admin_login", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        client_ip = request.remote_addr or "unknown"
        if not check_rate_limit(_login_attempts, client_ip, MAX_LOGIN_ATTEMPTS, LOCKOUT_MINUTES * 60):
            flash(f"Too many login attempts. Please wait {LOCKOUT_MINUTES} minutes.", "error")
            return redirect(url_for("admin_login"))

        try:
            admin_info = authenticate_admin(
                request.form.get("username", ""),
                request.form.get("password", ""),
            )
        except AuthenticationError as exc:
            flash(str(exc), "error")
            return redirect(url_for("admin_login"))

        clear_rate_limit(_login_attempts, client_ip)
        session["role"] = "admin"
        session["username"] = admin_info["username"]
        session["full_name"] = admin_info["full_name"]
        return redirect(url_for("admin"))

    return render_template("admin_login.html")


# ── Auth Helpers ───────────────────────────────────────────────

def _require_admin():
    return session.get("role") == "admin"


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
    return render_template("admin.html", **get_admin_dashboard_context())


# ── Admin: Update Fuel Prices ──────────────────────────────────

@app.route("/admin/update_prices", methods=["POST"])
def admin_update_prices():
    if not _require_admin():
        return redirect(url_for("admin_login"))
    update_fuel_prices(request.form)
    flash("Fuel prices updated successfully!", "success")
    return redirect(url_for("admin"))


# ── Admin: Update Station Settings ─────────────────────────────

@app.route("/admin/update_settings", methods=["POST"])
def admin_update_settings():
    if not _require_admin():
        return redirect(url_for("admin_login"))
    try:
        total_pumps = update_total_pumps(request.form.get("total_pumps", ""))
        flash(f"Total pumps updated to {total_pumps} successfully!", "success")
    except ValidationError as exc:
        flash(str(exc), "error")
    return redirect(url_for("admin"))


# ── Admin: Toggle Inventory Visibility ─────────────────────────

@app.route("/admin/toggle_inventory_visibility", methods=["POST"])
def admin_toggle_inventory_visibility():
    if not _require_admin():
        return redirect(url_for("admin_login"))
    enabled = toggle_inventory_visibility()
    flash(f"Fuel inventory visibility for users is now {'ON' if enabled else 'OFF'}.", "success")
    return redirect(url_for("admin"))


# ── Admin: Register Operator ───────────────────────────────────

@app.route("/admin/register_operator", methods=["POST"])
def admin_register_operator():
    if not _require_admin():
        return redirect(url_for("admin_login"))
    try:
        op = register_operator(
            full_name=request.form.get("full_name", ""),
            username=request.form.get("username", ""),
            password=request.form.get("password", ""),
            assigned_pump_raw=request.form.get("assigned_pump", ""),
        )
    except (ValidationError, DuplicateResourceError) as exc:
        flash(str(exc), "error")
        return redirect(url_for("admin"))
    flash(f"Operator '{op['full_name']}' registered and assigned to Pump {op['assigned_pump']}.", "success")
    return redirect(url_for("admin"))


# ── Admin: Delete Operator ─────────────────────────────────────

@app.route("/admin/delete_operator/<int:operator_id>", methods=["POST"])
def admin_delete_operator(operator_id):
    if not _require_admin():
        return redirect(url_for("admin_login"))
    try:
        op = delete_operator(operator_id)
    except ResourceNotFoundError as exc:
        flash(str(exc), "error")
        return redirect(url_for("admin"))
    flash(f"Operator '{op['full_name']}' removed successfully.", "success")
    return redirect(url_for("admin"))


# ── Admin: Order Fuel ──────────────────────────────────────────

@app.route("/admin/order_fuel", methods=["POST"])
def admin_order_fuel():
    if not _require_admin():
        return redirect(url_for("admin_login"))
    try:
        order = create_fuel_order(
            fuel_type=request.form.get("fuel_type", ""),
            quantity_raw=request.form.get("quantity", ""),
        )
    except ValidationError as exc:
        flash(str(exc), "error")
        return redirect(url_for("admin"))
    flash(f"Fuel order placed: {order['quantity']:.0f}L of {order['fuel_type'].capitalize()}.", "success")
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
    filename, csv_content = build_export_csv(request.args.get("type", "fuel"))
    return Response(
        csv_content,
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


# ── Admin: Reset Vehicle Password ──────────────────────────────

@app.route("/admin/reset_password", methods=["POST"])
def admin_reset_password():
    if not _require_admin():
        return redirect(url_for("admin_login"))
    try:
        res = reset_vehicle_password(
            request.form.get("vehicle_id", ""),
            request.form.get("new_password", ""),
        )
    except (ValidationError, ResourceNotFoundError) as exc:
        flash(str(exc), "error")
        return redirect(url_for("admin"))
    flash(f"Password reset for {res['vehicle_id']} successfully.", "success")
    return redirect(url_for("admin"))


# ── Admin JSON APIs ────────────────────────────────────────────

@app.route("/api/admin/stats")
def api_admin_stats():
    if not _require_admin():
        return jsonify({"error": "unauthorized"}), 401
    return jsonify(get_admin_stats())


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

"""Authentication & identity service (decoupled from Flask routes and sessions)."""
from __future__ import annotations

from datetime import datetime
import re
from typing import Any, Optional
import uuid

from werkzeug.security import check_password_hash, generate_password_hash

from config import ADMIN_PASSWORD, ADMIN_USERNAME, IS_PRODUCTION
from db import db_transaction, get_db
from utils import log_notification, sanitize
from wallet_service import (
    FuelPayError,
    ResourceNotFoundError,
    ValidationError,
    register_vehicle,
)

VALID_STATE_CODES = frozenset({
    "AN", "AP", "AR", "AS", "BR", "CG", "CH", "DD", "DL", "GA", "GJ", "HP", "HR",
    "JH", "JK", "KA", "KL", "LA", "LD", "MH", "ML", "MN", "MP", "MZ", "NL", "OD",
    "PB", "PY", "RJ", "SK", "TN", "TR", "TS", "UK", "UP", "WB",
})

INDIAN_PLATE_REGEX = re.compile(r"^[A-Z]{2}[0-9]{2}[A-Z]{1,3}[0-9]{4}$")


class AuthenticationError(FuelPayError):
    """Raised when credentials are invalid or account is missing."""


def validate_and_register_vehicle(
    *,
    vehicle_id: str,
    driver_name: str,
    phone: str,
    password: str,
    confirm_password: str,
    pin: str = "",
    wallet_str: str = "0",
) -> dict[str, Any]:
    """Validate Indian plate, credentials, phone, PIN, and register vehicle atomically."""
    clean_vid = (vehicle_id or "").strip().upper()
    clean_name = sanitize(driver_name)
    clean_phone = (phone or "").strip()
    clean_pin = (pin or "").strip()

    if not clean_vid or not clean_name or not password:
        raise ValidationError("Vehicle number, driver name and password are required.")

    if not INDIAN_PLATE_REGEX.match(clean_vid):
        raise ValidationError(
            "Invalid vehicle number. Use Indian plate format: e.g. MH12AB1234, DL01C1234, TS09ABC1234"
        )

    state_code = clean_vid[:2]
    if state_code not in VALID_STATE_CODES:
        raise ValidationError(
            f"Invalid state code '{state_code}'. Must start with a valid Indian state code."
        )

    if len(password) < 6:
        raise ValidationError("Password must be at least 6 characters.")
    if password != confirm_password:
        raise ValidationError("Passwords do not match.")
    if clean_pin and (not clean_pin.isdigit() or len(clean_pin) != 4):
        raise ValidationError("PIN must be exactly 4 digits.")
    if clean_phone and (not clean_phone.isdigit() or len(clean_phone) != 10):
        raise ValidationError("Phone number must be exactly 10 digits.")

    try:
        wallet = max(0.0, float(wallet_str))
    except (ValueError, TypeError) as exc:
        raise ValidationError("Wallet must be a valid number.") from exc

    hashed_pw = generate_password_hash(password)
    hashed_pin = generate_password_hash(clean_pin) if clean_pin else ""
    return register_vehicle(
        vehicle_id=clean_vid,
        driver_name=clean_name,
        phone=clean_phone,
        hashed_password=hashed_pw,
        hashed_pin=hashed_pin,
        initial_wallet=wallet,
    )


def authenticate_vehicle(vehicle_id: str, password: str) -> dict[str, Any]:
    """Authenticate a vehicle user and return its profile dict."""
    clean_vid = (vehicle_id or "").strip().upper()
    if not clean_vid:
        raise AuthenticationError("Please enter a vehicle number.")

    conn = get_db()
    try:
        vehicle = conn.execute("SELECT * FROM vehicles WHERE vehicle_id=?", (clean_vid,)).fetchone()
    finally:
        conn.close()

    if not vehicle:
        raise AuthenticationError("Vehicle not found. Please register first.")

    if vehicle["password"]:
        if not password:
            raise AuthenticationError("Please enter your password.")
        if not check_password_hash(vehicle["password"], password):
            raise AuthenticationError("Invalid password.")

    return vehicle.to_dict()


def authenticate_operator(username: str, password: str) -> dict[str, Any]:
    """Authenticate operator, issue a session token, and mark operator online."""
    clean_user = (username or "").strip()
    conn = get_db()
    try:
        operator = conn.execute("SELECT * FROM operators WHERE username=?", (clean_user,)).fetchone()
    finally:
        conn.close()

    if not operator or not check_password_hash(operator["password"], password or ""):
        raise AuthenticationError("Invalid username or password.")

    if not operator["assigned_pump"]:
        raise AuthenticationError("No pump assigned to your account. Contact admin.")

    token = uuid.uuid4().hex
    now = datetime.now().isoformat()
    with db_transaction() as tx:
        tx.execute(
            "UPDATE operators SET is_online=1, session_token=?, last_login=? WHERE username=?",
            (token, now, clean_user),
        )

    profile = operator.to_dict()
    profile["session_token"] = token
    return profile


def get_operator_by_token(token: str) -> Optional[dict[str, Any]]:
    if not token:
        return None
    conn = get_db()
    try:
        row = conn.execute(
            "SELECT * FROM operators WHERE session_token=? AND is_online=1",
            (token,),
        ).fetchone()
    finally:
        conn.close()
    return row.to_dict() if row else None


def logout_operator_by_token(token: str) -> bool:
    if not token:
        return False
    with db_transaction() as conn:
        op = conn.execute("SELECT username FROM operators WHERE session_token=?", (token,)).fetchone()
        if not op:
            return False
        conn.execute(
            "UPDATE operators SET is_online=0, session_token=NULL, last_logout=? WHERE session_token=?",
            (datetime.now().isoformat(), token),
        )
        return True


def authenticate_admin(username: str, password: str) -> dict[str, Any]:
    """Authenticate admin against DB-stored hashed password."""
    clean_user = (username or "").strip()
    conn = get_db()
    try:
        admin_row = conn.execute("SELECT * FROM admins WHERE username=?", (clean_user,)).fetchone()
    finally:
        conn.close()

    if admin_row and check_password_hash(admin_row["password"], password or ""):
        return {
            "username": clean_user,
            "full_name": admin_row["full_name"] or "Administrator",
        }

    if (
        not IS_PRODUCTION
        and clean_user == ADMIN_USERNAME
        and ADMIN_PASSWORD
        and password == ADMIN_PASSWORD
        and admin_row is None
    ):
        return {"username": clean_user, "full_name": "Administrator"}

    raise AuthenticationError("Invalid admin credentials.")


def reset_vehicle_password(vehicle_id: str, new_password: str) -> dict[str, Any]:
    """Reset a vehicle account password and log notification atomically."""
    clean_vid = (vehicle_id or "").strip().upper()
    if not clean_vid or not new_password:
        raise ValidationError("Vehicle ID and new password are required.")
    if len(new_password) < 6:
        raise ValidationError("Password must be at least 6 characters.")

    with db_transaction() as conn:
        vehicle = conn.execute("SELECT * FROM vehicles WHERE vehicle_id=?", (clean_vid,)).fetchone()
        if not vehicle:
            raise ResourceNotFoundError(f"Vehicle '{clean_vid}' not found.")
        conn.execute(
            "UPDATE vehicles SET password=? WHERE vehicle_id=?",
            (generate_password_hash(new_password), clean_vid),
        )
        log_notification(
            clean_vid,
            vehicle["driver_name"],
            "password_reset",
            f"Password reset by admin for {clean_vid}",
            conn=conn,
        )
    return {"vehicle_id": clean_vid}

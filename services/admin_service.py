"""Admin analytics, operator management, settings, inventory, and export services."""
from __future__ import annotations

import csv
from datetime import datetime
import io
from typing import Any

from werkzeug.security import generate_password_hash

from config import _load_fuel_prices, get_show_inventory, get_total_pumps
from db import db_transaction, get_db
from utils import normalize_json, sanitize
from wallet_service import DuplicateResourceError, ResourceNotFoundError, ValidationError, to_decimal


def get_admin_dashboard_context() -> dict[str, Any]:
    """Aggregate all datasets needed to render the admin dashboard."""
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

    return {
        "requests": fuel_rows,
        "fuel_stats": fuel_stats,
        "cancelled_requests": cancelled_rows,
        "recharges": recharge_rows,
        "recharge_stats": recharge_stats,
        "vehicles": vehicles,
        "fuel_prices": fuel_prices_rows,
        "total_pumps": total_pumps,
        "daily_revenue": daily_revenue,
        "fuel_type_breakdown": fuel_type_breakdown,
        "operator_sales": operator_sales,
        "operators": operators_list,
        "available_pumps": available_pumps,
        "fuel_inventory": fuel_inventory,
        "fuel_orders": fuel_orders,
        "notifications": notifications,
        "show_inventory_to_users": get_show_inventory(),
    }


def get_admin_stats() -> dict[str, Any]:
    """Return JSON-ready aggregate KPI statistics for admin dashboards."""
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

    return normalize_json({"fuel": fuel_stats, "recharges": recharge_stats, "counts": request_counts})


def update_fuel_prices(price_map: dict[str, Any]) -> None:
    """Persist valid positive fuel price updates and refresh in-memory cache."""
    now = datetime.now().isoformat()
    with db_transaction() as conn:
        for key in ("petrol_normal", "petrol_performance", "diesel"):
            raw = price_map.get(key)
            if raw not in (None, ""):
                try:
                    price = to_decimal(raw, "price")
                    if price > 0:
                        conn.execute(
                            "UPDATE fuel_prices SET price_per_litre=?, updated_at=? WHERE fuel_key=?",
                            (price, now, key),
                        )
                except ValidationError:
                    continue
    _load_fuel_prices()


def update_total_pumps(total_pumps_raw: str) -> int:
    if not str(total_pumps_raw).isdigit():
        raise ValidationError("Total pumps must be a positive integer.")
    total_pumps = int(total_pumps_raw)
    if total_pumps < 1:
        raise ValidationError("Total pumps must be at least 1.")
    with db_transaction() as conn:
        conn.execute(
            "UPDATE settings SET value=? WHERE key='total_pumps'",
            (str(total_pumps),),
        )
    return total_pumps


def toggle_inventory_visibility() -> bool:
    with db_transaction() as conn:
        current = conn.execute("SELECT value FROM settings WHERE key='show_inventory_to_users'").fetchone()
        new_val = "0" if (current and str(current["value"]) == "1") else "1"
        conn.execute(
            "UPDATE settings SET value=? WHERE key='show_inventory_to_users'",
            (new_val,),
        )
        return new_val == "1"


def register_operator(*, full_name: str, username: str, password: str, assigned_pump_raw: Any) -> dict[str, Any]:
    clean_name = sanitize(full_name)
    clean_user = sanitize(username)
    if not clean_name or not clean_user or not password or assigned_pump_raw in (None, ""):
        raise ValidationError("All fields are required.")
    if len(clean_user) < 3 or len(clean_user) > 50:
        raise ValidationError("Username must be 3–50 characters.")
    if len(password) < 6:
        raise ValidationError("Password must be at least 6 characters.")
    try:
        assigned_pump = int(assigned_pump_raw)
    except (ValueError, TypeError) as exc:
        raise ValidationError("Invalid pump number.") from exc
    if assigned_pump < 1 or assigned_pump > get_total_pumps():
        raise ValidationError("Invalid pump number.")

    with db_transaction() as conn:
        if conn.execute("SELECT id FROM operators WHERE username=?", (clean_user,)).fetchone():
            raise DuplicateResourceError("Username already taken!")
        if conn.execute("SELECT id FROM operators WHERE assigned_pump=?", (assigned_pump,)).fetchone():
            raise DuplicateResourceError(f"Pump {assigned_pump} is already assigned to another operator.")
        conn.execute(
            "INSERT INTO operators (username, password, full_name, assigned_pump, created_at) VALUES (?,?,?,?,?)",
            (clean_user, generate_password_hash(password), clean_name, assigned_pump, datetime.now().isoformat()),
        )
    return {"username": clean_user, "full_name": clean_name, "assigned_pump": assigned_pump}


def delete_operator(operator_id: int) -> dict[str, Any]:
    with db_transaction() as conn:
        op = conn.execute("SELECT id, full_name FROM operators WHERE id=?", (operator_id,)).fetchone()
        if not op:
            raise ResourceNotFoundError("Operator not found.")
        conn.execute("DELETE FROM operators WHERE id=?", (operator_id,))
        return {"id": operator_id, "full_name": op["full_name"]}


def create_fuel_order(*, fuel_type: str, quantity_raw: Any) -> dict[str, Any]:
    if fuel_type not in ("petrol", "diesel"):
        raise ValidationError("Invalid fuel type.")
    quantity = to_decimal(quantity_raw, "quantity")
    if quantity <= 0:
        raise ValidationError("Quantity must be greater than zero.")
    with db_transaction() as conn:
        conn.execute(
            "INSERT INTO fuel_orders (fuel_type, quantity, order_status, ordered_at) VALUES (?,?,?,?)",
            (fuel_type, quantity, "pending", datetime.now().isoformat()),
        )
    return {"fuel_type": fuel_type, "quantity": quantity}


def build_export_csv(export_type: str = "fuel") -> tuple[str, str]:
    """Return (filename, csv_content) for fuel transactions or recharges."""
    conn = get_db()
    try:
        output = io.StringIO()
        writer = csv.writer(output)
        if export_type == "recharges":
            writer.writerow(["ID", "Vehicle ID", "Driver Name", "Amount", "Date"])
            for r in conn.execute("SELECT * FROM recharges ORDER BY id DESC").fetchall():
                writer.writerow([r["id"], r["vehicle_id"], r["driver_name"], r["amount"], r["created_at"]])
            filename = "recharges_export.csv"
        else:
            writer.writerow([
                "ID", "Vehicle ID", "Driver", "Pump", "Fuel Type", "Variant",
                "Liters", "Amount", "Status", "Payment", "Created", "Updated",
            ])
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
        return filename, output.getvalue()
    finally:
        conn.close()

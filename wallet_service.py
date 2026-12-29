"""Atomic transaction service for wallet, fuel requests, inventory, and reconciliation.

All money and fuel quantities use exact Decimal arithmetic (2 decimal places,
ROUND_HALF_UP) and mutate state strictly inside ``db_transaction()`` with row
locking (``SELECT ... FOR UPDATE`` on PostgreSQL, ``BEGIN IMMEDIATE`` on SQLite)
and conditional state-transition UPDATE guards.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Optional

from db import db_transaction
from utils import log_notification


TWO_DP = Decimal("0.01")


class FuelPayError(Exception):
    """Base domain error for transactional operations."""


class ValidationError(FuelPayError):
    pass


class DuplicateResourceError(FuelPayError):
    pass


class ResourceNotFoundError(FuelPayError):
    pass


class InvalidStateError(FuelPayError):
    pass


class PumpOwnershipError(FuelPayError):
    pass


class InsufficientBalanceError(FuelPayError):
    def __init__(self, required: Decimal, available: Decimal, message: Optional[str] = None):
        self.required = to_decimal(required)
        self.available = to_decimal(available)
        self.deficit = to_decimal(self.required - self.available)
        super().__init__(
            message or f"Insufficient balance: need ₹{self.required:.2f}, available ₹{self.available:.2f}."
        )


class InsufficientStockError(FuelPayError):
    def __init__(self, fuel_type: str, available: Decimal, requested: Decimal):
        self.fuel_type = fuel_type
        self.available = to_decimal(available)
        self.requested = to_decimal(requested)
        super().__init__(
            f"Insufficient fuel stock. Only {self.available:.2f}L of {fuel_type} available."
        )


def to_decimal(value: Any, field_name: str = "amount") -> Decimal:
    """Parse value as finite Decimal rounded to 2 decimal places."""
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValidationError(f"Invalid {field_name}.") from exc
    if not dec.is_finite():
        raise ValidationError(f"Invalid {field_name}.")
    return dec.quantize(TWO_DP, rounding=ROUND_HALF_UP)


def _record_ledger_entry(
    conn,
    *,
    vehicle_id: str,
    tx_type: str,
    direction: str,
    amount: Decimal,
    balance_before: Decimal,
    balance_after: Decimal,
    reference_type: str = "",
    reference_id: Any = "",
    idempotency_key: Optional[str] = None,
    description: str = "",
    created_at: Optional[str] = None,
) -> None:
    ts = created_at or datetime.now().isoformat()
    conn.execute(
        """
        INSERT INTO wallet_transactions
            (vehicle_id, tx_type, direction, amount, balance_before, balance_after,
             reference_type, reference_id, idempotency_key, description, created_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            vehicle_id,
            tx_type,
            direction,
            to_decimal(amount),
            to_decimal(balance_before),
            to_decimal(balance_after),
            reference_type,
            str(reference_id) if reference_id is not None else "",
            idempotency_key or None,
            description,
            ts,
        ),
    )


def register_vehicle(
    *,
    vehicle_id: str,
    driver_name: str,
    phone: str,
    hashed_password: str,
    hashed_pin: str,
    initial_wallet: Any = 0,
) -> dict[str, Any]:
    """Create a vehicle account and record any opening balance in the ledger atomically."""
    opening = to_decimal(initial_wallet, "wallet balance")
    if opening < Decimal("0.00"):
        raise ValidationError("Initial wallet balance cannot be negative.")

    now = datetime.now().isoformat()
    with db_transaction() as conn:
        existing = conn.execute(
            "SELECT id FROM vehicles WHERE vehicle_id=?", (vehicle_id,)
        ).fetchone()
        if existing:
            raise DuplicateResourceError("Vehicle already registered!")

        conn.execute(
            """
            INSERT INTO vehicles
                (vehicle_id, driver_name, phone, password, pin, wallet_balance, created_at)
            VALUES (?,?,?,?,?,?,?)
            """,
            (vehicle_id, driver_name, phone, hashed_password, hashed_pin, opening, now),
        )

        if opening > Decimal("0.00"):
            _record_ledger_entry(
                conn,
                vehicle_id=vehicle_id,
                tx_type="initial_deposit",
                direction="credit",
                amount=opening,
                balance_before=Decimal("0.00"),
                balance_after=opening,
                reference_type="vehicle_registration",
                reference_id=vehicle_id,
                idempotency_key=f"init:{vehicle_id}",
                description=f"Opening wallet balance for {vehicle_id}",
                created_at=now,
            )

        log_notification(
            vehicle_id,
            driver_name,
            "registration",
            f"Vehicle {vehicle_id} registered successfully.",
            conn=conn,
        )

    return {"vehicle_id": vehicle_id, "driver_name": driver_name, "wallet_balance": opening}


@dataclass
class RechargeResult:
    vehicle_id: str
    driver_name: str
    amount: Decimal
    new_balance: Decimal
    duplicate: bool = False


def recharge_wallet(
    *,
    vehicle_id: str,
    amount: Any,
    max_amount: Any = 50000,
    idempotency_key: Optional[str] = None,
) -> RechargeResult:
    """Atomically credit a vehicle wallet with idempotency protection."""
    credit = to_decimal(amount, "recharge amount")
    cap = to_decimal(max_amount, "maximum recharge amount")
    if credit <= Decimal("0.00"):
        raise ValidationError("Recharge amount must be greater than zero.")
    if credit > cap:
        raise ValidationError(f"Maximum recharge is ₹{cap:.2f} at a time.")

    clean_key = (idempotency_key or "").strip() or None
    now = datetime.now().isoformat()

    with db_transaction() as conn:
        lock = conn.lock_clause()
        vehicle = conn.execute(
            f"SELECT vehicle_id, driver_name, wallet_balance FROM vehicles WHERE vehicle_id=? {lock}",
            (vehicle_id,),
        ).fetchone()
        if not vehicle:
            raise ResourceNotFoundError("Vehicle not found.")

        balance_before = to_decimal(vehicle["wallet_balance"])

        # Idempotency guard: if this key was already applied, return current balance cleanly
        if clean_key:
            prior = conn.execute(
                "SELECT id, amount FROM recharges WHERE idempotency_key=?",
                (clean_key,),
            ).fetchone()
            if prior:
                return RechargeResult(
                    vehicle_id=vehicle_id,
                    driver_name=vehicle["driver_name"],
                    amount=to_decimal(prior["amount"]),
                    new_balance=balance_before,
                    duplicate=True,
                )

        # Atomic SQL increment avoids lost updates under concurrent recharges
        conn.execute(
            "UPDATE vehicles SET wallet_balance = wallet_balance + ? WHERE vehicle_id=?",
            (credit, vehicle_id),
        )
        updated = conn.execute(
            "SELECT wallet_balance FROM vehicles WHERE vehicle_id=?",
            (vehicle_id,),
        ).fetchone()
        balance_after = to_decimal(updated["wallet_balance"])

        if conn.is_postgres:
            recharge_row = conn.execute(
                """
                INSERT INTO recharges (vehicle_id, driver_name, amount, idempotency_key, created_at)
                VALUES (?,?,?,?,?) RETURNING id
                """,
                (vehicle_id, vehicle["driver_name"], credit, clean_key, now),
            ).fetchone()
            recharge_id = recharge_row["id"]
        else:
            cur = conn.execute(
                """
                INSERT INTO recharges (vehicle_id, driver_name, amount, idempotency_key, created_at)
                VALUES (?,?,?,?,?)
                """,
                (vehicle_id, vehicle["driver_name"], credit, clean_key, now),
            )
            recharge_id = cur.lastrowid

        _record_ledger_entry(
            conn,
            vehicle_id=vehicle_id,
            tx_type="recharge",
            direction="credit",
            amount=credit,
            balance_before=balance_before,
            balance_after=balance_after,
            reference_type="recharge",
            reference_id=recharge_id,
            idempotency_key=f"recharge:{clean_key}" if clean_key else None,
            description=f"Wallet recharge of ₹{credit:.2f}",
            created_at=now,
        )

        log_notification(
            vehicle_id,
            vehicle["driver_name"],
            "recharge",
            f"Wallet recharged with ₹{credit:.2f}. New balance: ₹{balance_after:.2f}",
            conn=conn,
        )

        return RechargeResult(
            vehicle_id=vehicle_id,
            driver_name=vehicle["driver_name"],
            amount=credit,
            new_balance=balance_after,
            duplicate=False,
        )


def calculate_fuel_order(mode: str, value: Any, price_per_litre: Any) -> tuple[Decimal, Decimal]:
    """Return exact (liters, amount) tuple rounded to 2 decimal places."""
    val = to_decimal(value, "value")
    price = to_decimal(price_per_litre, "fuel price")
    if val <= Decimal("0.00"):
        raise ValidationError("Value must be greater than zero.")
    if price <= Decimal("0.00"):
        raise ValidationError("Invalid fuel price.")

    if mode == "liters":
        liters = val
        amount = to_decimal(liters * price)
    elif mode == "amount":
        amount = val
        liters = to_decimal(amount / price)
    else:
        raise ValidationError("Invalid input mode.")

    if liters <= Decimal("0.00") or amount <= Decimal("0.00"):
        raise ValidationError("Calculated fuel quantity or amount is too small.")
    return liters, amount


def create_fuel_request(
    *,
    vehicle_id: str,
    pump_number: int,
    fuel_type: str,
    fuel_variant: str,
    mode: str,
    value: Any,
    price_per_litre: Any,
) -> dict[str, Any]:
    """Atomically validate balance (minus pending holds) and stock, then insert request."""
    if fuel_type not in ("petrol", "diesel"):
        raise ValidationError("Invalid fuel type.")
    if fuel_variant not in ("normal", "performance"):
        raise ValidationError("Invalid fuel variant.")

    liters, amount = calculate_fuel_order(mode, value, price_per_litre)
    now = datetime.now().isoformat()

    with db_transaction() as conn:
        lock = conn.lock_clause()
        vehicle = conn.execute(
            f"SELECT vehicle_id, driver_name, wallet_balance FROM vehicles WHERE vehicle_id=? {lock}",
            (vehicle_id,),
        ).fetchone()
        if not vehicle:
            raise ResourceNotFoundError("Vehicle not found.")

        inv = conn.execute(
            f"SELECT current_stock FROM fuel_inventory WHERE fuel_type=? {lock}",
            (fuel_type,),
        ).fetchone()
        available_stock = to_decimal(inv["current_stock"]) if inv else Decimal("0.00")
        if liters > available_stock:
            raise InsufficientStockError(fuel_type, available_stock, liters)

        pending_row = conn.execute(
            """
            SELECT COALESCE(SUM(amount), 0) AS pending_total
            FROM fuel_requests
            WHERE vehicle_id=? AND status IN ('pending', 'processing')
            """,
            (vehicle_id,),
        ).fetchone()
        pending_hold = to_decimal(pending_row["pending_total"])
        wallet_balance = to_decimal(vehicle["wallet_balance"])
        available_balance = to_decimal(wallet_balance - pending_hold)

        if available_balance < amount:
            if pending_hold > Decimal("0.00"):
                msg = (
                    f"Insufficient available balance. Wallet: ₹{wallet_balance:.2f}, "
                    f"held in pending requests: ₹{pending_hold:.2f}, "
                    f"available: ₹{available_balance:.2f}, need: ₹{amount:.2f}."
                )
            else:
                deficit = to_decimal(amount - wallet_balance)
                msg = (
                    f"Insufficient wallet balance. Need ₹{amount:.2f} "
                    f"but have ₹{wallet_balance:.2f}. Deficit: ₹{deficit:.2f}"
                )
            raise InsufficientBalanceError(amount, available_balance, msg)

        if conn.is_postgres:
            row = conn.execute(
                """
                INSERT INTO fuel_requests
                    (vehicle_id, pump_number, fuel_type, fuel_variant, input_mode,
                     liters, amount, status, payment_source, operator_name, created_at, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?) RETURNING id
                """,
                (vehicle_id, pump_number, fuel_type, fuel_variant, mode, liters, amount, "pending", None, "", now, now),
            ).fetchone()
            request_id = row["id"]
        else:
            cur = conn.execute(
                """
                INSERT INTO fuel_requests
                    (vehicle_id, pump_number, fuel_type, fuel_variant, input_mode,
                     liters, amount, status, payment_source, operator_name, created_at, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (vehicle_id, pump_number, fuel_type, fuel_variant, mode, liters, amount, "pending", None, "", now, now),
            )
            request_id = cur.lastrowid

        log_notification(
            vehicle_id,
            vehicle["driver_name"],
            "fuel_request",
            f"Fuel request: {liters:.2f}L {fuel_type} ({fuel_variant}) at Pump {pump_number} — ₹{amount:.2f}",
            conn=conn,
        )

        return {
            "id": request_id,
            "vehicle_id": vehicle_id,
            "driver_name": vehicle["driver_name"],
            "pump": pump_number,
            "fuel_type": fuel_type,
            "variant": fuel_variant,
            "liters": liters,
            "amount": amount,
            "time": now,
        }


@dataclass
class DispenseResult:
    request_id: int
    vehicle_id: str
    pump_number: int
    status: str
    payment: str
    cost: Decimal
    previous_balance: Decimal
    new_balance: Decimal
    time: str


def dispense_fuel_request(
    *,
    request_id: int,
    operator_name: str,
    assigned_pump: int,
) -> DispenseResult:
    """Atomically dispense a pending fuel request and debit the wallet with zero race conditions.

    Locking order: fuel_requests -> vehicles -> fuel_inventory (deterministic to prevent deadlocks).
    """
    now = datetime.now().isoformat()
    with db_transaction() as conn:
        lock = conn.lock_clause()
        req = conn.execute(
            f"SELECT * FROM fuel_requests WHERE id=? {lock}",
            (request_id,),
        ).fetchone()
        if not req:
            raise ResourceNotFoundError("Request not found or already processed.")

        if req["status"] != "pending":
            raise InvalidStateError("Request not found or already processed.")

        if int(req["pump_number"]) != int(assigned_pump):
            raise PumpOwnershipError(
                f"This request belongs to Pump {req['pump_number']}, not your assigned Pump {assigned_pump}."
            )

        vehicle = conn.execute(
            f"SELECT vehicle_id, driver_name, wallet_balance FROM vehicles WHERE vehicle_id=? {lock}",
            (req["vehicle_id"],),
        ).fetchone()
        if not vehicle:
            raise ResourceNotFoundError("Vehicle not found.")

        cost = to_decimal(req["amount"])
        liters = to_decimal(req["liters"])
        balance_before = to_decimal(vehicle["wallet_balance"])
        inv_fuel = req["fuel_type"]

        # Atomic conditional balance deduction (protects against any concurrent debit)
        debit_cur = conn.execute(
            """
            UPDATE vehicles
            SET wallet_balance = wallet_balance - ?
            WHERE vehicle_id=? AND wallet_balance >= ?
            """,
            (cost, vehicle["vehicle_id"], cost),
        )

        if debit_cur.rowcount == 1:
            updated_vehicle = conn.execute(
                "SELECT wallet_balance FROM vehicles WHERE vehicle_id=?",
                (vehicle["vehicle_id"],),
            ).fetchone()
            balance_after = to_decimal(updated_vehicle["wallet_balance"])
            payment = "wallet"
            status = "completed"

            # Atomic conditional state transition so request can only complete once
            req_cur = conn.execute(
                """
                UPDATE fuel_requests
                SET status='completed', payment_source='wallet', operator_name=?, updated_at=?
                WHERE id=? AND status='pending'
                """,
                (operator_name, now, request_id),
            )
            if req_cur.rowcount != 1:
                raise InvalidStateError("Request was already processed by another operator.")

            # Lock and deduct inventory cleanly (never below zero)
            conn.execute(
                f"SELECT fuel_type FROM fuel_inventory WHERE fuel_type=? {lock}",
                (inv_fuel,),
            )
            greatest = conn.greatest_zero("current_stock - ?")
            conn.execute(
                f"""
                UPDATE fuel_inventory
                SET current_stock = {greatest}, updated_at = ?
                WHERE fuel_type = ?
                """,
                (liters, now, inv_fuel),
            )

            _record_ledger_entry(
                conn,
                vehicle_id=vehicle["vehicle_id"],
                tx_type="fuel_debit",
                direction="debit",
                amount=cost,
                balance_before=balance_before,
                balance_after=balance_after,
                reference_type="fuel_request",
                reference_id=request_id,
                idempotency_key=f"dispense:{request_id}",
                description=f"Fuel dispensed ({liters:.2f}L {inv_fuel} at Pump {req['pump_number']})",
                created_at=now,
            )

            log_notification(
                vehicle["vehicle_id"],
                vehicle["driver_name"],
                "fuel_dispensed",
                f"Fuel dispensed: ₹{cost:.2f} deducted. Balance: ₹{balance_after:.2f}",
                conn=conn,
            )
        else:
            payment = "none"
            status = "failed"
            balance_after = balance_before

            req_cur = conn.execute(
                """
                UPDATE fuel_requests
                SET status='failed', payment_source='none', operator_name=?, updated_at=?
                WHERE id=? AND status='pending'
                """,
                (operator_name, now, request_id),
            )
            if req_cur.rowcount != 1:
                raise InvalidStateError("Request was already processed by another operator.")

            log_notification(
                vehicle["vehicle_id"],
                vehicle["driver_name"],
                "payment_failed",
                f"Insufficient balance for ₹{cost:.2f}. Wallet: ₹{balance_before:.2f}",
                conn=conn,
            )

        return DispenseResult(
            request_id=request_id,
            vehicle_id=vehicle["vehicle_id"],
            pump_number=int(req["pump_number"]),
            status=status,
            payment=payment,
            cost=cost,
            previous_balance=balance_before,
            new_balance=balance_after,
            time=now,
        )


def cancel_fuel_request(*, request_id: int, vehicle_id: str) -> dict[str, Any]:
    """Atomically cancel a pending fuel request owned by vehicle_id."""
    now = datetime.now().isoformat()
    with db_transaction() as conn:
        lock = conn.lock_clause()
        req = conn.execute(
            f"SELECT id, vehicle_id, pump_number, status FROM fuel_requests WHERE id=? AND vehicle_id=? {lock}",
            (request_id, vehicle_id),
        ).fetchone()
        if not req:
            raise ResourceNotFoundError("Request not found.")
        if req["status"] != "pending":
            raise InvalidStateError("Only pending requests can be cancelled.")

        cur = conn.execute(
            "UPDATE fuel_requests SET status='cancelled', updated_at=? WHERE id=? AND status='pending'",
            (now, request_id),
        )
        if cur.rowcount != 1:
            raise InvalidStateError("Only pending requests can be cancelled.")

        return {
            "request_id": request_id,
            "vehicle_id": vehicle_id,
            "pump": int(req["pump_number"]),
            "time": now,
        }


def reject_fuel_request(*, request_id: int, assigned_pump: int, operator_name: str = "") -> dict[str, Any]:
    """Atomically reject a pending fuel request belonging to operator's assigned pump."""
    now = datetime.now().isoformat()
    with db_transaction() as conn:
        lock = conn.lock_clause()
        req = conn.execute(
            f"SELECT id, vehicle_id, pump_number, amount, status FROM fuel_requests WHERE id=? {lock}",
            (request_id,),
        ).fetchone()
        if not req or req["status"] != "pending":
            raise InvalidStateError("Request not found or already processed.")
        if int(req["pump_number"]) != int(assigned_pump):
            raise PumpOwnershipError(
                f"This request belongs to Pump {req['pump_number']}, not your assigned Pump {assigned_pump}."
            )

        cur = conn.execute(
            """
            UPDATE fuel_requests
            SET status='rejected', payment_source='none', operator_name=?, updated_at=?
            WHERE id=? AND status='pending'
            """,
            (operator_name, now, request_id),
        )
        if cur.rowcount != 1:
            raise InvalidStateError("Request not found or already processed.")

        return {
            "request_id": request_id,
            "vehicle_id": req["vehicle_id"],
            "pump": int(req["pump_number"]),
            "amount": to_decimal(req["amount"]),
            "time": now,
        }


def deliver_fuel_order(order_id: int) -> dict[str, Any]:
    """Atomically mark a pending fuel order delivered and restock inventory once."""
    now = datetime.now().isoformat()
    with db_transaction() as conn:
        lock = conn.lock_clause()
        order = conn.execute(
            f"SELECT * FROM fuel_orders WHERE id=? {lock}",
            (order_id,),
        ).fetchone()
        if not order or order["order_status"] != "pending":
            raise InvalidStateError("Order not found or already delivered.")

        cur = conn.execute(
            "UPDATE fuel_orders SET order_status='delivered', delivered_at=? WHERE id=? AND order_status='pending'",
            (now, order_id),
        )
        if cur.rowcount != 1:
            raise InvalidStateError("Order not found or already delivered.")

        qty = to_decimal(order["quantity"])
        inv = conn.execute(
            f"SELECT current_stock, max_capacity FROM fuel_inventory WHERE fuel_type=? {lock}",
            (order["fuel_type"],),
        ).fetchone()
        if inv:
            new_stock = min(to_decimal(inv["current_stock"]) + qty, to_decimal(inv["max_capacity"]))
            conn.execute(
                "UPDATE fuel_inventory SET current_stock=?, updated_at=? WHERE fuel_type=?",
                (new_stock, now, order["fuel_type"]),
            )
        else:
            new_stock = qty
            conn.execute(
                "INSERT INTO fuel_inventory (fuel_type, current_stock, max_capacity, updated_at) VALUES (?,?,?,?)",
                (order["fuel_type"], qty, Decimal("10000.00"), now),
            )

        return {
            "order_id": order_id,
            "fuel_type": order["fuel_type"],
            "quantity": qty,
            "new_stock": new_stock,
        }


def reconcile_wallet(vehicle_id: str) -> dict[str, Any]:
    """Verify a vehicle's stored wallet balance against its immutable ledger entries."""
    with db_transaction() as conn:
        vehicle = conn.execute(
            "SELECT vehicle_id, wallet_balance FROM vehicles WHERE vehicle_id=?",
            (vehicle_id,),
        ).fetchone()
        if not vehicle:
            raise ResourceNotFoundError("Vehicle not found.")

        agg = conn.execute(
            """
            SELECT
                COALESCE(SUM(CASE WHEN direction='credit' THEN amount ELSE 0 END), 0) AS total_credits,
                COALESCE(SUM(CASE WHEN direction='debit' THEN amount ELSE 0 END), 0) AS total_debits,
                COUNT(*) AS tx_count
            FROM wallet_transactions
            WHERE vehicle_id=?
            """,
            (vehicle_id,),
        ).fetchone()

        stored = to_decimal(vehicle["wallet_balance"])
        credits = to_decimal(agg["total_credits"])
        debits = to_decimal(agg["total_debits"])
        ledger_net = to_decimal(credits - debits)
        discrepancy = to_decimal(stored - ledger_net)

        return {
            "vehicle_id": vehicle_id,
            "stored_balance": float(stored),
            "ledger_credits": float(credits),
            "ledger_debits": float(debits),
            "ledger_balance": float(ledger_net),
            "discrepancy": float(discrepancy),
            "tx_count": int(agg["tx_count"]),
            "consistent": discrepancy == Decimal("0.00"),
        }


def reconcile_all_wallets() -> dict[str, Any]:
    """Audit consistency across every vehicle wallet."""
    conn = None
    with db_transaction() as conn:
        rows = conn.execute(
            """
            SELECT
                v.vehicle_id,
                v.wallet_balance AS stored_balance,
                COALESCE(SUM(CASE WHEN wt.direction='credit' THEN wt.amount ELSE 0 END), 0) AS total_credits,
                COALESCE(SUM(CASE WHEN wt.direction='debit' THEN wt.amount ELSE 0 END), 0) AS total_debits,
                COUNT(wt.id) AS tx_count
            FROM vehicles v
            LEFT JOIN wallet_transactions wt ON wt.vehicle_id = v.vehicle_id
            GROUP BY v.vehicle_id, v.wallet_balance
            ORDER BY v.vehicle_id
            """
        ).fetchall()

    results = []
    mismatches = []
    for r in rows:
        stored = to_decimal(r["stored_balance"])
        credits = to_decimal(r["total_credits"])
        debits = to_decimal(r["total_debits"])
        ledger_net = to_decimal(credits - debits)
        discrepancy = to_decimal(stored - ledger_net)
        item = {
            "vehicle_id": r["vehicle_id"],
            "stored_balance": float(stored),
            "ledger_balance": float(ledger_net),
            "discrepancy": float(discrepancy),
            "tx_count": int(r["tx_count"]),
            "consistent": discrepancy == Decimal("0.00"),
        }
        results.append(item)
        if not item["consistent"]:
            mismatches.append(item)

    return {
        "total_wallets": len(results),
        "consistent_count": len(results) - len(mismatches),
        "mismatch_count": len(mismatches),
        "all_consistent": len(mismatches) == 0,
        "mismatches": mismatches,
        "wallets": results,
    }

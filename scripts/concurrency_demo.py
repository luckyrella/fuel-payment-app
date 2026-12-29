"""Live concurrency proof script against PostgreSQL 16 (or SQLite via DATABASE_URL).

Demonstrates reliable transaction handling under concurrent requests:
1. 20 concurrent wallet recharges -> 0 lost updates, exact total balance.
2. 10 concurrent dispense attempts on the same fuel request -> exactly 1 succeeds, 9 blocked.
3. 8 concurrent payment settlements (verify + webhook race) -> credited exactly once.
4. Full ledger reconciliation verifying stored_balance == SUM(credits) - SUM(debits).

Usage:
    DATABASE_URL=postgresql://fuelpay:fuelpay_dev_password@127.0.0.1:5432/fuelpay \
        python scripts/concurrency_demo.py
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import os
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from werkzeug.security import generate_password_hash  # noqa: E402

import db  # noqa: E402
from payment_service import (  # noqa: E402
    complete_payment_order,
    compute_checkout_signature,
    create_payment_order,
)
from config import SANDBOX_PAYMENT_SECRET  # noqa: E402
from wallet_service import (  # noqa: E402
    InvalidStateError,
    create_fuel_request,
    dispense_fuel_request,
    recharge_wallet,
    reconcile_wallet,
    register_vehicle,
)


def main() -> None:
    db.init_db()
    tag = uuid.uuid4().hex[:4].upper()
    vid = f"TS99{tag[:2]}9999"
    # Ensure valid format: XX00XX0000
    vid = f"MH99ZZ{int(uuid.uuid4().int % 9000 + 1000)}"

    register_vehicle(
        vehicle_id=vid,
        driver_name="Concurrency Demo",
        phone="9999999999",
        hashed_password=generate_password_hash("demo12345"),
        hashed_pin=generate_password_hash("1234"),
        initial_wallet=Decimal("1000.00"),
    )

    backend = "PostgreSQL" if db.is_postgres() else "SQLite"
    print(f"=== FuelPay Concurrency Proof ({backend}) - vehicle {vid} ===")

    # 1. 20 concurrent recharges of INR 50.00 (expected +1000.00 -> 2000.00)
    def _recharge(i: int) -> None:
        recharge_wallet(vehicle_id=vid, amount=Decimal("50.00"), idempotency_key=f"demo-r-{vid}-{i}")

    with ThreadPoolExecutor(max_workers=20) as ex:
        list(ex.map(_recharge, range(20)))
    r1 = reconcile_wallet(vid)
    print(f"[1] 20 concurrent recharges (+50 each): expected=2000.00, actual={r1['stored_balance']:.2f}, consistent={r1['consistent']}")

    # 2. 10 concurrent dispenses of the same INR 750.00 request (expected 1 completed, 9 blocked -> 1250.00)
    req = create_fuel_request(
        vehicle_id=vid,
        pump_number=1,
        fuel_type="petrol",
        fuel_variant="normal",
        mode="amount",
        value=750,
        price_per_litre=100,
    )

    def _dispense(_: int) -> str:
        try:
            return dispense_fuel_request(request_id=req["id"], operator_name="DemoOp", assigned_pump=1).status
        except InvalidStateError:
            return "blocked"

    with ThreadPoolExecutor(max_workers=10) as ex:
        outcomes = list(ex.map(_dispense, range(10)))
    r2 = reconcile_wallet(vid)
    print(
        f"[2] 10 concurrent dispenses (same request): completed={outcomes.count('completed')}, "
        f"blocked={outcomes.count('blocked')}, actual={r2['stored_balance']:.2f}, consistent={r2['consistent']}"
    )

    # 3. 8 concurrent payment verify + webhook settlements (expected 1 credit -> 1650.00)
    order = create_payment_order(vehicle_id=vid, amount=Decimal("400.00"), provider="sandbox")
    pay_id = f"pay_demo_{uuid.uuid4().hex[:10]}"
    sig = compute_checkout_signature(order["order_id"], pay_id, SANDBOX_PAYMENT_SECRET)

    def _settle(i: int) -> bool:
        return complete_payment_order(
            order_id=order["order_id"],
            payment_id=pay_id,
            signature=sig,
            verify_sig=(i % 2 == 0),
            source="checkout" if i % 2 == 0 else "webhook",
        ).already_paid

    with ThreadPoolExecutor(max_workers=8) as ex:
        flags = list(ex.map(_settle, range(8)))
    r3 = reconcile_wallet(vid)
    print(
        f"[3] 8 concurrent verify+webhook settlements: settled={flags.count(False)}, "
        f"deduped={flags.count(True)}, actual={r3['stored_balance']:.2f}, consistent={r3['consistent']}"
    )

    # Clean up demo rows
    with db.db_transaction() as conn:
        conn.execute("DELETE FROM payment_orders WHERE vehicle_id=?", (vid,))
        conn.execute("DELETE FROM wallet_transactions WHERE vehicle_id=?", (vid,))
        conn.execute("DELETE FROM notifications WHERE vehicle_id=?", (vid,))
        conn.execute("DELETE FROM recharges WHERE vehicle_id=?", (vid,))
        conn.execute("DELETE FROM fuel_requests WHERE vehicle_id=?", (vid,))
        conn.execute("DELETE FROM vehicles WHERE vehicle_id=?", (vid,))
    db.close_pool()

    ok = (
        r1["stored_balance"] == 2000.00
        and outcomes.count("completed") == 1
        and r2["stored_balance"] == 1250.00
        and flags.count(False) == 1
        and r3["stored_balance"] == 1650.00
        and r3["consistent"]
    )
    print(f"\nRESULT: {'PASS (0 lost updates, 0 double-spends, 0 double-credits)' if ok else 'FAIL'}")
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()

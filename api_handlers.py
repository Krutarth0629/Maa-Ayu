"""Modular REST API handlers for the Hospital Management System."""

from __future__ import annotations

import json
import math
import sqlite3
from datetime import date, datetime, timedelta
from typing import Any

from db import (
    DEFAULT_CUSTOMIZER_CONFIG,
    clear_clinical_data,
    get_connection,
    get_db_path,
    hash_pin,
    log_audit,
    now_iso,
    restore_sample_data,
    today_iso,
    verify_pin,
)


class APIError(Exception):
    """Structured HTTP error returned cleanly as JSON."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


def rows_to_dicts(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    return [dict(r) for r in rows]


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def next_code(conn: sqlite3.Connection, table: str, column: str, prefix: str, width: int = 4) -> str:
    """Generate sequential human-readable hospital IDs like UHID-0008 or IPD-0004."""
    rows = conn.execute(f"SELECT {column} FROM {table} WHERE {column} LIKE ?", (f"{prefix}%",)).fetchall()
    max_num = 0
    for r in rows:
        val = str(r[0] or "")
        tail = val[len(prefix):]
        digits = "".join(ch for ch in tail if ch.isdigit())
        if digits:
            max_num = max(max_num, int(digits))
    return f"{prefix}{max_num + 1:0{width}d}"


def get_settings_dict(conn: sqlite3.Connection) -> dict[str, str]:
    rows = conn.execute("SELECT key, value FROM settings").fetchall()
    return {r["key"]: r["value"] for r in rows}


def get_customizer_dict(conn: sqlite3.Connection) -> dict[str, Any]:
    settings = get_settings_dict(conn)
    raw = settings.get("app_customizer_json") or ""
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    return DEFAULT_CUSTOMIZER_CONFIG


def _create_invoice_internal(
    conn: sqlite3.Connection,
    patient_id: int | None,
    source_type: str,
    source_id: int | None,
    items: list[dict[str, Any]],
    discount_amount: float = 0.0,
    tax_rate: float = 0.0,
    paid_amount: float = 0.0,
    payment_method: str = "Cash",
    reference_no: str = "",
    notes: str = "",
    invoice_date: str | None = None,
    actor: str = "Hospital Admin",
) -> dict[str, Any]:
    """Internal helper to create an invoice, line items, and optional initial payment inside an active transaction."""
    if not items:
        raise APIError("Invoice must contain at least one line item.")

    idate = invoice_date or today_iso()
    year = idate[:4]
    inv_pref = str((get_customizer_dict(conn).get("defaults") or {}).get("invoice_prefix") or "INV-")
    prefix = f"{inv_pref}{year}-"
    inv_no = next_code(conn, "invoices", "invoice_no", prefix, 3)

    subtotal = 0.0
    normalized_items = []
    for item in items:
        qty = float(item.get("quantity", 1) or 1)
        unit_price = float(item.get("unit_price", 0) or 0)
        line_total = round(qty * unit_price, 2)
        subtotal += line_total
        cogs_amt = round(float(item.get("cogs_amount", 0) or 0), 2)
        normalized_items.append(
            (
                str(item.get("category") or source_type),
                str(item.get("description") or "Hospital Service").strip(),
                qty,
                unit_price,
                line_total,
                cogs_amt,
            )
        )

    subtotal = round(subtotal, 2)
    discount_amount = max(0.0, round(float(discount_amount or 0), 2))
    taxable = max(0.0, subtotal - discount_amount)
    tax_rate = max(0.0, float(tax_rate or 0))
    tax_amount = round(taxable * (tax_rate / 100.0), 2)
    total_amount = round(taxable + tax_amount, 2)
    paid_amount = max(0.0, min(total_amount, round(float(paid_amount or 0), 2)))
    balance_due = round(max(0.0, total_amount - paid_amount), 2)

    if total_amount <= 0 or balance_due == 0:
        status = "Paid"
    elif paid_amount > 0:
        status = "Partial"
    else:
        status = "Unpaid"

    ts = now_iso()
    inv_id = conn.execute(
        """
        INSERT INTO invoices (invoice_no, patient_id, source_type, source_id, invoice_date,
                              subtotal, discount_amount, tax_rate, tax_amount, total_amount,
                              paid_amount, balance_due, status, notes, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            inv_no,
            patient_id,
            source_type,
            source_id,
            idate,
            subtotal,
            discount_amount,
            tax_rate,
            tax_amount,
            total_amount,
            paid_amount,
            balance_due,
            status,
            notes,
            ts,
        ),
    ).lastrowid

    for cat, desc, qty, uprice, ltotal, cogs_amt in normalized_items:
        conn.execute(
            """
            INSERT INTO invoice_items (invoice_id, category, description, quantity, unit_price, total_price, cogs_amount)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (inv_id, cat, desc, qty, uprice, ltotal, cogs_amt),
        )

    if paid_amount > 0:
        conn.execute(
            """
            INSERT INTO payments (invoice_id, payment_date, amount, method, reference_no, notes, created_at)
            VALUES (?, ?, ?, ?, ?, 'Payment at billing', ?)
            """,
            (inv_id, idate, paid_amount, payment_method or "Cash", reference_no, ts),
        )

    log_audit(conn, actor, "CREATE", "Invoice", inv_no, f"Total {total_amount}, Paid {paid_amount} ({source_type})")
    return row_to_dict(conn.execute("SELECT * FROM invoices WHERE id = ?", (inv_id,)).fetchone()) or {}


# ---------- Bootstrap & Auth ----------

def handle_bootstrap(conn: sqlite3.Connection, current_user: dict[str, Any] | None) -> dict[str, Any]:
    settings = get_settings_dict(conn)
    pin_locked = settings.get("pin_lock_enabled", "0") == "1"
    is_authenticated = (not pin_locked) or (current_user is not None)

    if not is_authenticated:
        return {
            "settings": {
                "hospital_name": settings.get("hospital_name", "Hospital Management"),
                "tagline": settings.get("tagline", ""),
                "pin_lock_enabled": "1",
            },
            "locked": True,
            "current_user": None,
        }

    doctors = rows_to_dicts(
        conn.execute(
            "SELECT id, staff_code, name, role, department, specialty, consultation_fee, on_duty FROM staff WHERE active = 1 AND role IN ('Doctor', 'Vaidya', 'Admin') ORDER BY name"
        ).fetchall()
    )
    therapists = rows_to_dicts(
        conn.execute(
            "SELECT id, staff_code, name, role, department, specialty, on_duty FROM staff WHERE active = 1 AND role IN ('Panchakarma Therapist', 'Nurse') ORDER BY name"
        ).fetchall()
    )
    wards = rows_to_dicts(conn.execute("SELECT * FROM wards ORDER BY id").fetchall())
    lab_catalog = rows_to_dicts(conn.execute("SELECT * FROM lab_tests_catalog ORDER BY category, name").fetchall())
    panchakarma_catalog = rows_to_dicts(conn.execute("SELECT * FROM panchakarma_catalog ORDER BY category, name").fetchall())
    reference_books = rows_to_dicts(conn.execute("SELECT * FROM reference_books ORDER BY title").fetchall())
    disease_catalog = rows_to_dicts(
        conn.execute(
            """
            SELECT d.*, COALESCE(b.title, '') AS book_title
            FROM disease_catalog d
            LEFT JOIN reference_books b ON b.id = d.book_id
            ORDER BY d.category, d.name
            """
        ).fetchall()
    )
    medicine_references = rows_to_dicts(
        conn.execute(
            """
            SELECT mr.*, COALESCE(b.title, '') AS book_title
            FROM medicine_references mr
            LEFT JOIN reference_books b ON b.id = mr.book_id
            ORDER BY mr.medicine_type, mr.medicine_name
            """
        ).fetchall()
    )

    return {
        "settings": settings,
        "locked": False,
        "current_user": current_user or {"name": settings.get("director_name", "Vaidya Admin"), "role": "Admin"},
        "doctors": doctors,
        "therapists": therapists,
        "wards": wards,
        "lab_catalog": lab_catalog,
        "panchakarma_catalog": panchakarma_catalog,
        "reference_books": reference_books,
        "disease_catalog": disease_catalog,
        "medicine_references": medicine_references,
    }


def handle_verify_pin(conn: sqlite3.Connection, body: dict[str, Any]) -> dict[str, Any]:
    pin = str(body.get("pin") or "").strip()
    if not pin:
        raise APIError("Please enter a staff PIN.")
    staff_rows = conn.execute(
        "SELECT id, staff_code, name, role, department, pin_hash FROM staff WHERE active = 1 AND pin_hash != ''"
    ).fetchall()
    for row in staff_rows:
        if verify_pin(pin, row["pin_hash"]):
            user = {
                "id": row["id"],
                "staff_code": row["staff_code"],
                "name": row["name"],
                "role": row["role"],
                "department": row["department"],
            }
            log_audit(conn, row["name"], "LOGIN", "Auth", row["staff_code"], f"Unlocked workspace as {row['role']}")
            conn.commit()
            return {"ok": True, "user": user}
    raise APIError("Invalid staff PIN. Please try again.", status=401)


# ---------- Dashboard ----------

def handle_dashboard(conn: sqlite3.Connection) -> dict[str, Any]:
    today = today_iso()
    d_minus_6 = (date.today() - timedelta(days=6)).strftime("%Y-%m-%d")
    in_60_days = (date.today() + timedelta(days=60)).strftime("%Y-%m-%d")

    today_opd_count = conn.execute("SELECT COUNT(*) FROM opd_visits WHERE visit_date = ? AND status != 'Cancelled'", (today,)).fetchone()[0]
    total_patients_count = conn.execute("SELECT COUNT(*) FROM patients").fetchone()[0]
    waiting_opd_count = conn.execute("SELECT COUNT(*) FROM opd_visits WHERE visit_date = ? AND status IN ('Waiting', 'Scheduled')", (today,)).fetchone()[0]
    admitted_count = conn.execute("SELECT COUNT(*) FROM admissions WHERE status = 'Admitted'").fetchone()[0]
    total_beds = conn.execute("SELECT COUNT(*) FROM beds").fetchone()[0]
    available_beds = conn.execute("SELECT COUNT(*) FROM beds WHERE status = 'Available'").fetchone()[0]
    occupied_beds = conn.execute("SELECT COUNT(*) FROM beds WHERE status = 'Occupied'").fetchone()[0]
    occupancy_pct = round((occupied_beds / total_beds) * 100, 1) if total_beds > 0 else 0.0

    today_revenue = conn.execute("SELECT COALESCE(SUM(amount), 0) FROM payments WHERE payment_date = ?", (today,)).fetchone()[0]
    today_expenses = conn.execute("SELECT COALESCE(SUM(amount), 0) FROM expenses WHERE expense_date = ?", (today,)).fetchone()[0]
    pending_dues = conn.execute("SELECT COALESCE(SUM(balance_due), 0) FROM invoices WHERE status IN ('Unpaid', 'Partial')").fetchone()[0]
    pending_lab_count = conn.execute("SELECT COUNT(*) FROM lab_orders WHERE status IN ('Ordered', 'Sample Collected', 'In Progress')").fetchone()[0]
    pending_rx_count = conn.execute("SELECT COUNT(*) FROM prescriptions WHERE dispensed = 0").fetchone()[0]
    low_stock_count = conn.execute("SELECT COUNT(*) FROM medicines WHERE quantity <= reorder_level").fetchone()[0]
    expiring_soon_count = conn.execute("SELECT COUNT(*) FROM medicines WHERE expiry_date != '' AND expiry_date <= ?", (in_60_days,)).fetchone()[0]
    on_duty_staff_count = conn.execute("SELECT COUNT(*) FROM staff WHERE active = 1 AND on_duty = 1").fetchone()[0]
    today_panchakarma_count = conn.execute("SELECT COUNT(*) FROM panchakarma_sessions WHERE session_date = ? AND status != 'Cancelled'", (today,)).fetchone()[0]
    completed_panchakarma_count = conn.execute("SELECT COUNT(*) FROM panchakarma_sessions WHERE session_date = ? AND status = 'Completed'", (today,)).fetchone()[0]
    supplier_dues = conn.execute("SELECT COALESCE(SUM(balance_due), 0) FROM medicine_batches WHERE balance_due > 0").fetchone()[0]
    inventory_valuation = conn.execute("SELECT COALESCE(SUM(MAX(remaining_qty, 0) * purchase_cost), 0) FROM medicine_batches").fetchone()[0]
    in_7_days = (date.today() + timedelta(days=7)).strftime("%Y-%m-%d")
    follow_up_due_count = conn.execute(
        "SELECT COUNT(*) FROM opd_visits WHERE follow_up_date != '' AND follow_up_date <= ? AND status != 'Cancelled'",
        (in_7_days,),
    ).fetchone()[0]

    # 7-day trend
    rev_rows = conn.execute(
        "SELECT payment_date, COALESCE(SUM(amount), 0) AS total FROM payments WHERE payment_date >= ? GROUP BY payment_date",
        (d_minus_6,),
    ).fetchall()
    rev_map = {r["payment_date"]: float(r["total"]) for r in rev_rows}

    exp_rows = conn.execute(
        "SELECT expense_date, COALESCE(SUM(amount), 0) AS total FROM expenses WHERE expense_date >= ? GROUP BY expense_date",
        (d_minus_6,),
    ).fetchall()
    exp_map = {r["expense_date"]: float(r["total"]) for r in exp_rows}

    opd_rows = conn.execute(
        "SELECT visit_date, COUNT(*) AS cnt FROM opd_visits WHERE visit_date >= ? AND status != 'Cancelled' GROUP BY visit_date",
        (d_minus_6,),
    ).fetchall()
    opd_map = {r["visit_date"]: int(r["cnt"]) for r in opd_rows}

    trend_7d = []
    for delta in range(-6, 1):
        d = date.today() + timedelta(days=delta)
        ds = d.strftime("%Y-%m-%d")
        trend_7d.append({
            "date": ds,
            "label": d.strftime("%d %b"),
            "revenue": rev_map.get(ds, 0.0),
            "expenses": exp_map.get(ds, 0.0),
            "opd_count": opd_map.get(ds, 0),
        })

    ward_summary = rows_to_dicts(
        conn.execute(
            """
            SELECT w.id, w.name, w.ward_type, w.daily_rate,
                   COUNT(b.id) AS total_beds,
                   SUM(CASE WHEN b.status = 'Occupied' THEN 1 ELSE 0 END) AS occupied_beds,
                   SUM(CASE WHEN b.status = 'Available' THEN 1 ELSE 0 END) AS available_beds,
                   SUM(CASE WHEN b.status = 'Cleaning' THEN 1 ELSE 0 END) AS cleaning_beds
            FROM wards w
            LEFT JOIN beds b ON b.ward_id = w.id
            GROUP BY w.id
            ORDER BY w.id
            """
        ).fetchall()
    )

    today_opd = rows_to_dicts(
        conn.execute(
            """
            SELECT v.id, v.token_no, v.visit_date, v.department, v.visit_type, v.status, v.chief_complaint,
                   p.id AS patient_id, p.uhid, p.full_name AS patient_name, p.age, p.gender,
                   s.name AS doctor_name
            FROM opd_visits v
            JOIN patients p ON p.id = v.patient_id
            LEFT JOIN staff s ON s.id = v.doctor_id
            WHERE v.visit_date = ?
            ORDER BY v.token_no ASC
            LIMIT 12
            """,
            (today,),
        ).fetchall()
    )

    low_stock_items = rows_to_dicts(
        conn.execute(
            "SELECT id, name, quantity, unit, reorder_level FROM medicines WHERE quantity <= reorder_level ORDER BY quantity ASC LIMIT 6"
        ).fetchall()
    )
    expiring_items = rows_to_dicts(
        conn.execute(
            "SELECT id, name, batch_no, expiry_date, quantity, unit FROM medicines WHERE expiry_date != '' AND expiry_date <= ? ORDER BY expiry_date ASC LIMIT 6",
            (in_60_days,),
        ).fetchall()
    )
    unpaid_invoices = rows_to_dicts(
        conn.execute(
            """
            SELECT i.id, i.invoice_no, i.invoice_date, i.total_amount, i.balance_due, i.status,
                   COALESCE(p.full_name, 'Walk-in') AS patient_name, COALESCE(p.uhid, '') AS uhid
            FROM invoices i
            LEFT JOIN patients p ON p.id = i.patient_id
            WHERE i.status IN ('Unpaid', 'Partial')
            ORDER BY i.id DESC
            LIMIT 6
            """
        ).fetchall()
    )

    today_panchakarma = rows_to_dicts(
        conn.execute(
            """
            SELECT ps.*, p.uhid, p.full_name AS patient_name, t.name AS therapist_name
            FROM panchakarma_sessions ps
            JOIN patients p ON p.id = ps.patient_id
            LEFT JOIN staff t ON t.id = ps.therapist_id
            WHERE ps.session_date = ? AND ps.status != 'Cancelled'
            ORDER BY ps.id ASC
            LIMIT 8
            """,
            (today,),
        ).fetchall()
    )

    recent_patients = rows_to_dicts(
        conn.execute(
            "SELECT id, uhid, full_name, age, gender, phone, city, state, created_at FROM patients ORDER BY id DESC LIMIT 6"
        ).fetchall()
    )

    follow_ups = rows_to_dicts(
        conn.execute(
            """
            SELECT v.id AS visit_id, v.visit_date, v.follow_up_date, v.diagnosis, v.chief_complaint,
                   p.id AS patient_id, p.uhid, p.full_name AS patient_name, p.phone,
                   s.name AS doctor_name
            FROM opd_visits v
            JOIN patients p ON p.id = v.patient_id
            LEFT JOIN staff s ON s.id = v.doctor_id
            WHERE v.follow_up_date != '' AND v.status != 'Cancelled'
            ORDER BY v.follow_up_date ASC, v.id DESC
            LIMIT 8
            """
        ).fetchall()
    )

    return {
        "kpis": {
            "total_patients": total_patients_count,
            "today_opd_count": today_opd_count,
            "waiting_opd_count": waiting_opd_count,
            "admitted_count": admitted_count,
            "total_beds": total_beds,
            "available_beds": available_beds,
            "occupied_beds": occupied_beds,
            "occupancy_pct": occupancy_pct,
            "today_revenue": round(float(today_revenue), 2),
            "today_expenses": round(float(today_expenses), 2),
            "pending_dues": round(float(pending_dues), 2),
            "supplier_dues": round(float(supplier_dues), 2),
            "inventory_valuation": round(float(inventory_valuation), 2),
            "follow_up_due_count": follow_up_due_count,
            "pending_lab_count": pending_lab_count,
            "pending_rx_count": pending_rx_count,
            "low_stock_count": low_stock_count,
            "expiring_soon_count": expiring_soon_count,
            "on_duty_staff_count": on_duty_staff_count,
            "today_panchakarma_count": today_panchakarma_count,
            "completed_panchakarma_count": completed_panchakarma_count,
        },
        "trend_7d": trend_7d,
        "ward_summary": ward_summary,
        "today_opd": today_opd,
        "today_panchakarma": today_panchakarma,
        "recent_patients": recent_patients,
        "follow_ups": follow_ups,
        "alerts": {
            "low_stock": low_stock_items,
            "expiring": expiring_items,
            "unpaid_invoices": unpaid_invoices,
        },
    }


# ---------- Patients & EMR ----------

def handle_list_patients(conn: sqlite3.Connection, q: str = "") -> list[dict[str, Any]]:
    like = f"%{q.strip()}%"
    rows = conn.execute(
        """
        SELECT p.*,
               (SELECT COUNT(*) FROM admissions a WHERE a.patient_id = p.id AND a.status = 'Admitted') AS active_admissions,
               (SELECT COALESCE(SUM(i.balance_due), 0) FROM invoices i WHERE i.patient_id = p.id AND i.status IN ('Unpaid', 'Partial')) AS balance_due,
               (SELECT MAX(v.visit_date) FROM opd_visits v WHERE v.patient_id = p.id) AS last_visit_date
        FROM patients p
        WHERE (? = '' OR p.uhid LIKE ? OR p.full_name LIKE ? OR p.phone LIKE ? OR p.city LIKE ? OR p.referred_by_doctor LIKE ?)
        ORDER BY p.id DESC
        """,
        (q.strip(), like, like, like, like, like),
    ).fetchall()
    return rows_to_dicts(rows)


def handle_create_patient(conn: sqlite3.Connection, body: dict[str, Any], actor: str) -> dict[str, Any]:
    full_name = str(body.get("full_name") or "").strip()
    if not full_name:
        raise APIError("Patient full name is required.")

    customizer = get_customizer_dict(conn)
    defaults = customizer.get("defaults") or {}
    id_prefix = str(defaults.get("patient_id_prefix") or "UHID-")
    default_city = str(defaults.get("default_city") or "")
    default_state = str(defaults.get("default_state") or "")

    uhid = str(body.get("uhid") or "").strip() or next_code(conn, "patients", "uhid", id_prefix, 4)
    ts = now_iso()
    custom_fields = body.get("custom_fields")
    custom_fields_json = json.dumps(custom_fields) if isinstance(custom_fields, dict) else "{}"
    gynec_obj = body.get("gynec_history")
    if isinstance(gynec_obj, dict):
        gynec_json = json.dumps(gynec_obj)
    elif isinstance(body.get("gynec_history_json"), str):
        gynec_json = body["gynec_history_json"]
    else:
        gynec_json = "{}"
    try:
        cur = conn.execute(
            """
            INSERT INTO patients (uhid, full_name, age, dob, gender, blood_group, prakriti, agni, koshtha,
                                  phone, email, address, city, state, emergency_contact, allergies, chronic_conditions,
                                  insurance_provider, insurance_id, notes, gynec_history_json,
                                  referred_by_doctor, previous_hospital, previous_treatment,
                                  custom_fields_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                uhid,
                full_name,
                int(body.get("age") or 0),
                str(body.get("dob") or ""),
                str(body.get("gender") or "Other"),
                str(body.get("blood_group") or ""),
                str(body.get("prakriti") or "Not Assessed"),
                str(body.get("agni") or "Sama"),
                str(body.get("koshtha") or "Madhyama"),
                str(body.get("phone") or ""),
                str(body.get("email") or ""),
                str(body.get("address") or ""),
                str(body.get("city") if body.get("city") is not None else default_city),
                str(body.get("state") if body.get("state") is not None else default_state),
                str(body.get("emergency_contact") or ""),
                str(body.get("allergies") or "None known"),
                str(body.get("chronic_conditions") or "None"),
                str(body.get("insurance_provider") or ""),
                str(body.get("insurance_id") or ""),
                str(body.get("notes") or ""),
                gynec_json,
                str(body.get("referred_by_doctor") or ""),
                str(body.get("previous_hospital") or ""),
                str(body.get("previous_treatment") or ""),
                custom_fields_json,
                ts,
                ts,
            ),
        )
    except sqlite3.IntegrityError as exc:
        raise APIError(f"Patient UHID '{uhid}' already exists.") from exc

    pat_id = cur.lastrowid
    log_audit(conn, actor, "CREATE", "Patient", uhid, f"Registered patient {full_name}")
    conn.commit()
    return row_to_dict(conn.execute("SELECT * FROM patients WHERE id = ?", (pat_id,)).fetchone()) or {}


def handle_get_patient(conn: sqlite3.Connection, patient_id: int) -> dict[str, Any]:
    patient = row_to_dict(conn.execute("SELECT * FROM patients WHERE id = ?", (patient_id,)).fetchone())
    if not patient:
        raise APIError("Patient not found.", status=404)

    opd_visits = rows_to_dicts(
        conn.execute(
            """
            SELECT v.*, s.name AS doctor_name
            FROM opd_visits v
            LEFT JOIN staff s ON s.id = v.doctor_id
            WHERE v.patient_id = ?
            ORDER BY v.visit_date DESC, v.id DESC
            """,
            (patient_id,),
        ).fetchall()
    )
    admissions = rows_to_dicts(
        conn.execute(
            """
            SELECT a.*, b.bed_number, w.name AS ward_name, s.name AS doctor_name
            FROM admissions a
            LEFT JOIN beds b ON b.id = a.bed_id
            LEFT JOIN wards w ON w.id = b.ward_id
            LEFT JOIN staff s ON s.id = a.doctor_id
            WHERE a.patient_id = ?
            ORDER BY a.id DESC
            """,
            (patient_id,),
        ).fetchall()
    )
    prescriptions = rows_to_dicts(
        conn.execute(
            """
            SELECT rx.*, s.name AS doctor_name
            FROM prescriptions rx
            LEFT JOIN staff s ON s.id = rx.doctor_id
            WHERE rx.patient_id = ?
            ORDER BY rx.id DESC
            """,
            (patient_id,),
        ).fetchall()
    )
    for rx in prescriptions:
        rx["items"] = rows_to_dicts(
            conn.execute("SELECT * FROM prescription_items WHERE prescription_id = ?", (rx["id"],)).fetchall()
        )

    lab_orders = rows_to_dicts(
        conn.execute(
            """
            SELECT l.*, s.name AS doctor_name
            FROM lab_orders l
            LEFT JOIN staff s ON s.id = l.doctor_id
            WHERE l.patient_id = ?
            ORDER BY l.id DESC
            """,
            (patient_id,),
        ).fetchall()
    )
    invoices = rows_to_dicts(
        conn.execute(
            "SELECT * FROM invoices WHERE patient_id = ? ORDER BY id DESC",
            (patient_id,),
        ).fetchall()
    )

    totals = conn.execute(
        """
        SELECT COALESCE(SUM(CASE WHEN status != 'Cancelled' THEN total_amount ELSE 0 END), 0) AS total_billed,
               COALESCE(SUM(CASE WHEN status != 'Cancelled' THEN paid_amount ELSE 0 END), 0) AS total_paid,
               COALESCE(SUM(CASE WHEN status IN ('Unpaid', 'Partial') THEN balance_due ELSE 0 END), 0) AS balance_due
        FROM invoices
        WHERE patient_id = ?
        """,
        (patient_id,),
    ).fetchone()

    panchakarma_sessions = rows_to_dicts(
        conn.execute(
            """
            SELECT ps.*, s.name AS therapist_name
            FROM panchakarma_sessions ps
            LEFT JOIN staff s ON s.id = ps.therapist_id
            WHERE ps.patient_id = ?
            ORDER BY ps.session_date DESC, ps.id DESC
            """,
            (patient_id,),
        ).fetchall()
    )

    return {
        "patient": patient,
        "opd_visits": opd_visits,
        "admissions": admissions,
        "prescriptions": prescriptions,
        "panchakarma_sessions": panchakarma_sessions,
        "lab_orders": lab_orders,
        "invoices": invoices,
        "financials": dict(totals),
    }


def handle_update_patient(conn: sqlite3.Connection, patient_id: int, body: dict[str, Any], actor: str) -> dict[str, Any]:
    existing = conn.execute("SELECT * FROM patients WHERE id = ?", (patient_id,)).fetchone()
    if not existing:
        raise APIError("Patient not found.", status=404)

    full_name = str(body.get("full_name") or existing["full_name"]).strip()
    if not full_name:
        raise APIError("Patient full name cannot be empty.")

    custom_fields = body.get("custom_fields")
    custom_fields_json = json.dumps(custom_fields) if isinstance(custom_fields, dict) else existing["custom_fields_json"]
    gynec_obj = body.get("gynec_history")
    if isinstance(gynec_obj, dict):
        gynec_json = json.dumps(gynec_obj)
    elif body.get("gynec_history_json") is not None:
        gynec_json = str(body.get("gynec_history_json"))
    else:
        gynec_json = existing["gynec_history_json"]

    conn.execute(
        """
        UPDATE patients
        SET full_name = ?, age = ?, dob = ?, gender = ?, blood_group = ?, prakriti = ?, agni = ?, koshtha = ?,
            phone = ?, email = ?, address = ?, city = ?, state = ?, emergency_contact = ?, allergies = ?, chronic_conditions = ?,
            insurance_provider = ?, insurance_id = ?, notes = ?, gynec_history_json = ?,
            referred_by_doctor = ?, previous_hospital = ?, previous_treatment = ?,
            custom_fields_json = ?, updated_at = ?
        WHERE id = ?
        """,
        (
            full_name,
            int(body.get("age") if body.get("age") is not None else existing["age"]),
            str(body.get("dob") if body.get("dob") is not None else existing["dob"]),
            str(body.get("gender") or existing["gender"]),
            str(body.get("blood_group") if body.get("blood_group") is not None else existing["blood_group"]),
            str(body.get("prakriti") if body.get("prakriti") is not None else existing["prakriti"]),
            str(body.get("agni") if body.get("agni") is not None else existing["agni"]),
            str(body.get("koshtha") if body.get("koshtha") is not None else existing["koshtha"]),
            str(body.get("phone") if body.get("phone") is not None else existing["phone"]),
            str(body.get("email") if body.get("email") is not None else existing["email"]),
            str(body.get("address") if body.get("address") is not None else existing["address"]),
            str(body.get("city") if body.get("city") is not None else existing["city"]),
            str(body.get("state") if body.get("state") is not None else existing["state"]),
            str(body.get("emergency_contact") if body.get("emergency_contact") is not None else existing["emergency_contact"]),
            str(body.get("allergies") if body.get("allergies") is not None else existing["allergies"]),
            str(body.get("chronic_conditions") if body.get("chronic_conditions") is not None else existing["chronic_conditions"]),
            str(body.get("insurance_provider") if body.get("insurance_provider") is not None else existing["insurance_provider"]),
            str(body.get("insurance_id") if body.get("insurance_id") is not None else existing["insurance_id"]),
            str(body.get("notes") if body.get("notes") is not None else existing["notes"]),
            gynec_json,
            str(body.get("referred_by_doctor") if body.get("referred_by_doctor") is not None else existing["referred_by_doctor"]),
            str(body.get("previous_hospital") if body.get("previous_hospital") is not None else existing["previous_hospital"]),
            str(body.get("previous_treatment") if body.get("previous_treatment") is not None else existing["previous_treatment"]),
            custom_fields_json,
            now_iso(),
            patient_id,
        ),
    )
    log_audit(conn, actor, "UPDATE", "Patient", existing["uhid"], f"Updated profile for {full_name}")
    conn.commit()
    return row_to_dict(conn.execute("SELECT * FROM patients WHERE id = ?", (patient_id,)).fetchone()) or {}


def handle_delete_patient(conn: sqlite3.Connection, patient_id: int, actor: str) -> dict[str, Any]:
    existing = conn.execute("SELECT * FROM patients WHERE id = ?", (patient_id,)).fetchone()
    if not existing:
        raise APIError("Patient not found.", status=404)
    active_adm = conn.execute(
        "SELECT id FROM admissions WHERE patient_id = ? AND status = 'Admitted'", (patient_id,)
    ).fetchone()
    if active_adm:
        raise APIError("Cannot delete a patient with an active inpatient admission. Discharge the patient first.")
    conn.execute("DELETE FROM patients WHERE id = ?", (patient_id,))
    log_audit(conn, actor, "DELETE", "Patient", existing["uhid"], f"Removed patient {existing['full_name']}")
    conn.commit()
    return {"deleted": True}


# ---------- OPD & Consultations ----------

def handle_list_opd(conn: sqlite3.Connection, visit_date: str = "", status: str = "", doctor_id: str = "") -> list[dict[str, Any]]:
    target_date = visit_date or today_iso()
    query = """
        SELECT v.*, p.uhid, p.full_name AS patient_name, p.age, p.gender, p.phone AS patient_phone,
               p.allergies, p.prakriti, p.agni, p.koshtha, p.gynec_history_json,
               COALESCE(NULLIF(v.referred_by_doctor, ''), p.referred_by_doctor) AS effective_referred_by,
               p.previous_hospital, p.previous_treatment AS pat_previous_treatment, s.name AS doctor_name,
               (SELECT rx.id FROM prescriptions rx WHERE rx.opd_visit_id = v.id ORDER BY rx.id DESC LIMIT 1) AS prescription_id
        FROM opd_visits v
        JOIN patients p ON p.id = v.patient_id
        LEFT JOIN staff s ON s.id = v.doctor_id
        WHERE 1 = 1
    """
    params: list[Any] = []
    if target_date != "all":
        query += " AND v.visit_date = ?"
        params.append(target_date)
    if status and status != "all":
        query += " AND v.status = ?"
        params.append(status)
    if doctor_id and doctor_id != "all":
        query += " AND v.doctor_id = ?"
        params.append(int(doctor_id))
    query += " ORDER BY v.visit_date DESC, v.token_no ASC"
    return rows_to_dicts(conn.execute(query, params).fetchall())


def handle_create_opd(conn: sqlite3.Connection, body: dict[str, Any], actor: str) -> dict[str, Any]:
    patient_id = body.get("patient_id")
    if not patient_id:
        raise APIError("Please select a patient.")
    pat = conn.execute("SELECT id, full_name FROM patients WHERE id = ?", (int(patient_id),)).fetchone()
    if not pat:
        raise APIError("Selected patient does not exist.", status=404)

    visit_date = str(body.get("visit_date") or today_iso())
    doctor_id = int(body["doctor_id"]) if body.get("doctor_id") else None
    doctor_row = conn.execute("SELECT name, department, consultation_fee FROM staff WHERE id = ?", (doctor_id,)).fetchone() if doctor_id else None

    max_tok = conn.execute("SELECT COALESCE(MAX(token_no), 0) FROM opd_visits WHERE visit_date = ?", (visit_date,)).fetchone()[0]
    token_no = int(max_tok) + 1

    fee = float(body.get("consultation_fee") if body.get("consultation_fee") not in (None, "") else (doctor_row["consultation_fee"] if doctor_row else 0))
    department = str(body.get("department") or (doctor_row["department"] if doctor_row else "General Medicine"))
    vitals = body.get("vitals") or {}
    if isinstance(vitals, str):
        vitals_json = vitals
    else:
        vitals_json = json.dumps(vitals)

    invoice_id = None
    if body.get("create_invoice", True) and fee > 0:
        paid_now = fee if body.get("paid_now", True) else 0.0
        settings = get_settings_dict(conn)
        tax_rate = float(settings.get("tax_rate") or 0)
        inv = _create_invoice_internal(
            conn=conn,
            patient_id=int(patient_id),
            source_type="OPD",
            source_id=None,
            items=[{
                "category": "OPD",
                "description": f"OPD Consultation - {doctor_row['name'] if doctor_row else department}",
                "quantity": 1,
                "unit_price": fee,
            }],
            tax_rate=tax_rate,
            paid_amount=paid_now,
            payment_method=str(body.get("payment_method") or "Cash"),
            notes=f"OPD Token #{token_no} ({visit_date})",
            invoice_date=visit_date,
            actor=actor,
        )
        invoice_id = inv["id"]

    cur = conn.execute(
        """
        INSERT INTO opd_visits (token_no, visit_date, patient_id, doctor_id, department, visit_type, status,
                                chief_complaint, vitals_json, referred_by_doctor, previous_treatment,
                                consultation_fee, invoice_id, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            token_no,
            visit_date,
            int(patient_id),
            doctor_id,
            department,
            str(body.get("visit_type") or "Consultation"),
            str(body.get("status") or "Waiting"),
            str(body.get("chief_complaint") or ""),
            vitals_json,
            str(body.get("referred_by_doctor") or ""),
            str(body.get("previous_treatment") or ""),
            fee,
            invoice_id,
            now_iso(),
        ),
    )
    visit_id = cur.lastrowid
    if invoice_id:
        conn.execute("UPDATE invoices SET source_id = ? WHERE id = ?", (visit_id, invoice_id))

    log_audit(conn, actor, "CREATE", "OPDVisit", f"T-{token_no}", f"OPD visit for {pat['full_name']}")
    conn.commit()
    return row_to_dict(
        conn.execute(
            """
            SELECT v.*, p.uhid, p.full_name AS patient_name, s.name AS doctor_name
            FROM opd_visits v
            JOIN patients p ON p.id = v.patient_id
            LEFT JOIN staff s ON s.id = v.doctor_id
            WHERE v.id = ?
            """,
            (visit_id,),
        ).fetchone()
    ) or {}


def handle_update_opd(conn: sqlite3.Connection, visit_id: int, body: dict[str, Any], actor: str) -> dict[str, Any]:
    existing = conn.execute("SELECT * FROM opd_visits WHERE id = ?", (visit_id,)).fetchone()
    if not existing:
        raise APIError("OPD visit not found.", status=404)

    vitals = body.get("vitals")
    vitals_json = json.dumps(vitals) if isinstance(vitals, dict) else existing["vitals_json"]
    conn.execute(
        """
        UPDATE opd_visits
        SET status = ?, chief_complaint = ?, vitals_json = ?, diagnosis = ?, clinical_notes = ?, follow_up_date = ?
        WHERE id = ?
        """,
        (
            str(body.get("status") or existing["status"]),
            str(body.get("chief_complaint") if body.get("chief_complaint") is not None else existing["chief_complaint"]),
            vitals_json,
            str(body.get("diagnosis") if body.get("diagnosis") is not None else existing["diagnosis"]),
            str(body.get("clinical_notes") if body.get("clinical_notes") is not None else existing["clinical_notes"]),
            str(body.get("follow_up_date") if body.get("follow_up_date") is not None else existing["follow_up_date"]),
            visit_id,
        ),
    )
    log_audit(conn, actor, "UPDATE", "OPDVisit", visit_id, f"Status={body.get('status', existing['status'])}")
    conn.commit()
    return row_to_dict(conn.execute("SELECT * FROM opd_visits WHERE id = ?", (visit_id,)).fetchone()) or {}


def handle_opd_consult(conn: sqlite3.Connection, visit_id: int, body: dict[str, Any], actor: str) -> dict[str, Any]:
    visit = conn.execute("SELECT * FROM opd_visits WHERE id = ?", (visit_id,)).fetchone()
    if not visit:
        raise APIError("OPD visit not found.", status=404)

    vitals = body.get("vitals")
    vitals_json = json.dumps(vitals) if isinstance(vitals, dict) else visit["vitals_json"]
    ayurved_exam = body.get("ayurved_exam")
    ayurved_exam_json = json.dumps(ayurved_exam) if isinstance(ayurved_exam, dict) else visit["ayurved_exam_json"]
    custom_fields = body.get("custom_fields")
    custom_fields_json = json.dumps(custom_fields) if isinstance(custom_fields, dict) else visit["custom_fields_json"]

    conn.execute(
        """
        UPDATE opd_visits
        SET status = ?, vitals_json = ?, ayurved_exam_json = ?, custom_fields_json = ?, chief_complaint = ?,
            diagnosis = ?, clinical_notes = ?, follow_up_date = ?, referred_by_doctor = ?, previous_treatment = ?
        WHERE id = ?
        """,
        (
            str(body.get("status") or "Completed"),
            vitals_json,
            ayurved_exam_json,
            custom_fields_json,
            str(body.get("chief_complaint") if body.get("chief_complaint") is not None else visit["chief_complaint"]),
            str(body.get("diagnosis") or ""),
            str(body.get("clinical_notes") or ""),
            str(body.get("follow_up_date") or ""),
            str(body.get("referred_by_doctor") if body.get("referred_by_doctor") is not None else visit["referred_by_doctor"]),
            str(body.get("previous_treatment") if body.get("previous_treatment") is not None else visit["previous_treatment"]),
            visit_id,
        ),
    )

    if isinstance(ayurved_exam, dict) and ayurved_exam.get("prakriti"):
        conn.execute(
            "UPDATE patients SET prakriti = ?, agni = COALESCE(NULLIF(?, ''), agni), koshtha = COALESCE(NULLIF(?, ''), koshtha), updated_at = ? WHERE id = ?",
            (str(ayurved_exam.get("prakriti")), str(ayurved_exam.get("agni") or ""), str(ayurved_exam.get("koshtha") or ""), now_iso(), visit["patient_id"]),
        )
    if isinstance(body.get("gynec_history"), dict):
        conn.execute(
            "UPDATE patients SET gynec_history_json = ?, updated_at = ? WHERE id = ?",
            (json.dumps(body["gynec_history"]), now_iso(), visit["patient_id"]),
        )
    if body.get("referred_by_doctor") is not None or body.get("previous_hospital") is not None or body.get("previous_treatment") is not None:
        pat_cur = conn.execute("SELECT referred_by_doctor, previous_hospital, previous_treatment FROM patients WHERE id = ?", (visit["patient_id"],)).fetchone()
        if pat_cur:
            conn.execute(
                "UPDATE patients SET referred_by_doctor = ?, previous_hospital = ?, previous_treatment = ?, updated_at = ? WHERE id = ?",
                (
                    str(body.get("referred_by_doctor") if body.get("referred_by_doctor") is not None else pat_cur["referred_by_doctor"]),
                    str(body.get("previous_hospital") if body.get("previous_hospital") is not None else pat_cur["previous_hospital"]),
                    str(body.get("previous_treatment") if body.get("previous_treatment") is not None else pat_cur["previous_treatment"]),
                    now_iso(),
                    visit["patient_id"],
                ),
            )

    rx_items = body.get("prescription_items") or []
    prescription_id = None
    if rx_items:
        pathya = str(body.get("pathya") or (ayurved_exam.get("pathya") if isinstance(ayurved_exam, dict) else "") or "")
        apathya = str(body.get("apathya") or (ayurved_exam.get("apathya") if isinstance(ayurved_exam, dict) else "") or "")
        rx_cur = conn.execute(
            """
            INSERT INTO prescriptions (opd_visit_id, patient_id, doctor_id, prescribed_at, notes, pathya, apathya, dispensed)
            VALUES (?, ?, ?, ?, ?, ?, ?, 0)
            """,
            (visit_id, visit["patient_id"], visit["doctor_id"], now_iso(), str(body.get("rx_notes") or ""), pathya, apathya),
        )
        prescription_id = rx_cur.lastrowid
        for item in rx_items:
            med_id = int(item["medicine_id"]) if item.get("medicine_id") else None
            med_name = str(item.get("medicine_name") or "").strip()
            if med_id and not med_name:
                mrow = conn.execute("SELECT name FROM medicines WHERE id = ?", (med_id,)).fetchone()
                med_name = mrow["name"] if mrow else "Ayurvedic Formulation"
            if not med_name:
                continue
            conn.execute(
                """
                INSERT INTO prescription_items (prescription_id, medicine_id, medicine_name, dosage, frequency, anupana, duration, quantity, instructions)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    prescription_id,
                    med_id,
                    med_name,
                    str(item.get("dosage") or ""),
                    str(item.get("frequency") or ""),
                    str(item.get("anupana") or ""),
                    str(item.get("duration") or ""),
                    max(1, int(item.get("quantity") or 1)),
                    str(item.get("instructions") or ""),
                ),
            )

    pk_ids = body.get("panchakarma_therapy_ids") or []
    created_pk = []
    for pkid in pk_ids:
        pkrow = conn.execute("SELECT * FROM panchakarma_catalog WHERE id = ?", (int(pkid),)).fetchone()
        if not pkrow:
            continue
        sess_no = next_code(conn, "panchakarma_sessions", "session_no", "PK-", 4)
        sid = conn.execute(
            """
            INSERT INTO panchakarma_sessions (session_no, patient_id, doctor_id, opd_visit_id, therapy_id, therapy_name,
                                              session_date, day_number, total_days, room_name, oil_or_medicine, price, status, notes, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 1, 1, 'Panchakarma Room 1', ?, ?, 'Scheduled', 'Advised during OPD consultation', ?)
            """,
            (sess_no, visit["patient_id"], visit["doctor_id"], visit_id, pkrow["id"], pkrow["name"], today_iso(), pkrow["default_oil"], pkrow["price"], now_iso()),
        ).lastrowid
        created_pk.append(sid)

    lab_test_ids = body.get("lab_test_ids") or []
    created_orders = []
    for tid in lab_test_ids:
        trow = conn.execute("SELECT * FROM lab_tests_catalog WHERE id = ?", (int(tid),)).fetchone()
        if not trow:
            continue
        order_no = next_code(conn, "lab_orders", "order_no", "LAB-", 4)
        params = json.loads(trow["parameters_json"] or "[]")
        res_template = [
            {"name": p.get("name", trow["name"]), "value": "", "unit": p.get("unit", trow["unit"]), "range": p.get("range", trow["reference_range"]), "flag": "Pending"}
            for p in params
        ] or [{"name": trow["name"], "value": "", "unit": trow["unit"], "range": trow["reference_range"], "flag": "Pending"}]
        oid = conn.execute(
            """
            INSERT INTO lab_orders (order_no, patient_id, doctor_id, opd_visit_id, test_id, test_name, price,
                                    priority, status, ordered_at, results_json, overall_flag)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'Routine', 'Ordered', ?, ?, 'Pending')
            """,
            (order_no, visit["patient_id"], visit["doctor_id"], visit_id, trow["id"], trow["name"], trow["price"], now_iso(), json.dumps(res_template)),
        ).lastrowid
        created_orders.append(oid)

    log_audit(conn, actor, "CONSULT", "OPDVisit", visit_id, f"Saved Ayurvedic consultation; Rx={prescription_id}, PK={len(created_pk)}, Labs={len(created_orders)}")
    conn.commit()
    return {"ok": True, "visit_id": visit_id, "prescription_id": prescription_id, "panchakarma_session_ids": created_pk, "lab_order_ids": created_orders}


def handle_list_prescriptions(conn: sqlite3.Connection, dispensed: str = "", patient_id: str = "") -> list[dict[str, Any]]:
    query = """
        SELECT rx.*, p.uhid, p.full_name AS patient_name, p.age, p.gender, p.phone AS patient_phone,
               s.name AS doctor_name, s.qualification AS doctor_qualification, s.department AS doctor_department
        FROM prescriptions rx
        JOIN patients p ON p.id = rx.patient_id
        LEFT JOIN staff s ON s.id = rx.doctor_id
        WHERE 1 = 1
    """
    params: list[Any] = []
    if dispensed in ("0", "1"):
        query += " AND rx.dispensed = ?"
        params.append(int(dispensed))
    if patient_id:
        query += " AND rx.patient_id = ?"
        params.append(int(patient_id))
    query += " ORDER BY rx.id DESC"
    rx_list = rows_to_dicts(conn.execute(query, params).fetchall())
    for rx in rx_list:
        rx["items"] = rows_to_dicts(
            conn.execute(
                """
                SELECT pi.*, m.quantity AS stock_available, m.selling_price AS unit_price, m.unit AS stock_unit
                FROM prescription_items pi
                LEFT JOIN medicines m ON m.id = pi.medicine_id
                WHERE pi.prescription_id = ?
                """,
                (rx["id"],),
            ).fetchall()
        )
    return rx_list


def handle_get_prescription(conn: sqlite3.Connection, rx_id: int) -> dict[str, Any]:
    rx = row_to_dict(
        conn.execute(
            """
            SELECT rx.*, p.uhid, p.full_name AS patient_name, p.age, p.gender, p.phone AS patient_phone, p.allergies,
                   p.prakriti, p.agni, p.koshtha, p.gynec_history_json,
                   COALESCE(NULLIF(v.referred_by_doctor, ''), p.referred_by_doctor) AS referred_by_doctor,
                   p.previous_hospital,
                   COALESCE(NULLIF(v.previous_treatment, ''), p.previous_treatment) AS previous_treatment,
                   s.name AS doctor_name, s.qualification AS doctor_qualification, s.department AS doctor_department,
                   v.diagnosis, v.vitals_json, v.ayurved_exam_json, v.follow_up_date
            FROM prescriptions rx
            JOIN patients p ON p.id = rx.patient_id
            LEFT JOIN staff s ON s.id = rx.doctor_id
            LEFT JOIN opd_visits v ON v.id = rx.opd_visit_id
            WHERE rx.id = ?
            """,
            (rx_id,),
        ).fetchone()
    )
    if not rx:
        raise APIError("Prescription not found.", status=404)
    rx["items"] = rows_to_dicts(
        conn.execute(
            """
            SELECT pi.*, m.quantity AS stock_available, m.selling_price AS unit_price
            FROM prescription_items pi
            LEFT JOIN medicines m ON m.id = pi.medicine_id
            WHERE pi.prescription_id = ?
            """,
            (rx_id,),
        ).fetchall()
    )
    return rx


# ---------- IPD, Wards & Beds ----------

def handle_ipd_overview(conn: sqlite3.Connection) -> dict[str, Any]:
    wards = rows_to_dicts(conn.execute("SELECT * FROM wards ORDER BY id").fetchall())
    beds = rows_to_dicts(
        conn.execute(
            """
            SELECT b.*, w.name AS ward_name, w.ward_type, w.daily_rate,
                   a.ipd_no, a.patient_id, a.admitted_at, a.provisional_diagnosis, a.advance_amount,
                   p.uhid, p.full_name AS patient_name, p.age, p.gender, p.phone AS patient_phone,
                   s.name AS doctor_name
            FROM beds b
            JOIN wards w ON w.id = b.ward_id
            LEFT JOIN admissions a ON a.id = b.current_admission_id AND a.status = 'Admitted'
            LEFT JOIN patients p ON p.id = a.patient_id
            LEFT JOIN staff s ON s.id = a.doctor_id
            ORDER BY w.id, b.bed_number
            """
        ).fetchall()
    )

    now_dt = datetime.now()
    for b in beds:
        if b.get("admitted_at"):
            try:
                adm_dt = datetime.strptime(b["admitted_at"], "%Y-%m-%d %H:%M:%S")
                days = max(1, math.ceil((now_dt - adm_dt).total_seconds() / 86400))
            except ValueError:
                days = 1
            b["stay_days"] = days
        else:
            b["stay_days"] = 0

    beds_by_ward: dict[int, list[dict[str, Any]]] = {}
    for b in beds:
        beds_by_ward.setdefault(b["ward_id"], []).append(b)
    for w in wards:
        w["beds"] = beds_by_ward.get(w["id"], [])

    recent_discharges = rows_to_dicts(
        conn.execute(
            """
            SELECT a.*, p.uhid, p.full_name AS patient_name, s.name AS doctor_name, b.bed_number, w.name AS ward_name
            FROM admissions a
            JOIN patients p ON p.id = a.patient_id
            LEFT JOIN staff s ON s.id = a.doctor_id
            LEFT JOIN beds b ON b.id = a.bed_id
            LEFT JOIN wards w ON w.id = b.ward_id
            WHERE a.status = 'Discharged'
            ORDER BY a.id DESC
            LIMIT 15
            """
        ).fetchall()
    )

    return {"wards": wards, "recent_discharges": recent_discharges}


def handle_create_ward(conn: sqlite3.Connection, body: dict[str, Any], actor: str) -> dict[str, Any]:
    name = str(body.get("name") or "").strip()
    if not name:
        raise APIError("Ward name is required.")
    try:
        cur = conn.execute(
            "INSERT INTO wards (name, ward_type, floor, daily_rate, description) VALUES (?, ?, ?, ?, ?)",
            (
                name,
                str(body.get("ward_type") or "General"),
                str(body.get("floor") or "Ground Floor"),
                float(body.get("daily_rate") or 1200),
                str(body.get("description") or ""),
            ),
        )
    except sqlite3.IntegrityError as exc:
        raise APIError(f"Ward '{name}' already exists.") from exc
    wid = cur.lastrowid
    bed_prefix = str(body.get("bed_prefix") or "").strip()
    bed_count = int(body.get("bed_count") or 0)
    if bed_prefix and bed_count > 0:
        for idx in range(1, bed_count + 1):
            conn.execute(
                "INSERT OR IGNORE INTO beds (ward_id, bed_number, status) VALUES (?, ?, 'Available')",
                (wid, f"{bed_prefix}-{idx:02d}"),
            )
    log_audit(conn, actor, "CREATE", "Ward", wid, f"Created ward {name}")
    conn.commit()
    return row_to_dict(conn.execute("SELECT * FROM wards WHERE id = ?", (wid,)).fetchone()) or {}


def handle_create_bed(conn: sqlite3.Connection, body: dict[str, Any], actor: str) -> dict[str, Any]:
    ward_id = body.get("ward_id")
    bed_number = str(body.get("bed_number") or "").strip()
    if not ward_id or not bed_number:
        raise APIError("Ward and Bed Number are required.")
    try:
        cur = conn.execute(
            "INSERT INTO beds (ward_id, bed_number, status) VALUES (?, ?, 'Available')",
            (int(ward_id), bed_number),
        )
    except sqlite3.IntegrityError as exc:
        raise APIError(f"Bed number '{bed_number}' already exists.") from exc
    log_audit(conn, actor, "CREATE", "Bed", bed_number, f"Added bed to ward {ward_id}")
    conn.commit()
    return row_to_dict(conn.execute("SELECT * FROM beds WHERE id = ?", (cur.lastrowid,)).fetchone()) or {}


def handle_update_bed_status(conn: sqlite3.Connection, bed_id: int, body: dict[str, Any], actor: str) -> dict[str, Any]:
    bed = conn.execute("SELECT * FROM beds WHERE id = ?", (bed_id,)).fetchone()
    if not bed:
        raise APIError("Bed not found.", status=404)
    if bed["status"] == "Occupied" and bed["current_admission_id"]:
        raise APIError("Cannot manually change status of an occupied bed. Discharge or transfer the patient first.")
    new_status = str(body.get("status") or "Available")
    if new_status not in ("Available", "Cleaning", "Maintenance", "Reserved"):
        raise APIError("Invalid bed status.")
    conn.execute("UPDATE beds SET status = ? WHERE id = ?", (new_status, bed_id))
    log_audit(conn, actor, "UPDATE", "Bed", bed["bed_number"], f"Status -> {new_status}")
    conn.commit()
    return row_to_dict(conn.execute("SELECT * FROM beds WHERE id = ?", (bed_id,)).fetchone()) or {}


def handle_admit_patient(conn: sqlite3.Connection, body: dict[str, Any], actor: str) -> dict[str, Any]:
    patient_id = body.get("patient_id")
    bed_id = body.get("bed_id")
    if not patient_id or not bed_id:
        raise APIError("Patient and Bed selection are required for admission.")

    pat = conn.execute("SELECT id, full_name FROM patients WHERE id = ?", (int(patient_id),)).fetchone()
    if not pat:
        raise APIError("Patient not found.", status=404)
    already = conn.execute("SELECT ipd_no FROM admissions WHERE patient_id = ? AND status = 'Admitted'", (int(patient_id),)).fetchone()
    if already:
        raise APIError(f"Patient is already admitted under {already['ipd_no']}.")

    bed = conn.execute(
        "SELECT b.*, w.name AS ward_name FROM beds b JOIN wards w ON w.id = b.ward_id WHERE b.id = ?",
        (int(bed_id),),
    ).fetchone()
    if not bed:
        raise APIError("Selected bed not found.", status=404)
    if bed["status"] not in ("Available", "Reserved"):
        raise APIError(f"Bed {bed['bed_number']} is currently '{bed['status']}' and cannot be assigned.")

    ipd_no = next_code(conn, "admissions", "ipd_no", "IPD-", 4)
    doctor_id = int(body["doctor_id"]) if body.get("doctor_id") else None
    advance = max(0.0, float(body.get("advance_amount") or 0))
    admitted_at = str(body.get("admitted_at") or now_iso())

    adm_id = conn.execute(
        """
        INSERT INTO admissions (ipd_no, patient_id, bed_id, doctor_id, admitted_at, status,
                                admission_reason, provisional_diagnosis, advance_amount, created_at)
        VALUES (?, ?, ?, ?, ?, 'Admitted', ?, ?, ?, ?)
        """,
        (
            ipd_no,
            int(patient_id),
            int(bed_id),
            doctor_id,
            admitted_at,
            str(body.get("admission_reason") or ""),
            str(body.get("provisional_diagnosis") or ""),
            advance,
            now_iso(),
        ),
    ).lastrowid

    conn.execute("UPDATE beds SET status = 'Occupied', current_admission_id = ? WHERE id = ?", (adm_id, int(bed_id)))

    if advance > 0:
        _create_invoice_internal(
            conn=conn,
            patient_id=int(patient_id),
            source_type="IPD",
            source_id=adm_id,
            items=[{
                "category": "IPD Advance",
                "description": f"IPD Admission Advance Deposit ({ipd_no} - Bed {bed['bed_number']})",
                "quantity": 1,
                "unit_price": advance,
            }],
            paid_amount=advance,
            payment_method=str(body.get("payment_method") or "Cash"),
            notes=f"Admission advance for {ipd_no}",
            actor=actor,
        )

    log_audit(conn, actor, "ADMIT", "Admission", ipd_no, f"Admitted {pat['full_name']} to {bed['bed_number']}")
    conn.commit()
    return row_to_dict(conn.execute("SELECT * FROM admissions WHERE id = ?", (adm_id,)).fetchone()) or {}


def handle_get_admission(conn: sqlite3.Connection, adm_id: int) -> dict[str, Any]:
    adm = row_to_dict(
        conn.execute(
            """
            SELECT a.*, p.uhid, p.full_name AS patient_name, p.age, p.gender, p.blood_group, p.phone AS patient_phone,
                   p.allergies, p.chronic_conditions,
                   b.bed_number, b.ward_id, w.name AS ward_name, w.ward_type, w.daily_rate,
                   s.name AS doctor_name, s.department AS doctor_department
            FROM admissions a
            JOIN patients p ON p.id = a.patient_id
            LEFT JOIN beds b ON b.id = a.bed_id
            LEFT JOIN wards w ON w.id = b.ward_id
            LEFT JOIN staff s ON s.id = a.doctor_id
            WHERE a.id = ?
            """,
            (adm_id,),
        ).fetchone()
    )
    if not adm:
        raise APIError("Admission record not found.", status=404)

    end_dt = datetime.now()
    if adm.get("discharged_at"):
        try:
            end_dt = datetime.strptime(adm["discharged_at"], "%Y-%m-%d %H:%M:%S")
        except ValueError:
            pass
    try:
        start_dt = datetime.strptime(adm["admitted_at"], "%Y-%m-%d %H:%M:%S")
        stay_days = max(1, math.ceil((end_dt - start_dt).total_seconds() / 86400))
    except ValueError:
        stay_days = 1

    notes = rows_to_dicts(
        conn.execute("SELECT * FROM ipd_notes WHERE admission_id = ? ORDER BY id DESC", (adm_id,)).fetchall()
    )
    unbilled_procedures = sum(float(n["charge_amount"] or 0) for n in notes if not n["billed"])
    daily_rate = float(adm.get("daily_rate") or 0)
    est_room_charges = round(stay_days * daily_rate, 2)
    advance_paid = float(adm.get("advance_amount") or 0)

    lab_orders = rows_to_dicts(
        conn.execute("SELECT * FROM lab_orders WHERE admission_id = ? ORDER BY id DESC", (adm_id,)).fetchall()
    )
    invoices = rows_to_dicts(
        conn.execute("SELECT * FROM invoices WHERE source_type = 'IPD' AND source_id = ? ORDER BY id DESC", (adm_id,)).fetchall()
    )

    adm["stay_days"] = stay_days
    adm["est_room_charges"] = est_room_charges
    adm["unbilled_procedures"] = round(unbilled_procedures, 2)
    adm["est_net_balance"] = round(max(0.0, est_room_charges + unbilled_procedures - advance_paid), 2)

    return {
        "admission": adm,
        "notes": notes,
        "lab_orders": lab_orders,
        "invoices": invoices,
    }


def handle_add_ipd_note(conn: sqlite3.Connection, adm_id: int, body: dict[str, Any], actor: str) -> dict[str, Any]:
    adm = conn.execute("SELECT * FROM admissions WHERE id = ?", (adm_id,)).fetchone()
    if not adm:
        raise APIError("Admission record not found.", status=404)
    note_text = str(body.get("notes") or "").strip()
    if not note_text:
        raise APIError("Clinical note text is required.")
    vitals = body.get("vitals") or {}
    vitals_json = json.dumps(vitals) if isinstance(vitals, dict) else "{}"
    charge = max(0.0, float(body.get("charge_amount") or 0))
    cur = conn.execute(
        """
        INSERT INTO ipd_notes (admission_id, recorded_at, note_type, recorded_by, vitals_json, notes, charge_amount, billed)
        VALUES (?, ?, ?, ?, ?, ?, ?, 0)
        """,
        (adm_id, now_iso(), str(body.get("note_type") or "Doctor Round"), str(body.get("recorded_by") or actor), vitals_json, note_text, charge),
    )
    log_audit(conn, actor, "NOTE", "Admission", adm["ipd_no"], f"{body.get('note_type', 'Note')} added")
    conn.commit()
    return row_to_dict(conn.execute("SELECT * FROM ipd_notes WHERE id = ?", (cur.lastrowid,)).fetchone()) or {}


def handle_transfer_bed(conn: sqlite3.Connection, adm_id: int, body: dict[str, Any], actor: str) -> dict[str, Any]:
    adm = conn.execute("SELECT * FROM admissions WHERE id = ? AND status = 'Admitted'", (adm_id,)).fetchone()
    if not adm:
        raise APIError("Active admission not found.", status=404)
    new_bed_id = int(body.get("new_bed_id") or 0)
    new_bed = conn.execute("SELECT * FROM beds WHERE id = ?", (new_bed_id,)).fetchone()
    if not new_bed or new_bed["status"] not in ("Available", "Reserved"):
        raise APIError("Target bed is not available for transfer.")

    old_bed_id = adm["bed_id"]
    if old_bed_id:
        conn.execute("UPDATE beds SET status = 'Cleaning', current_admission_id = NULL WHERE id = ?", (old_bed_id,))
    conn.execute("UPDATE beds SET status = 'Occupied', current_admission_id = ? WHERE id = ?", (adm_id, new_bed_id))
    conn.execute("UPDATE admissions SET bed_id = ? WHERE id = ?", (new_bed_id, adm_id))
    conn.execute(
        "INSERT INTO ipd_notes (admission_id, recorded_at, note_type, recorded_by, notes) VALUES (?, ?, 'Bed Transfer', ?, ?)",
        (adm_id, now_iso(), actor, f"Patient transferred to bed {new_bed['bed_number']}"),
    )
    log_audit(conn, actor, "TRANSFER", "Admission", adm["ipd_no"], f"Transferred to {new_bed['bed_number']}")
    conn.commit()
    return {"ok": True, "new_bed_number": new_bed["bed_number"]}


def handle_discharge_patient(conn: sqlite3.Connection, adm_id: int, body: dict[str, Any], actor: str) -> dict[str, Any]:
    adm = conn.execute(
        """
        SELECT a.*, b.bed_number, w.name AS ward_name, w.daily_rate
        FROM admissions a
        LEFT JOIN beds b ON b.id = a.bed_id
        LEFT JOIN wards w ON w.id = b.ward_id
        WHERE a.id = ? AND a.status = 'Admitted'
        """,
        (adm_id,),
    ).fetchone()
    if not adm:
        raise APIError("Active inpatient admission not found.", status=404)

    discharged_at = now_iso()
    start_dt = datetime.strptime(adm["admitted_at"], "%Y-%m-%d %H:%M:%S")
    end_dt = datetime.strptime(discharged_at, "%Y-%m-%d %H:%M:%S")
    stay_days = int(body.get("stay_days") or max(1, math.ceil((end_dt - start_dt).total_seconds() / 86400)))
    daily_rate = float(adm["daily_rate"] or 0)
    room_total = round(stay_days * daily_rate, 2)

    unbilled_notes = conn.execute(
        "SELECT id, note_type, notes, charge_amount FROM ipd_notes WHERE admission_id = ? AND billed = 0 AND charge_amount > 0",
        (adm_id,),
    ).fetchall()

    extra_charges = body.get("extra_items") or []
    final_invoice = None
    if body.get("generate_final_bill", True):
        items: list[dict[str, Any]] = []
        if room_total > 0:
            items.append({
                "category": "Room & Bed",
                "description": f"{adm['ward_name'] or 'Ward'} ({adm['bed_number']}) - {stay_days} day(s)",
                "quantity": stay_days,
                "unit_price": daily_rate,
            })
        for note in unbilled_notes:
            items.append({
                "category": "IPD Procedure",
                "description": f"{note['note_type']}: {note['notes'][:60]}",
                "quantity": 1,
                "unit_price": float(note["charge_amount"]),
            })
        for ex in extra_charges:
            if float(ex.get("unit_price") or 0) > 0:
                items.append({
                    "category": str(ex.get("category") or "IPD Service"),
                    "description": str(ex.get("description") or "Hospital Service"),
                    "quantity": float(ex.get("quantity") or 1),
                    "unit_price": float(ex.get("unit_price") or 0),
                })

        advance_amt = float(adm["advance_amount"] or 0)
        if advance_amt > 0:
            items.append({
                "category": "Advance Credit",
                "description": f"Less: IPD Advance Already Billed ({adm['ipd_no']})",
                "quantity": 1,
                "unit_price": -advance_amt,
            })

        if items:
            gross_check = sum(float(i["quantity"]) * float(i["unit_price"]) for i in items)
            if gross_check < 0:
                # Advance exceeded total stay cost; record net 0 final settlement
                items.append({
                    "category": "Adjustment",
                    "description": "Excess advance balance retained/refunded at counter",
                    "quantity": 1,
                    "unit_price": abs(gross_check),
                })

            settings = get_settings_dict(conn)
            tax_rate = float(settings.get("tax_rate") or 0)
            final_invoice = _create_invoice_internal(
                conn=conn,
                patient_id=adm["patient_id"],
                source_type="IPD",
                source_id=adm_id,
                items=items,
                discount_amount=float(body.get("discount_amount") or 0),
                tax_rate=tax_rate,
                paid_amount=float(body.get("paid_amount") or 0),
                payment_method=str(body.get("payment_method") or "Cash"),
                notes=f"Final Discharge Settlement for {adm['ipd_no']}",
                actor=actor,
            )

    conn.execute("UPDATE ipd_notes SET billed = 1 WHERE admission_id = ?", (adm_id,))
    conn.execute(
        """
        UPDATE admissions
        SET status = 'Discharged', discharged_at = ?, final_diagnosis = ?, discharge_summary = ?,
            discharge_instructions = ?, discharge_medications = ?, final_invoice_id = ?
        WHERE id = ?
        """,
        (
            discharged_at,
            str(body.get("final_diagnosis") or adm["provisional_diagnosis"]),
            str(body.get("discharge_summary") or ""),
            str(body.get("discharge_instructions") or ""),
            str(body.get("discharge_medications") or ""),
            final_invoice["id"] if final_invoice else None,
            adm_id,
        ),
    )
    if adm["bed_id"]:
        conn.execute("UPDATE beds SET status = 'Cleaning', current_admission_id = NULL WHERE id = ?", (adm["bed_id"],))

    log_audit(conn, actor, "DISCHARGE", "Admission", adm["ipd_no"], "Patient discharged and bed marked for cleaning")
    conn.commit()
    return {"ok": True, "admission_id": adm_id, "final_invoice": final_invoice}


# ---------- Suppliers, Purchase Batches & Pharmacy Inventory (FIFO) ----------

def _resolve_supplier(conn: sqlite3.Connection, supplier_id: Any = None, supplier_name: str = "") -> tuple[int | None, str]:
    if supplier_id:
        srow = conn.execute("SELECT id, name FROM suppliers WHERE id = ?", (int(supplier_id),)).fetchone()
        if not srow:
            raise APIError("Selected supplier not found.", status=404)
        return int(srow["id"]), str(srow["name"])
    clean = str(supplier_name or "").strip()
    if not clean:
        return None, ""
    srow = conn.execute("SELECT id, name FROM suppliers WHERE LOWER(name) = LOWER(?)", (clean,)).fetchone()
    if srow:
        return int(srow["id"]), str(srow["name"])
    cur = conn.execute("INSERT INTO suppliers (name, created_at) VALUES (?, ?)", (clean, now_iso()))
    return int(cur.lastrowid), clean


def _sync_medicine_summary(conn: sqlite3.Connection, med_id: int) -> None:
    med = conn.execute("SELECT * FROM medicines WHERE id = ?", (med_id,)).fetchone()
    if not med:
        return
    active_batches = conn.execute(
        """
        SELECT * FROM medicine_batches
        WHERE medicine_id = ? AND remaining_qty > 0
        ORDER BY received_date ASC, id ASC
        """,
        (med_id,),
    ).fetchall()
    if active_batches:
        total_qty = int(round(sum(float(b["remaining_qty"] or 0) for b in active_batches)))
        oldest = active_batches[0]
        newest = active_batches[-1]
        expiries = sorted(b["expiry_date"] for b in active_batches if b["expiry_date"])
        exp_date = expiries[0] if expiries else (med["expiry_date"] or "")
        sprice = float(newest["selling_price"] or 0) or float(med["selling_price"] or 0)
        sup_name = (newest["supplier_name"] or med["supplier"] or "").strip()
        conn.execute(
            """
            UPDATE medicines
            SET quantity = ?, batch_no = ?, expiry_date = ?, purchase_price = ?, selling_price = ?, supplier = ?, updated_at = ?
            WHERE id = ?
            """,
            (total_qty, oldest["batch_no"], exp_date, float(oldest["purchase_cost"] or 0), sprice, sup_name, now_iso(), med_id),
        )
    else:
        conn.execute("UPDATE medicines SET quantity = 0, updated_at = ? WHERE id = ?", (now_iso(), med_id))


def handle_list_suppliers(conn: sqlite3.Connection, q: str = "") -> list[dict[str, Any]]:
    like = f"%{q.strip()}%"
    rows = conn.execute(
        """
        SELECT s.*,
               COUNT(DISTINCT b.id) AS batch_count,
               COALESCE(SUM(b.total_cost), 0) AS total_purchased,
               COALESCE(SUM(b.paid_amount), 0) AS total_paid,
               COALESCE(SUM(b.balance_due), 0) AS balance_due
        FROM suppliers s
        LEFT JOIN medicine_batches b ON b.supplier_id = s.id OR (b.supplier_id IS NULL AND LOWER(b.supplier_name) = LOWER(s.name))
        WHERE (? = '' OR s.name LIKE ? OR s.phone LIKE ? OR s.gst_no LIKE ?)
        GROUP BY s.id
        ORDER BY s.name ASC
        """,
        (q.strip(), like, like, like),
    ).fetchall()
    return rows_to_dicts(rows)


def handle_create_supplier(conn: sqlite3.Connection, body: dict[str, Any], actor: str) -> dict[str, Any]:
    name = str(body.get("name") or "").strip()
    if not name:
        raise APIError("Supplier name is required.")
    try:
        cur = conn.execute(
            """
            INSERT INTO suppliers (name, phone, email, address, gst_no, notes, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                name,
                str(body.get("phone") or "").strip(),
                str(body.get("email") or "").strip(),
                str(body.get("address") or "").strip(),
                str(body.get("gst_no") or "").strip(),
                str(body.get("notes") or "").strip(),
                now_iso(),
            ),
        )
    except sqlite3.IntegrityError as exc:
        raise APIError(f"Supplier '{name}' already exists.") from exc
    sid = cur.lastrowid
    log_audit(conn, actor, "CREATE", "Supplier", sid, f"Added supplier {name}")
    conn.commit()
    return row_to_dict(conn.execute("SELECT * FROM suppliers WHERE id = ?", (sid,)).fetchone()) or {}


def handle_update_supplier(conn: sqlite3.Connection, supplier_id: int, body: dict[str, Any], actor: str) -> dict[str, Any]:
    existing = conn.execute("SELECT * FROM suppliers WHERE id = ?", (supplier_id,)).fetchone()
    if not existing:
        raise APIError("Supplier not found.", status=404)
    name = str(body.get("name") or existing["name"]).strip()
    try:
        conn.execute(
            """
            UPDATE suppliers
            SET name = ?, phone = ?, email = ?, address = ?, gst_no = ?, notes = ?
            WHERE id = ?
            """,
            (
                name,
                str(body.get("phone") if body.get("phone") is not None else existing["phone"]),
                str(body.get("email") if body.get("email") is not None else existing["email"]),
                str(body.get("address") if body.get("address") is not None else existing["address"]),
                str(body.get("gst_no") if body.get("gst_no") is not None else existing["gst_no"]),
                str(body.get("notes") if body.get("notes") is not None else existing["notes"]),
                supplier_id,
            ),
        )
    except sqlite3.IntegrityError as exc:
        raise APIError(f"Supplier '{name}' already exists.") from exc
    conn.execute("UPDATE medicine_batches SET supplier_name = ? WHERE supplier_id = ?", (name, supplier_id))
    log_audit(conn, actor, "UPDATE", "Supplier", supplier_id, f"Updated supplier {name}")
    conn.commit()
    return row_to_dict(conn.execute("SELECT * FROM suppliers WHERE id = ?", (supplier_id,)).fetchone()) or {}


def handle_delete_supplier(conn: sqlite3.Connection, supplier_id: int, actor: str) -> dict[str, Any]:
    existing = conn.execute("SELECT * FROM suppliers WHERE id = ?", (supplier_id,)).fetchone()
    if not existing:
        raise APIError("Supplier not found.", status=404)
    conn.execute("DELETE FROM suppliers WHERE id = ?", (supplier_id,))
    log_audit(conn, actor, "DELETE", "Supplier", supplier_id, f"Deleted supplier {existing['name']}")
    conn.commit()
    return {"deleted": True}


def handle_list_supplier_payments(conn: sqlite3.Connection, supplier_id: int | None = None) -> list[dict[str, Any]]:
    query = """
        SELECT sp.*, COALESCE(s.name, '') AS supplier_name,
               COALESCE(b.batch_no, '') AS batch_no, COALESCE(b.invoice_ref, '') AS invoice_ref
        FROM supplier_payments sp
        LEFT JOIN suppliers s ON s.id = sp.supplier_id
        LEFT JOIN medicine_batches b ON b.id = sp.batch_id
        WHERE (? IS NULL OR sp.supplier_id = ?)
        ORDER BY sp.id DESC
        LIMIT 100
    """
    return rows_to_dicts(conn.execute(query, (supplier_id, supplier_id)).fetchall())


def handle_pay_supplier(conn: sqlite3.Connection, body: dict[str, Any], actor: str) -> dict[str, Any]:
    amount = round(float(body.get("amount") or 0), 2)
    if amount <= 0:
        raise APIError("Payment amount must be greater than zero.")
    batch_id = int(body["batch_id"]) if body.get("batch_id") else None
    supplier_id = int(body["supplier_id"]) if body.get("supplier_id") else None
    method = str(body.get("method") or "Bank Transfer")
    ref_no = str(body.get("reference_no") or "")
    pdate = str(body.get("payment_date") or today_iso())
    notes = str(body.get("notes") or "")
    ts = now_iso()

    if batch_id:
        batches = conn.execute("SELECT * FROM medicine_batches WHERE id = ?", (batch_id,)).fetchall()
        if not batches:
            raise APIError("Purchase batch not found.", status=404)
        supplier_id = supplier_id or batches[0]["supplier_id"]
    elif supplier_id:
        batches = conn.execute(
            "SELECT * FROM medicine_batches WHERE supplier_id = ? AND balance_due > 0 ORDER BY received_date ASC, id ASC",
            (supplier_id,),
        ).fetchall()
    else:
        raise APIError("Select a supplier or purchase batch to pay.")

    remaining_pay = amount
    applied = 0.0
    for b in batches:
        due = float(b["balance_due"] or 0)
        if due <= 0:
            continue
        take = round(min(due, remaining_pay), 2)
        if take <= 0:
            break
        new_paid = round(float(b["paid_amount"] or 0) + take, 2)
        new_due = round(max(0.0, float(b["total_cost"] or 0) - new_paid), 2)
        conn.execute(
            "UPDATE medicine_batches SET paid_amount = ?, balance_due = ? WHERE id = ?",
            (new_paid, new_due, b["id"]),
        )
        conn.execute(
            """
            INSERT INTO supplier_payments (supplier_id, batch_id, payment_date, amount, method, reference_no, notes, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (supplier_id or b["supplier_id"], b["id"], pdate, take, method, ref_no, notes or f"Settled batch {b['batch_no']}", ts),
        )
        remaining_pay = round(remaining_pay - take, 2)
        applied = round(applied + take, 2)

    if applied <= 0:
        raise APIError("No unpaid supplier balance found to settle.")

    log_audit(conn, actor, "PAY", "Supplier", supplier_id or batch_id or "", f"Paid ₹{applied} to supplier ({method})")
    conn.commit()
    return {"ok": True, "paid_amount": applied, "unapplied": remaining_pay}


def handle_list_medicine_batches(
    conn: sqlite3.Connection,
    med_id: int | None = None,
    supplier_id: int | None = None,
    only_active: bool = False,
) -> list[dict[str, Any]]:
    query = """
        SELECT b.*, m.name AS medicine_name, m.medicine_code, m.unit, m.category,
               COALESCE(s.name, b.supplier_name) AS supplier_display
        FROM medicine_batches b
        JOIN medicines m ON m.id = b.medicine_id
        LEFT JOIN suppliers s ON s.id = b.supplier_id
        WHERE (? IS NULL OR b.medicine_id = ?)
          AND (? IS NULL OR b.supplier_id = ?)
          AND (? = 0 OR b.remaining_qty > 0)
        ORDER BY b.received_date ASC, b.id ASC
    """
    rows = conn.execute(query, (med_id, med_id, supplier_id, supplier_id, 1 if only_active else 0)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["valuation"] = round(max(float(d.get("remaining_qty") or 0), 0.0) * float(d.get("purchase_cost") or 0), 2)
        out.append(d)
    return out


def handle_receive_purchase_batch(conn: sqlite3.Connection, body: dict[str, Any], actor: str) -> dict[str, Any]:
    med_id = body.get("medicine_id")
    if not med_id:
        raise APIError("Please select a medicine.")
    med = conn.execute("SELECT * FROM medicines WHERE id = ?", (int(med_id),)).fetchone()
    if not med:
        raise APIError("Medicine not found.", status=404)

    batch_no = str(body.get("batch_no") or "").strip()
    if not batch_no:
        raise APIError("Batch number is required.")

    qty = int(float(body.get("quantity") or 0))
    if qty <= 0:
        raise APIError("Received quantity must be greater than zero.")

    purchase_cost = max(0.0, round(float(body.get("purchase_cost") if body.get("purchase_cost") is not None else body.get("unit_cost") or 0), 2))
    selling_price = max(0.0, round(float(body.get("selling_price") if body.get("selling_price") is not None else med["selling_price"] or 0), 2))
    expiry_date = str(body.get("expiry_date") or "").strip()
    invoice_ref = str(body.get("invoice_ref") or "").strip()
    rdate = str(body.get("received_date") or today_iso())
    supplier_id, supplier_name = _resolve_supplier(conn, body.get("supplier_id"), str(body.get("supplier_name") or med["supplier"] or ""))

    total_cost = round(qty * purchase_cost, 2)
    if body.get("paid_amount") is not None and str(body.get("paid_amount")).strip() != "":
        paid_amount = max(0.0, min(total_cost, round(float(body.get("paid_amount") or 0), 2)))
    else:
        paid_amount = total_cost if body.get("paid_now", False) else 0.0
    balance_due = round(max(0.0, total_cost - paid_amount), 2)
    ts = now_iso()

    b_id = conn.execute(
        """
        INSERT INTO medicine_batches (medicine_id, supplier_id, supplier_name, batch_no, expiry_date,
                                      qty_received, remaining_qty, purchase_cost, selling_price,
                                      invoice_ref, total_cost, paid_amount, balance_due, received_date, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (med["id"], supplier_id, supplier_name, batch_no, expiry_date, qty, qty, purchase_cost, selling_price, invoice_ref, total_cost, paid_amount, balance_due, rdate, ts),
    ).lastrowid

    new_balance = int(med["quantity"] or 0) + qty
    conn.execute(
        """
        INSERT INTO stock_movements (medicine_id, batch_id, batch_no, movement_type, direction, quantity_delta,
                                     unit_cost, balance_after, reference, actor, notes, created_at)
        VALUES (?, ?, ?, 'Purchase', 'IN', ?, ?, ?, ?, ?, ?, ?)
        """,
        (med["id"], b_id, batch_no, qty, purchase_cost, new_balance, invoice_ref or batch_no, actor, str(body.get("notes") or f"Received from {supplier_name or 'Supplier'}"), ts),
    )

    if paid_amount > 0:
        conn.execute(
            """
            INSERT INTO supplier_payments (supplier_id, batch_id, payment_date, amount, method, reference_no, notes, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (supplier_id, b_id, rdate, paid_amount, str(body.get("payment_method") or "Bank Transfer"), invoice_ref or batch_no, f"Initial payment for batch {batch_no}", ts),
        )

    _sync_medicine_summary(conn, med["id"])
    log_audit(conn, actor, "PURCHASE", "MedicineBatch", batch_no, f"Received {qty} {med['unit']} of {med['name']} @ ₹{purchase_cost}")
    conn.commit()
    return {
        "batch": row_to_dict(conn.execute("SELECT * FROM medicine_batches WHERE id = ?", (b_id,)).fetchone()),
        "medicine": row_to_dict(conn.execute("SELECT * FROM medicines WHERE id = ?", (med["id"],)).fetchone()),
    }


def handle_list_medicines(conn: sqlite3.Connection, q: str = "", filter_mode: str = "all") -> list[dict[str, Any]]:
    today = today_iso()
    in_60 = (date.today() + timedelta(days=60)).strftime("%Y-%m-%d")
    like = f"%{q.strip()}%"
    rows = conn.execute(
        """
        SELECT m.*,
               (SELECT COUNT(*) FROM medicine_batches b WHERE b.medicine_id = m.id AND b.remaining_qty > 0) AS active_batches,
               (SELECT COALESCE(SUM(MAX(b.remaining_qty, 0) * b.purchase_cost), 0) FROM medicine_batches b WHERE b.medicine_id = m.id) AS stock_valuation
        FROM medicines m
        WHERE (? = '' OR m.name LIKE ? OR m.medicine_code LIKE ? OR m.generic_name LIKE ? OR m.batch_no LIKE ? OR m.supplier LIKE ?)
        ORDER BY m.name ASC
        """,
        (q.strip(), like, like, like, like, like),
    ).fetchall()

    items = []
    for r in rows:
        d = dict(r)
        exp = d.get("expiry_date") or ""
        d["is_low"] = d["quantity"] <= d["reorder_level"]
        d["is_expired"] = bool(exp and exp < today)
        d["is_expiring"] = bool(exp and today <= exp <= in_60)
        d["stock_valuation"] = round(float(d.get("stock_valuation") or 0), 2)
        if filter_mode == "low" and not d["is_low"]:
            continue
        if filter_mode == "expiring" and not (d["is_expiring"] or d["is_expired"]):
            continue
        items.append(d)
    return items


def handle_create_medicine(conn: sqlite3.Connection, body: dict[str, Any], actor: str) -> dict[str, Any]:
    name = str(body.get("name") or "").strip()
    if not name:
        raise APIError("Medicine name is required.")
    qty = max(0, int(body.get("quantity") or 0))
    ts = now_iso()
    med_code = str(body.get("medicine_code") or "").strip()
    pcost = max(0.0, float(body.get("purchase_price") or 0))
    sprice = max(0.0, float(body.get("selling_price") or 0))
    bno = str(body.get("batch_no") or "").strip()
    exp = str(body.get("expiry_date") or "")
    supplier_id, supplier_name = _resolve_supplier(conn, body.get("supplier_id"), str(body.get("supplier") or ""))

    cur = conn.execute(
        """
        INSERT INTO medicines (medicine_code, name, generic_name, category, batch_no, expiry_date, quantity, unit,
                               reorder_level, purchase_price, selling_price, supplier, rack_location, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            med_code,
            name,
            str(body.get("generic_name") or ""),
            str(body.get("category") or "Churna"),
            bno,
            exp,
            qty,
            str(body.get("unit") or "Units"),
            max(0, int(body.get("reorder_level") or 20)),
            pcost,
            sprice,
            supplier_name,
            str(body.get("rack_location") or ""),
            ts,
        ),
    )
    med_id = cur.lastrowid
    if not med_code:
        med_code = f"MED-{med_id:03d}"
        conn.execute("UPDATE medicines SET medicine_code = ? WHERE id = ?", (med_code, med_id))

    if qty > 0:
        batch_label = bno or f"OPEN-{med_id:03d}"
        tcost = round(qty * pcost, 2)
        b_id = conn.execute(
            """
            INSERT INTO medicine_batches (medicine_id, supplier_id, supplier_name, batch_no, expiry_date,
                                          qty_received, remaining_qty, purchase_cost, selling_price,
                                          invoice_ref, total_cost, paid_amount, balance_due, received_date, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPENING', ?, ?, 0, ?, ?)
            """,
            (med_id, supplier_id, supplier_name, batch_label, exp, qty, qty, pcost, sprice, tcost, tcost, today_iso(), ts),
        ).lastrowid
        conn.execute(
            """
            INSERT INTO stock_movements (medicine_id, batch_id, batch_no, movement_type, direction, quantity_delta,
                                         unit_cost, balance_after, reference, actor, notes, created_at)
            VALUES (?, ?, ?, 'Purchase', 'IN', ?, ?, ?, ?, ?, 'Added new medicine stock', ?)
            """,
            (med_id, b_id, batch_label, qty, pcost, qty, batch_label, actor, ts),
        )
    log_audit(conn, actor, "CREATE", "Medicine", med_id, f"Added {name} (qty {qty})")
    conn.commit()
    return row_to_dict(conn.execute("SELECT * FROM medicines WHERE id = ?", (med_id,)).fetchone()) or {}


def handle_update_medicine(conn: sqlite3.Connection, med_id: int, body: dict[str, Any], actor: str) -> dict[str, Any]:
    existing = conn.execute("SELECT * FROM medicines WHERE id = ?", (med_id,)).fetchone()
    if not existing:
        raise APIError("Medicine not found.", status=404)
    conn.execute(
        """
        UPDATE medicines
        SET medicine_code = ?, name = ?, generic_name = ?, category = ?, batch_no = ?, expiry_date = ?, unit = ?,
            reorder_level = ?, purchase_price = ?, selling_price = ?, supplier = ?, rack_location = ?, updated_at = ?
        WHERE id = ?
        """,
        (
            str(body.get("medicine_code") if body.get("medicine_code") is not None else existing["medicine_code"]).strip(),
            str(body.get("name") or existing["name"]).strip(),
            str(body.get("generic_name") if body.get("generic_name") is not None else existing["generic_name"]),
            str(body.get("category") or existing["category"]),
            str(body.get("batch_no") if body.get("batch_no") is not None else existing["batch_no"]),
            str(body.get("expiry_date") if body.get("expiry_date") is not None else existing["expiry_date"]),
            str(body.get("unit") or existing["unit"]),
            int(body.get("reorder_level") if body.get("reorder_level") is not None else existing["reorder_level"]),
            float(body.get("purchase_price") if body.get("purchase_price") is not None else existing["purchase_price"]),
            float(body.get("selling_price") if body.get("selling_price") is not None else existing["selling_price"]),
            str(body.get("supplier") if body.get("supplier") is not None else existing["supplier"]),
            str(body.get("rack_location") if body.get("rack_location") is not None else existing["rack_location"]),
            now_iso(),
            med_id,
        ),
    )
    log_audit(conn, actor, "UPDATE", "Medicine", med_id, f"Updated {body.get('name', existing['name'])}")
    conn.commit()
    return row_to_dict(conn.execute("SELECT * FROM medicines WHERE id = ?", (med_id,)).fetchone()) or {}


def handle_restock_medicine(conn: sqlite3.Connection, med_id: int, body: dict[str, Any], actor: str) -> dict[str, Any]:
    med = conn.execute("SELECT * FROM medicines WHERE id = ?", (med_id,)).fetchone()
    if not med:
        raise APIError("Medicine not found.", status=404)
    delta = int(body.get("quantity_delta") or 0)
    if delta == 0:
        raise APIError("Quantity adjustment cannot be zero.")
    new_qty = med["quantity"] + delta
    if new_qty < 0:
        raise APIError(f"Cannot reduce stock below 0 (current stock: {med['quantity']}).")

    mtype = str(body.get("movement_type") or ("Purchase" if delta > 0 else "Adjustment"))
    batch_no = str(body.get("batch_no") or med["batch_no"] or f"ADJ-{med_id:03d}")
    expiry_date = str(body.get("expiry_date") or med["expiry_date"])
    pcost = float(body.get("purchase_price") if body.get("purchase_price") is not None else med["purchase_price"] or 0)
    ts = now_iso()

    if delta > 0:
        supplier_id, supplier_name = _resolve_supplier(conn, None, str(med["supplier"] or ""))
        tcost = round(delta * pcost, 2)
        b_id = conn.execute(
            """
            INSERT INTO medicine_batches (medicine_id, supplier_id, supplier_name, batch_no, expiry_date,
                                          qty_received, remaining_qty, purchase_cost, selling_price,
                                          invoice_ref, total_cost, paid_amount, balance_due, received_date, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
            """,
            (med_id, supplier_id, supplier_name, batch_no, expiry_date, delta, delta, pcost, float(med["selling_price"] or 0), str(body.get("reference") or batch_no), tcost, tcost, today_iso(), ts),
        ).lastrowid
        conn.execute(
            """
            INSERT INTO stock_movements (medicine_id, batch_id, batch_no, movement_type, direction, quantity_delta,
                                         unit_cost, balance_after, reference, actor, notes, created_at)
            VALUES (?, ?, ?, ?, 'IN', ?, ?, ?, ?, ?, ?, ?)
            """,
            (med_id, b_id, batch_no, mtype, delta, pcost, new_qty, str(body.get("reference") or batch_no), actor, str(body.get("notes") or ""), ts),
        )
    else:
        need = abs(delta)
        running_bal = int(med["quantity"])
        active_batches = conn.execute(
            "SELECT * FROM medicine_batches WHERE medicine_id = ? AND remaining_qty > 0 ORDER BY received_date ASC, id ASC",
            (med_id,),
        ).fetchall()
        for b in active_batches:
            if need <= 0:
                break
            take = min(int(b["remaining_qty"]), need)
            if take <= 0:
                continue
            conn.execute("UPDATE medicine_batches SET remaining_qty = remaining_qty - ? WHERE id = ?", (take, b["id"]))
            running_bal -= take
            need -= take
            conn.execute(
                """
                INSERT INTO stock_movements (medicine_id, batch_id, batch_no, movement_type, direction, quantity_delta,
                                             unit_cost, balance_after, reference, actor, notes, created_at)
                VALUES (?, ?, ?, ?, 'OUT', ?, ?, ?, ?, ?, ?, ?)
                """,
                (med_id, b["id"], b["batch_no"], mtype, -take, float(b["purchase_cost"] or pcost), running_bal, str(body.get("reference") or b["batch_no"]), actor, str(body.get("notes") or ""), ts),
            )
        if need > 0:
            running_bal -= need
            conn.execute(
                """
                INSERT INTO stock_movements (medicine_id, batch_no, movement_type, direction, quantity_delta,
                                             unit_cost, balance_after, reference, actor, notes, created_at)
                VALUES (?, ?, ?, 'OUT', ?, ?, ?, ?, ?, ?, ?)
                """,
                (med_id, batch_no, mtype, -need, pcost, running_bal, str(body.get("reference") or batch_no), actor, str(body.get("notes") or ""), ts),
            )

    conn.execute(
        "UPDATE medicines SET quantity = ?, batch_no = ?, expiry_date = ?, updated_at = ? WHERE id = ?",
        (new_qty, batch_no, expiry_date, ts, med_id),
    )
    if body.get("record_expense") and delta > 0:
        exp_amt = round(delta * pcost, 2)
        if exp_amt > 0:
            conn.execute(
                """
                INSERT INTO expenses (expense_date, category, description, vendor, amount, payment_method, reference_no, created_at)
                VALUES (?, 'Medicines & Supplies', ?, ?, ?, ?, ?, ?)
                """,
                (
                    today_iso(),
                    f"Restocked {med['name']} x {delta} {med['unit']}",
                    med["supplier"] or "Pharmacy Supplier",
                    exp_amt,
                    str(body.get("payment_method") or "Cash"),
                    str(body.get("reference") or batch_no),
                    ts,
                ),
            )
    log_audit(conn, actor, "RESTOCK", "Medicine", med_id, f"{med['name']}: {delta:+d} -> {new_qty}")
    conn.commit()
    return row_to_dict(conn.execute("SELECT * FROM medicines WHERE id = ?", (med_id,)).fetchone()) or {}


def handle_dispense_pharmacy(conn: sqlite3.Connection, body: dict[str, Any], actor: str) -> dict[str, Any]:
    items = body.get("items") or []
    if not items:
        raise APIError("Select at least one medicine to dispense.")

    patient_id = int(body["patient_id"]) if body.get("patient_id") else None
    prescription_id = int(body["prescription_id"]) if body.get("prescription_id") else None
    ref_code = f"RX-{prescription_id}" if prescription_id else "OTC-DISPENSE"

    ts = now_iso()
    invoice_lines = []
    total_fifo_cogs = 0.0
    for item in items:
        med_id = int(item["medicine_id"])
        qty = int(item.get("quantity") or 0)
        if qty <= 0:
            raise APIError("Dispense quantity must be greater than zero.")
        med = conn.execute("SELECT * FROM medicines WHERE id = ?", (med_id,)).fetchone()
        if not med:
            raise APIError(f"Medicine ID {med_id} not found.", status=404)
        if med["quantity"] < qty:
            raise APIError(f"Insufficient stock for {med['name']} (available: {med['quantity']}, requested: {qty}).")

        need = qty
        running_bal = int(med["quantity"])
        item_cogs = 0.0
        used_batches = []
        active_batches = conn.execute(
            """
            SELECT * FROM medicine_batches
            WHERE medicine_id = ? AND remaining_qty > 0
            ORDER BY received_date ASC, id ASC
            """,
            (med_id,),
        ).fetchall()

        for b in active_batches:
            if need <= 0:
                break
            avail = int(b["remaining_qty"])
            take = min(avail, need)
            if take <= 0:
                continue
            conn.execute("UPDATE medicine_batches SET remaining_qty = remaining_qty - ? WHERE id = ?", (take, b["id"]))
            running_bal -= take
            need -= take
            ucost = float(b["purchase_cost"] or 0)
            item_cogs += take * ucost
            used_batches.append(f"{b['batch_no']}x{take}")
            conn.execute(
                """
                INSERT INTO stock_movements (medicine_id, batch_id, batch_no, movement_type, direction, quantity_delta,
                                             unit_cost, balance_after, reference, actor, notes, created_at)
                VALUES (?, ?, ?, 'Dispense', 'OUT', ?, ?, ?, ?, ?, ?, ?)
                """,
                (med_id, b["id"], b["batch_no"], -take, ucost, running_bal, ref_code, actor, f"FIFO dispense ({take} {med['unit']})", ts),
            )

        if need > 0:
            running_bal -= need
            ucost = float(med["purchase_price"] or 0)
            item_cogs += need * ucost
            used_batches.append(f"{med['batch_no'] or 'STOCK'}x{need}")
            conn.execute(
                """
                INSERT INTO stock_movements (medicine_id, batch_no, movement_type, direction, quantity_delta,
                                             unit_cost, balance_after, reference, actor, notes, created_at)
                VALUES (?, ?, 'Dispense', 'OUT', ?, ?, ?, ?, ?, 'Pharmacy counter dispense', ?)
                """,
                (med_id, med["batch_no"] or "", -need, ucost, running_bal, ref_code, actor, ts),
            )

        _sync_medicine_summary(conn, med_id)
        item_cogs = round(item_cogs, 2)
        total_fifo_cogs = round(total_fifo_cogs + item_cogs, 2)
        unit_price = float(item.get("unit_price") if item.get("unit_price") is not None else med["selling_price"])
        batch_tag = ", ".join(used_batches) if used_batches else (med["batch_no"] or "")
        invoice_lines.append({
            "category": "Pharmacy",
            "description": f"{med['name']} ({batch_tag})",
            "quantity": qty,
            "unit_price": unit_price,
            "cogs_amount": item_cogs,
        })

    if prescription_id:
        conn.execute("UPDATE prescriptions SET dispensed = 1 WHERE id = ?", (prescription_id,))

    settings = get_settings_dict(conn)
    tax_rate = float(settings.get("tax_rate") or 0)
    total_estimate = sum(l["quantity"] * l["unit_price"] for l in invoice_lines)
    paid_amt = float(body.get("paid_amount")) if body.get("paid_amount") is not None else (total_estimate if body.get("paid_now", True) else 0.0)

    vis = str(body.get("portal_visibility") or "").strip()
    base_notes = str(body.get("notes") or ("Prescription Dispense" if prescription_id else "Pharmacy Sale"))
    inv_notes = f"{base_notes} [{vis}]" if vis else base_notes

    invoice = _create_invoice_internal(
        conn=conn,
        patient_id=patient_id,
        source_type="Pharmacy",
        source_id=prescription_id,
        items=invoice_lines,
        discount_amount=float(body.get("discount_amount") or 0),
        tax_rate=tax_rate,
        paid_amount=paid_amt,
        payment_method=str(body.get("payment_method") or "Cash"),
        notes=inv_notes,
        actor=actor,
    )
    log_audit(conn, actor, "DISPENSE", "Pharmacy", invoice["invoice_no"], f"FIFO Dispensed {len(items)} medicine line(s), COGS ₹{total_fifo_cogs}")
    conn.commit()
    return {"ok": True, "invoice": invoice, "fifo_cogs": total_fifo_cogs}


def handle_list_medicine_returns(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT mr.*, m.name AS medicine_name, m.medicine_code, m.unit,
               COALESCE(p.full_name, 'Walk-in') AS patient_name, COALESCE(p.uhid, '') AS uhid,
               COALESCE(i.invoice_no, '') AS invoice_no
        FROM medicine_returns mr
        JOIN medicines m ON m.id = mr.medicine_id
        LEFT JOIN patients p ON p.id = mr.patient_id
        LEFT JOIN invoices i ON i.id = mr.invoice_id
        ORDER BY mr.id DESC
        LIMIT 150
        """
    ).fetchall()
    return rows_to_dicts(rows)


def handle_return_medicine(conn: sqlite3.Connection, body: dict[str, Any], actor: str) -> dict[str, Any]:
    med_id = body.get("medicine_id")
    if not med_id:
        raise APIError("Please select a medicine to return.")
    med = conn.execute("SELECT * FROM medicines WHERE id = ?", (int(med_id),)).fetchone()
    if not med:
        raise APIError("Medicine not found.", status=404)
    qty = int(float(body.get("quantity") or 0))
    if qty <= 0:
        raise APIError("Returned quantity must be greater than zero.")

    patient_id = int(body["patient_id"]) if body.get("patient_id") else None
    invoice_id = int(body["invoice_id"]) if body.get("invoice_id") else None
    refund_method = str(body.get("refund_method") or "Cash")
    unit_price = max(0.0, float(body.get("unit_price") if body.get("unit_price") is not None else med["selling_price"] or 0))
    if refund_method == "Exchange":
        refund_amount = 0.0
    elif body.get("refund_amount") is not None and str(body.get("refund_amount")).strip() != "":
        refund_amount = max(0.0, round(float(body.get("refund_amount") or 0), 2))
    else:
        refund_amount = round(qty * unit_price, 2)
    reason = str(body.get("reason") or "Patient Return").strip()
    ts = now_iso()

    batch_id = int(body["batch_id"]) if body.get("batch_id") else None
    batch_row = None
    if batch_id:
        batch_row = conn.execute("SELECT * FROM medicine_batches WHERE id = ? AND medicine_id = ?", (batch_id, med["id"])).fetchone()
    if not batch_row and body.get("batch_no"):
        batch_row = conn.execute(
            "SELECT * FROM medicine_batches WHERE medicine_id = ? AND batch_no = ? ORDER BY id DESC LIMIT 1",
            (med["id"], str(body.get("batch_no")).strip()),
        ).fetchone()
    if not batch_row:
        batch_row = conn.execute(
            "SELECT * FROM medicine_batches WHERE medicine_id = ? ORDER BY id DESC LIMIT 1",
            (med["id"],),
        ).fetchone()

    if batch_row:
        batch_id = batch_row["id"]
        batch_no = batch_row["batch_no"]
        ucost = float(batch_row["purchase_cost"] or med["purchase_price"] or 0)
        conn.execute("UPDATE medicine_batches SET remaining_qty = remaining_qty + ? WHERE id = ?", (qty, batch_id))
    else:
        batch_no = str(body.get("batch_no") or med["batch_no"] or f"RET-{med['id']:03d}")
        ucost = float(med["purchase_price"] or 0)
        batch_id = conn.execute(
            """
            INSERT INTO medicine_batches (medicine_id, supplier_name, batch_no, expiry_date, qty_received, remaining_qty,
                                          purchase_cost, selling_price, invoice_ref, total_cost, paid_amount, balance_due, received_date, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'RETURN', ?, ?, 0, ?, ?)
            """,
            (med["id"], med["supplier"] or "", batch_no, med["expiry_date"] or "", qty, qty, ucost, unit_price, round(qty * ucost, 2), round(qty * ucost, 2), today_iso(), ts),
        ).lastrowid

    _sync_medicine_summary(conn, med["id"])
    updated_med = conn.execute("SELECT * FROM medicines WHERE id = ?", (med["id"],)).fetchone()
    new_bal = int(updated_med["quantity"] or 0)

    return_no = next_code(conn, "medicine_returns", "return_no", "RET-", 4)
    ret_id = conn.execute(
        """
        INSERT INTO medicine_returns (return_no, patient_id, invoice_id, medicine_id, batch_id, batch_no,
                                      quantity, unit_price, refund_amount, refund_method, reason, actor, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (return_no, patient_id, invoice_id, med["id"], batch_id, batch_no, qty, unit_price, refund_amount, refund_method, reason, actor, ts),
    ).lastrowid

    conn.execute(
        """
        INSERT INTO stock_movements (medicine_id, batch_id, batch_no, movement_type, direction, quantity_delta,
                                     unit_cost, balance_after, reference, actor, notes, created_at)
        VALUES (?, ?, ?, 'Return', 'IN', ?, ?, ?, ?, ?, ?, ?)
        """,
        (med["id"], batch_id, batch_no, qty, ucost, new_bal, return_no, actor, reason, ts),
    )

    if invoice_id and refund_amount > 0:
        inv = conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
        if inv and inv["status"] != "Cancelled":
            new_total = round(max(0.0, float(inv["total_amount"]) - refund_amount), 2)
            paid = float(inv["paid_amount"] or 0)
            if refund_method == "Credit Note":
                new_bal_due = round(max(0.0, new_total - paid), 2)
                new_paid = min(paid, new_total)
            else:
                cash_refund = min(paid, refund_amount)
                new_paid = round(max(0.0, paid - cash_refund), 2)
                new_bal_due = round(max(0.0, new_total - new_paid), 2)
                if cash_refund > 0:
                    conn.execute(
                        """
                        INSERT INTO payments (invoice_id, payment_date, amount, method, reference_no, notes, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (invoice_id, today_iso(), -cash_refund, refund_method, return_no, f"Medicine return refund ({return_no})", ts),
                    )
            inv_status = "Paid" if new_bal_due <= 0 else ("Partial" if new_paid > 0 else "Unpaid")
            conn.execute(
                "UPDATE invoices SET total_amount = ?, paid_amount = ?, balance_due = ?, status = ? WHERE id = ?",
                (new_total, new_paid, new_bal_due, inv_status, invoice_id),
            )

    log_audit(conn, actor, "RETURN", "PharmacyReturn", return_no, f"Returned {qty} x {med['name']} (Refund ₹{refund_amount} via {refund_method})")
    conn.commit()
    return {
        "ok": True,
        "return_record": row_to_dict(conn.execute("SELECT * FROM medicine_returns WHERE id = ?", (ret_id,)).fetchone()),
        "medicine": row_to_dict(updated_med),
    }


# ---------- Laboratory & Diagnostics ----------

def handle_list_lab_orders(conn: sqlite3.Connection, status: str = "", q: str = "") -> list[dict[str, Any]]:
    like = f"%{q.strip()}%"
    query = """
        SELECT l.*, p.uhid, p.full_name AS patient_name, p.age, p.gender, p.phone AS patient_phone,
               s.name AS doctor_name, c.category AS test_category, c.sample_type
        FROM lab_orders l
        JOIN patients p ON p.id = l.patient_id
        LEFT JOIN staff s ON s.id = l.doctor_id
        LEFT JOIN lab_tests_catalog c ON c.id = l.test_id
        WHERE (? = '' OR ? = 'all' OR l.status = ?)
          AND (? = '' OR l.order_no LIKE ? OR l.test_name LIKE ? OR p.full_name LIKE ? OR p.uhid LIKE ?)
        ORDER BY l.id DESC
    """
    return rows_to_dicts(
        conn.execute(query, (status, status, status, q.strip(), like, like, like, like)).fetchall()
    )


def handle_create_lab_order(conn: sqlite3.Connection, body: dict[str, Any], actor: str) -> dict[str, Any]:
    patient_id = body.get("patient_id")
    test_ids = body.get("test_ids") or ([body["test_id"]] if body.get("test_id") else [])
    if not patient_id or not test_ids:
        raise APIError("Patient and at least one lab test are required.")

    pat = conn.execute("SELECT id, full_name FROM patients WHERE id = ?", (int(patient_id),)).fetchone()
    if not pat:
        raise APIError("Patient not found.", status=404)

    doctor_id = int(body["doctor_id"]) if body.get("doctor_id") else None
    priority = str(body.get("priority") or "Routine")
    admission_id = int(body["admission_id"]) if body.get("admission_id") else None
    opd_visit_id = int(body["opd_visit_id"]) if body.get("opd_visit_id") else None

    created = []
    invoice_lines = []
    for tid in test_ids:
        trow = conn.execute("SELECT * FROM lab_tests_catalog WHERE id = ?", (int(tid),)).fetchone()
        if not trow:
            raise APIError(f"Lab test ID {tid} not found.", status=404)
        order_no = next_code(conn, "lab_orders", "order_no", "LAB-", 4)
        params = json.loads(trow["parameters_json"] or "[]")
        res_template = [
            {"name": p.get("name", trow["name"]), "value": "", "unit": p.get("unit", trow["unit"]), "range": p.get("range", trow["reference_range"]), "flag": "Pending"}
            for p in params
        ] or [{"name": trow["name"], "value": "", "unit": trow["unit"], "range": trow["reference_range"], "flag": "Pending"}]

        oid = conn.execute(
            """
            INSERT INTO lab_orders (order_no, patient_id, doctor_id, opd_visit_id, admission_id, test_id, test_name,
                                    price, priority, status, ordered_at, results_json, overall_flag, referred_by_doctor)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'Ordered', ?, ?, 'Pending', ?)
            """,
            (order_no, int(patient_id), doctor_id, opd_visit_id, admission_id, trow["id"], trow["name"], trow["price"], priority, now_iso(), json.dumps(res_template), str(body.get("referred_by_doctor") or "")),
        ).lastrowid
        created.append(oid)
        invoice_lines.append({
            "category": "Lab",
            "description": f"{trow['name']} ({order_no})",
            "quantity": 1,
            "unit_price": float(trow["price"]),
        })

    invoice = None
    if body.get("create_invoice", True) and invoice_lines:
        settings = get_settings_dict(conn)
        tax_rate = float(settings.get("tax_rate") or 0)
        paid = sum(l["unit_price"] for l in invoice_lines) if body.get("paid_now", False) else 0.0
        invoice = _create_invoice_internal(
            conn=conn,
            patient_id=int(patient_id),
            source_type="Lab",
            source_id=created[0],
            items=invoice_lines,
            tax_rate=tax_rate,
            paid_amount=paid,
            payment_method=str(body.get("payment_method") or "Cash"),
            notes="Diagnostic Lab Orders",
            actor=actor,
        )
        for oid in created:
            conn.execute("UPDATE lab_orders SET invoice_id = ? WHERE id = ?", (invoice["id"], oid))

    log_audit(conn, actor, "CREATE", "LabOrder", ",".join(str(x) for x in created), f"Ordered {len(created)} test(s) for {pat['full_name']}")
    conn.commit()
    return {"ok": True, "order_ids": created, "invoice": invoice}


def handle_update_lab_order(conn: sqlite3.Connection, order_id: int, body: dict[str, Any], actor: str) -> dict[str, Any]:
    existing = conn.execute("SELECT * FROM lab_orders WHERE id = ?", (order_id,)).fetchone()
    if not existing:
        raise APIError("Lab order not found.", status=404)

    status = str(body.get("status") or existing["status"])
    results = body.get("results")
    results_json = json.dumps(results) if isinstance(results, list) else existing["results_json"]
    completed_at = existing["completed_at"]
    if status == "Completed" and not completed_at:
        completed_at = now_iso()

    conn.execute(
        """
        UPDATE lab_orders
        SET status = ?, completed_at = ?, results_json = ?, overall_flag = ?, technician_notes = ?, verified_by = ?
        WHERE id = ?
        """,
        (
            status,
            completed_at,
            results_json,
            str(body.get("overall_flag") or existing["overall_flag"]),
            str(body.get("technician_notes") if body.get("technician_notes") is not None else existing["technician_notes"]),
            str(body.get("verified_by") if body.get("verified_by") is not None else existing["verified_by"]),
            order_id,
        ),
    )
    log_audit(conn, actor, "UPDATE", "LabOrder", existing["order_no"], f"Status={status}, Flag={body.get('overall_flag', existing['overall_flag'])}")
    conn.commit()
    return row_to_dict(conn.execute("SELECT * FROM lab_orders WHERE id = ?", (order_id,)).fetchone()) or {}


def handle_create_lab_test_catalog(conn: sqlite3.Connection, body: dict[str, Any], actor: str) -> dict[str, Any]:
    name = str(body.get("name") or "").strip()
    if not name:
        raise APIError("Test name is required.")
    test_code = str(body.get("test_code") or "").strip() or next_code(conn, "lab_tests_catalog", "test_code", "LAB-T", 3)
    params = body.get("parameters") or [{"name": name, "unit": str(body.get("unit") or ""), "range": str(body.get("reference_range") or "")}]
    try:
        cur = conn.execute(
            """
            INSERT INTO lab_tests_catalog (test_code, name, category, sample_type, price, reference_range, unit, parameters_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                test_code,
                name,
                str(body.get("category") or "Biochemistry"),
                str(body.get("sample_type") or "Blood"),
                max(0.0, float(body.get("price") or 300)),
                str(body.get("reference_range") or ""),
                str(body.get("unit") or ""),
                json.dumps(params),
            ),
        )
    except sqlite3.IntegrityError as exc:
        raise APIError(f"Test code '{test_code}' already exists.") from exc
    log_audit(conn, actor, "CREATE", "LabTestCatalog", test_code, f"Added lab test {name}")
    conn.commit()
    return row_to_dict(conn.execute("SELECT * FROM lab_tests_catalog WHERE id = ?", (cur.lastrowid,)).fetchone()) or {}


def handle_update_lab_test_catalog(conn: sqlite3.Connection, test_id: int, body: dict[str, Any], actor: str) -> dict[str, Any]:
    existing = conn.execute("SELECT * FROM lab_tests_catalog WHERE id = ?", (test_id,)).fetchone()
    if not existing:
        raise APIError("Lab test not found.", status=404)
    name = str(body.get("name") or existing["name"]).strip()
    conn.execute(
        """
        UPDATE lab_tests_catalog
        SET name = ?, category = ?, sample_type = ?, price = ?, reference_range = ?, unit = ?
        WHERE id = ?
        """,
        (
            name,
            str(body.get("category") or existing["category"]),
            str(body.get("sample_type") or existing["sample_type"]),
            max(0.0, float(body.get("price") if body.get("price") is not None else existing["price"])),
            str(body.get("reference_range") if body.get("reference_range") is not None else existing["reference_range"]),
            str(body.get("unit") if body.get("unit") is not None else existing["unit"]),
            test_id,
        ),
    )
    log_audit(conn, actor, "UPDATE", "LabTestCatalog", existing["test_code"], f"Updated {name}")
    conn.commit()
    return row_to_dict(conn.execute("SELECT * FROM lab_tests_catalog WHERE id = ?", (test_id,)).fetchone()) or {}


def handle_delete_lab_test_catalog(conn: sqlite3.Connection, test_id: int, actor: str) -> dict[str, Any]:
    existing = conn.execute("SELECT * FROM lab_tests_catalog WHERE id = ?", (test_id,)).fetchone()
    if not existing:
        raise APIError("Lab test not found.", status=404)
    conn.execute("DELETE FROM lab_tests_catalog WHERE id = ?", (test_id,))
    log_audit(conn, actor, "DELETE", "LabTestCatalog", existing["test_code"], f"Deleted {existing['name']}")
    conn.commit()
    return {"deleted": True}


def handle_delete_medicine(conn: sqlite3.Connection, med_id: int, actor: str) -> dict[str, Any]:
    existing = conn.execute("SELECT * FROM medicines WHERE id = ?", (med_id,)).fetchone()
    if not existing:
        raise APIError("Medicine not found.", status=404)
    conn.execute("DELETE FROM medicines WHERE id = ?", (med_id,))
    log_audit(conn, actor, "DELETE", "Medicine", med_id, f"Deleted {existing['name']}")
    conn.commit()
    return {"deleted": True}


def handle_delete_staff(conn: sqlite3.Connection, staff_id: int, actor: str) -> dict[str, Any]:
    existing = conn.execute("SELECT * FROM staff WHERE id = ?", (staff_id,)).fetchone()
    if not existing:
        raise APIError("Staff member not found.", status=404)
    conn.execute("DELETE FROM staff WHERE id = ?", (staff_id,))
    log_audit(conn, actor, "DELETE", "Staff", existing["staff_code"], f"Removed {existing['name']}")
    conn.commit()
    return {"deleted": True}


# ---------- Billing, Payments & Expenses ----------

def handle_list_invoices(conn: sqlite3.Connection, status: str = "", q: str = "") -> list[dict[str, Any]]:
    like = f"%{q.strip()}%"
    query = """
        SELECT i.*, COALESCE(p.full_name, 'Walk-in Patient') AS patient_name, COALESCE(p.uhid, '') AS uhid,
               COALESCE(p.phone, '') AS patient_phone
        FROM invoices i
        LEFT JOIN patients p ON p.id = i.patient_id
        WHERE (? = '' OR ? = 'all' OR i.status = ?)
          AND (? = '' OR i.invoice_no LIKE ? OR COALESCE(p.full_name, '') LIKE ? OR COALESCE(p.uhid, '') LIKE ?)
        ORDER BY i.id DESC
    """
    return rows_to_dicts(conn.execute(query, (status, status, status, q.strip(), like, like, like)).fetchall())


def handle_get_invoice(conn: sqlite3.Connection, invoice_id: int) -> dict[str, Any]:
    inv = row_to_dict(
        conn.execute(
            """
            SELECT i.*, COALESCE(p.full_name, 'Walk-in Patient') AS patient_name, COALESCE(p.uhid, '') AS uhid,
                   COALESCE(p.phone, '') AS patient_phone, COALESCE(p.address, '') AS patient_address,
                   p.age AS patient_age, p.gender AS patient_gender
            FROM invoices i
            LEFT JOIN patients p ON p.id = i.patient_id
            WHERE i.id = ?
            """,
            (invoice_id,),
        ).fetchone()
    )
    if not inv:
        raise APIError("Invoice not found.", status=404)
    inv["items"] = rows_to_dicts(conn.execute("SELECT * FROM invoice_items WHERE invoice_id = ?", (invoice_id,)).fetchall())
    inv["payments"] = rows_to_dicts(conn.execute("SELECT * FROM payments WHERE invoice_id = ? ORDER BY id ASC", (invoice_id,)).fetchall())
    return inv


def handle_create_invoice(conn: sqlite3.Connection, body: dict[str, Any], actor: str) -> dict[str, Any]:
    patient_id = int(body["patient_id"]) if body.get("patient_id") else None
    settings = get_settings_dict(conn)
    tax_rate = float(body.get("tax_rate") if body.get("tax_rate") is not None else (settings.get("tax_rate") or 0))
    inv = _create_invoice_internal(
        conn=conn,
        patient_id=patient_id,
        source_type=str(body.get("source_type") or "General"),
        source_id=int(body["source_id"]) if body.get("source_id") else None,
        items=body.get("items") or [],
        discount_amount=float(body.get("discount_amount") or 0),
        tax_rate=tax_rate,
        paid_amount=float(body.get("paid_amount") or 0),
        payment_method=str(body.get("payment_method") or "Cash"),
        reference_no=str(body.get("reference_no") or ""),
        notes=str(body.get("notes") or ""),
        invoice_date=str(body.get("invoice_date") or today_iso()),
        actor=actor,
    )
    conn.commit()
    return handle_get_invoice(conn, inv["id"])


def handle_record_payment(conn: sqlite3.Connection, invoice_id: int, body: dict[str, Any], actor: str) -> dict[str, Any]:
    inv = conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
    if not inv:
        raise APIError("Invoice not found.", status=404)
    if inv["status"] == "Cancelled":
        raise APIError("Cannot record payment on a cancelled invoice.")

    amt = round(float(body.get("amount") or 0), 2)
    if amt <= 0:
        raise APIError("Payment amount must be greater than zero.")
    if amt > float(inv["balance_due"]) + 0.01:
        raise APIError(f"Payment exceeds remaining balance due ({inv['balance_due']}).")

    new_paid = round(float(inv["paid_amount"]) + amt, 2)
    new_bal = round(max(0.0, float(inv["total_amount"]) - new_paid), 2)
    new_status = "Paid" if new_bal <= 0.01 else "Partial"

    conn.execute(
        """
        INSERT INTO payments (invoice_id, payment_date, amount, method, reference_no, notes, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            invoice_id,
            str(body.get("payment_date") or today_iso()),
            amt,
            str(body.get("method") or "Cash"),
            str(body.get("reference_no") or ""),
            str(body.get("notes") or "Balance payment"),
            now_iso(),
        ),
    )
    conn.execute(
        "UPDATE invoices SET paid_amount = ?, balance_due = ?, status = ? WHERE id = ?",
        (new_paid, new_bal, new_status, invoice_id),
    )
    log_audit(conn, actor, "PAYMENT", "Invoice", inv["invoice_no"], f"Paid {amt} via {body.get('method', 'Cash')}; Status={new_status}")
    conn.commit()
    return handle_get_invoice(conn, invoice_id)


def handle_cancel_invoice(conn: sqlite3.Connection, invoice_id: int, actor: str) -> dict[str, Any]:
    inv = conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
    if not inv:
        raise APIError("Invoice not found.", status=404)
    conn.execute("UPDATE invoices SET status = 'Cancelled', balance_due = 0 WHERE id = ?", (invoice_id,))
    log_audit(conn, actor, "CANCEL", "Invoice", inv["invoice_no"], "Invoice cancelled")
    conn.commit()
    return {"ok": True}


def handle_list_expenses(conn: sqlite3.Connection, date_from: str = "", date_to: str = "") -> list[dict[str, Any]]:
    query = "SELECT * FROM expenses WHERE 1 = 1"
    params: list[Any] = []
    if date_from:
        query += " AND expense_date >= ?"
        params.append(date_from)
    if date_to:
        query += " AND expense_date <= ?"
        params.append(date_to)
    query += " ORDER BY expense_date DESC, id DESC"
    return rows_to_dicts(conn.execute(query, params).fetchall())


def handle_create_expense(conn: sqlite3.Connection, body: dict[str, Any], actor: str) -> dict[str, Any]:
    desc = str(body.get("description") or "").strip()
    amt = float(body.get("amount") or 0)
    if not desc or amt <= 0:
        raise APIError("Expense description and positive amount are required.")
    cur = conn.execute(
        """
        INSERT INTO expenses (expense_date, category, description, vendor, amount, payment_method, reference_no, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            str(body.get("expense_date") or today_iso()),
            str(body.get("category") or "Other"),
            desc,
            str(body.get("vendor") or ""),
            round(amt, 2),
            str(body.get("payment_method") or "Cash"),
            str(body.get("reference_no") or ""),
            now_iso(),
        ),
    )
    log_audit(conn, actor, "CREATE", "Expense", cur.lastrowid, f"{desc}: {amt}")
    conn.commit()
    return row_to_dict(conn.execute("SELECT * FROM expenses WHERE id = ?", (cur.lastrowid,)).fetchone()) or {}


def handle_delete_expense(conn: sqlite3.Connection, expense_id: int, actor: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM expenses WHERE id = ?", (expense_id,)).fetchone()
    if not row:
        raise APIError("Expense not found.", status=404)
    conn.execute("DELETE FROM expenses WHERE id = ?", (expense_id,))
    log_audit(conn, actor, "DELETE", "Expense", expense_id, f"Deleted expense {row['description']}")
    conn.commit()
    return {"deleted": True}


# ---------- Staff & Attendance ----------

def handle_list_staff(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    today = today_iso()
    rows = conn.execute(
        """
        SELECT s.id, s.staff_code, s.name, s.role, s.department, s.specialty, s.qualification,
               s.phone, s.email, s.consultation_fee, s.salary, s.shift_pattern, s.on_duty, s.active,
               (s.pin_hash != '') AS has_pin,
               COALESCE(a.status, 'Not Marked') AS today_attendance,
               COALESCE(a.shift, '') AS today_shift
        FROM staff s
        LEFT JOIN staff_attendance a ON a.staff_id = s.id AND a.att_date = ?
        ORDER BY s.active DESC, s.role ASC, s.name ASC
        """,
        (today,),
    ).fetchall()
    return rows_to_dicts(rows)


def handle_create_staff(conn: sqlite3.Connection, body: dict[str, Any], actor: str) -> dict[str, Any]:
    name = str(body.get("name") or "").strip()
    if not name:
        raise APIError("Staff member name is required.")
    staff_code = str(body.get("staff_code") or "").strip() or next_code(conn, "staff", "staff_code", "STF-", 3)
    pin = str(body.get("pin") or "").strip()
    pin_hash = hash_pin(pin) if pin else ""
    try:
        cur = conn.execute(
            """
            INSERT INTO staff (staff_code, name, role, department, specialty, qualification, phone, email,
                               consultation_fee, salary, shift_pattern, on_duty, active, pin_hash, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
            """,
            (
                staff_code,
                name,
                str(body.get("role") or "Doctor"),
                str(body.get("department") or "General Medicine"),
                str(body.get("specialty") or ""),
                str(body.get("qualification") or ""),
                str(body.get("phone") or ""),
                str(body.get("email") or ""),
                float(body.get("consultation_fee") or 0),
                float(body.get("salary") or 0),
                str(body.get("shift_pattern") or "Morning (08:00-16:00)"),
                1 if body.get("on_duty", True) else 0,
                pin_hash,
                now_iso(),
            ),
        )
    except sqlite3.IntegrityError as exc:
        raise APIError(f"Staff code '{staff_code}' already exists.") from exc
    log_audit(conn, actor, "CREATE", "Staff", staff_code, f"Added {name} ({body.get('role', 'Doctor')})")
    conn.commit()
    return row_to_dict(conn.execute("SELECT id, staff_code, name, role, department, specialty, qualification, phone, email, consultation_fee, salary, shift_pattern, on_duty, active FROM staff WHERE id = ?", (cur.lastrowid,)).fetchone()) or {}


def handle_update_staff(conn: sqlite3.Connection, staff_id: int, body: dict[str, Any], actor: str) -> dict[str, Any]:
    existing = conn.execute("SELECT * FROM staff WHERE id = ?", (staff_id,)).fetchone()
    if not existing:
        raise APIError("Staff member not found.", status=404)
    pin = str(body.get("pin") or "").strip()
    pin_hash = hash_pin(pin) if pin else existing["pin_hash"]
    conn.execute(
        """
        UPDATE staff
        SET name = ?, role = ?, department = ?, specialty = ?, qualification = ?, phone = ?, email = ?,
            consultation_fee = ?, salary = ?, shift_pattern = ?, on_duty = ?, active = ?, pin_hash = ?
        WHERE id = ?
        """,
        (
            str(body.get("name") or existing["name"]).strip(),
            str(body.get("role") or existing["role"]),
            str(body.get("department") or existing["department"]),
            str(body.get("specialty") if body.get("specialty") is not None else existing["specialty"]),
            str(body.get("qualification") if body.get("qualification") is not None else existing["qualification"]),
            str(body.get("phone") if body.get("phone") is not None else existing["phone"]),
            str(body.get("email") if body.get("email") is not None else existing["email"]),
            float(body.get("consultation_fee") if body.get("consultation_fee") is not None else existing["consultation_fee"]),
            float(body.get("salary") if body.get("salary") is not None else existing["salary"]),
            str(body.get("shift_pattern") or existing["shift_pattern"]),
            1 if body.get("on_duty", bool(existing["on_duty"])) else 0,
            1 if body.get("active", bool(existing["active"])) else 0,
            pin_hash,
            staff_id,
        ),
    )
    log_audit(conn, actor, "UPDATE", "Staff", existing["staff_code"], f"Updated {body.get('name', existing['name'])}")
    conn.commit()
    return row_to_dict(conn.execute("SELECT id, staff_code, name, role, department, specialty, qualification, phone, email, consultation_fee, salary, shift_pattern, on_duty, active FROM staff WHERE id = ?", (staff_id,)).fetchone()) or {}


def handle_mark_attendance(conn: sqlite3.Connection, staff_id: int, body: dict[str, Any], actor: str) -> dict[str, Any]:
    staff = conn.execute("SELECT * FROM staff WHERE id = ?", (staff_id,)).fetchone()
    if not staff:
        raise APIError("Staff member not found.", status=404)
    att_date = str(body.get("att_date") or today_iso())
    status = str(body.get("status") or "Present")
    shift = str(body.get("shift") or "Morning")
    conn.execute(
        """
        INSERT INTO staff_attendance (staff_id, att_date, shift, status, notes)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(staff_id, att_date) DO UPDATE SET shift = excluded.shift, status = excluded.status, notes = excluded.notes
        """,
        (staff_id, att_date, shift, status, str(body.get("notes") or "")),
    )
    if att_date == today_iso():
        on_duty = 1 if status in ("Present", "Half Day") else 0
        conn.execute("UPDATE staff SET on_duty = ? WHERE id = ?", (on_duty, staff_id))
    log_audit(conn, actor, "ATTENDANCE", "Staff", staff["staff_code"], f"{att_date}: {status} ({shift})")
    conn.commit()
    return {"ok": True}


# ---------- Reports, Search & Settings ----------

def handle_reports(conn: sqlite3.Connection, date_from: str = "", date_to: str = "") -> dict[str, Any]:
    d_to = date_to or today_iso()
    d_from = date_from or (date.today() - timedelta(days=29)).strftime("%Y-%m-%d")

    total_billed = conn.execute(
        "SELECT COALESCE(SUM(total_amount), 0) FROM invoices WHERE invoice_date BETWEEN ? AND ? AND status != 'Cancelled'",
        (d_from, d_to),
    ).fetchone()[0]
    total_collected = conn.execute(
        "SELECT COALESCE(SUM(amount), 0) FROM payments WHERE payment_date BETWEEN ? AND ?",
        (d_from, d_to),
    ).fetchone()[0]
    total_expenses = conn.execute(
        "SELECT COALESCE(SUM(amount), 0) FROM expenses WHERE expense_date BETWEEN ? AND ?",
        (d_from, d_to),
    ).fetchone()[0]
    total_opd = conn.execute(
        "SELECT COUNT(*) FROM opd_visits WHERE visit_date BETWEEN ? AND ? AND status != 'Cancelled'",
        (d_from, d_to),
    ).fetchone()[0]
    total_admissions = conn.execute(
        "SELECT COUNT(*) FROM admissions WHERE substr(admitted_at, 1, 10) BETWEEN ? AND ?",
        (d_from, d_to),
    ).fetchone()[0]

    revenue_by_source = rows_to_dicts(
        conn.execute(
            """
            SELECT source_type, COUNT(*) AS invoice_count,
                   COALESCE(SUM(total_amount), 0) AS billed,
                   COALESCE(SUM(paid_amount), 0) AS collected
            FROM invoices
            WHERE invoice_date BETWEEN ? AND ? AND status != 'Cancelled'
            GROUP BY source_type
            ORDER BY billed DESC
            """,
            (d_from, d_to),
        ).fetchall()
    )
    payments_by_method = rows_to_dicts(
        conn.execute(
            """
            SELECT method, COUNT(*) AS count, COALESCE(SUM(amount), 0) AS total
            FROM payments
            WHERE payment_date BETWEEN ? AND ?
            GROUP BY method
            ORDER BY total DESC
            """,
            (d_from, d_to),
        ).fetchall()
    )
    expenses_by_category = rows_to_dicts(
        conn.execute(
            """
            SELECT category, COUNT(*) AS count, COALESCE(SUM(amount), 0) AS total
            FROM expenses
            WHERE expense_date BETWEEN ? AND ?
            GROUP BY category
            ORDER BY total DESC
            """,
            (d_from, d_to),
        ).fetchall()
    )
    doctor_performance = rows_to_dicts(
        conn.execute(
            """
            SELECT s.name AS doctor_name, s.department,
                   COUNT(v.id) AS opd_count,
                   COALESCE(SUM(v.consultation_fee), 0) AS consultation_revenue
            FROM staff s
            LEFT JOIN opd_visits v ON v.doctor_id = s.id AND v.visit_date BETWEEN ? AND ? AND v.status != 'Cancelled'
            WHERE s.role IN ('Doctor', 'Vaidya', 'Admin') AND s.active = 1
            GROUP BY s.id
            ORDER BY opd_count DESC
            """,
            (d_from, d_to),
        ).fetchall()
    )
    pending_dues_list = rows_to_dicts(
        conn.execute(
            """
            SELECT i.id, i.invoice_no, i.invoice_date, i.source_type, i.total_amount, i.paid_amount, i.balance_due,
                   COALESCE(p.full_name, 'Walk-in') AS patient_name, COALESCE(p.uhid, '') AS uhid, COALESCE(p.phone, '') AS phone
            FROM invoices i
            LEFT JOIN patients p ON p.id = i.patient_id
            WHERE i.status IN ('Unpaid', 'Partial')
            ORDER BY i.balance_due DESC
            """
        ).fetchall()
    )

    # P&L, FIFO COGS, Cash Flow & Balances, Batch Valuation & Stock Movements Ledger
    fifo_cogs = conn.execute(
        """
        SELECT COALESCE(SUM(ii.cogs_amount), 0)
        FROM invoice_items ii
        JOIN invoices i ON i.id = ii.invoice_id
        WHERE i.invoice_date BETWEEN ? AND ? AND i.status != 'Cancelled'
        """,
        (d_from, d_to),
    ).fetchone()[0]

    src_map = {r["source_type"]: float(r["billed"]) for r in revenue_by_source}
    consult_rev = round(src_map.get("OPD", 0.0), 2)
    med_rev = round(src_map.get("Pharmacy", 0.0), 2)
    pk_rev = round(src_map.get("Panchakarma", 0.0), 2)
    other_rev = round(max(0.0, float(total_billed) - consult_rev - med_rev - pk_rev), 2)
    gross_profit = round(float(total_billed) - float(fifo_cogs), 2)
    operating_profit = round(gross_profit - float(total_expenses), 2)

    patient_outstanding = conn.execute(
        "SELECT COALESCE(SUM(balance_due), 0) FROM invoices WHERE status IN ('Unpaid', 'Partial')"
    ).fetchone()[0]
    supplier_dues = conn.execute(
        "SELECT COALESCE(SUM(balance_due), 0) FROM medicine_batches WHERE balance_due > 0"
    ).fetchone()[0]
    inventory_valuation = conn.execute(
        "SELECT COALESCE(SUM(MAX(remaining_qty, 0) * purchase_cost), 0) FROM medicine_batches"
    ).fetchone()[0]

    batch_valuation = rows_to_dicts(
        conn.execute(
            """
            SELECT b.id, b.batch_no, b.expiry_date, b.remaining_qty, b.purchase_cost, b.selling_price,
                   b.received_date, b.balance_due,
                   ROUND(MAX(b.remaining_qty, 0) * b.purchase_cost, 2) AS valuation,
                   m.name AS medicine_name, m.medicine_code, m.unit,
                   COALESCE(s.name, b.supplier_name) AS supplier_name
            FROM medicine_batches b
            JOIN medicines m ON m.id = b.medicine_id
            LEFT JOIN suppliers s ON s.id = b.supplier_id
            WHERE b.remaining_qty > 0
            ORDER BY m.name ASC, b.received_date ASC, b.id ASC
            """
        ).fetchall()
    )

    stock_movements = rows_to_dicts(
        conn.execute(
            """
            SELECT sm.*, m.name AS medicine_name, m.medicine_code, m.unit
            FROM stock_movements sm
            JOIN medicines m ON m.id = sm.medicine_id
            WHERE substr(sm.created_at, 1, 10) BETWEEN ? AND ?
            ORDER BY sm.id DESC
            LIMIT 200
            """,
            (d_from, d_to),
        ).fetchall()
    )

    return {
        "range": {"from": d_from, "to": d_to},
        "summary": {
            "total_billed": round(float(total_billed), 2),
            "total_collected": round(float(total_collected), 2),
            "total_expenses": round(float(total_expenses), 2),
            "net_cashflow": round(float(total_collected) - float(total_expenses), 2),
            "fifo_cogs": round(float(fifo_cogs), 2),
            "gross_profit": gross_profit,
            "operating_profit": operating_profit,
            "patient_outstanding": round(float(patient_outstanding), 2),
            "supplier_dues": round(float(supplier_dues), 2),
            "inventory_valuation": round(float(inventory_valuation), 2),
            "total_opd": total_opd,
            "total_admissions": total_admissions,
        },
        "pnl": {
            "total_revenue": round(float(total_billed), 2),
            "consultation_revenue": consult_rev,
            "medicine_revenue": med_rev,
            "panchakarma_revenue": pk_rev,
            "other_revenue": other_rev,
            "fifo_cogs": round(float(fifo_cogs), 2),
            "gross_profit": gross_profit,
            "operating_expenses": round(float(total_expenses), 2),
            "operating_profit": operating_profit,
        },
        "cashflow_balances": {
            "period_collections": round(float(total_collected), 2),
            "patient_outstanding": round(float(patient_outstanding), 2),
            "supplier_dues": round(float(supplier_dues), 2),
            "inventory_valuation": round(float(inventory_valuation), 2),
        },
        "batch_valuation": batch_valuation,
        "stock_movements": stock_movements,
        "revenue_by_source": revenue_by_source,
        "payments_by_method": payments_by_method,
        "expenses_by_category": expenses_by_category,
        "doctor_performance": doctor_performance,
        "pending_dues_list": pending_dues_list,
    }


def handle_global_search(conn: sqlite3.Connection, q: str) -> dict[str, Any]:
    term = q.strip()
    if not term:
        return {"patients": [], "invoices": [], "medicines": [], "admissions": []}
    like = f"%{term}%"
    return {
        "patients": rows_to_dicts(
            conn.execute(
                "SELECT id, uhid, full_name, age, gender, phone FROM patients WHERE uhid LIKE ? OR full_name LIKE ? OR phone LIKE ? LIMIT 6",
                (like, like, like),
            ).fetchall()
        ),
        "admissions": rows_to_dicts(
            conn.execute(
                """
                SELECT a.id, a.ipd_no, a.status, p.full_name AS patient_name, b.bed_number
                FROM admissions a
                JOIN patients p ON p.id = a.patient_id
                LEFT JOIN beds b ON b.id = a.bed_id
                WHERE a.ipd_no LIKE ? OR p.full_name LIKE ?
                LIMIT 5
                """,
                (like, like),
            ).fetchall()
        ),
        "invoices": rows_to_dicts(
            conn.execute(
                """
                SELECT i.id, i.invoice_no, i.total_amount, i.status, COALESCE(p.full_name, 'Walk-in') AS patient_name
                FROM invoices i
                LEFT JOIN patients p ON p.id = i.patient_id
                WHERE i.invoice_no LIKE ? OR COALESCE(p.full_name, '') LIKE ?
                LIMIT 5
                """,
                (like, like),
            ).fetchall()
        ),
        "medicines": rows_to_dicts(
            conn.execute(
                "SELECT id, name, generic_name, quantity, unit, selling_price FROM medicines WHERE name LIKE ? OR generic_name LIKE ? LIMIT 5",
                (like, like),
            ).fetchall()
        ),
    }


def handle_update_settings(conn: sqlite3.Connection, body: dict[str, Any], actor: str) -> dict[str, str]:
    allowed = {
        "hospital_name",
        "tagline",
        "director_name",
        "registration_no",
        "address",
        "phone",
        "email",
        "currency_symbol",
        "tax_rate",
        "print_footer",
        "pin_lock_enabled",
        "backup_auto_enabled",
        "backup_interval_minutes",
        "backup_max_keep",
        "backup_local_folder",
        "app_customizer_json",
    }
    for k, v in body.items():
        if k in allowed:
            if k == "app_customizer_json" and isinstance(v, dict):
                v = json.dumps(v)
            conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (k, str(v)))
    log_audit(conn, actor, "UPDATE", "Settings", "HospitalProfile", "Updated hospital configuration")
    conn.commit()
    return get_settings_dict(conn)


def handle_reset_customizer(conn: sqlite3.Connection, actor: str) -> dict[str, str]:
    conn.execute(
        "INSERT OR REPLACE INTO settings (key, value) VALUES ('app_customizer_json', ?)",
        (json.dumps(DEFAULT_CUSTOMIZER_CONFIG),),
    )
    log_audit(conn, actor, "RESET", "Customizer", "UI", "Reset app customizer to defaults")
    conn.commit()
    return get_settings_dict(conn)


def handle_export_json(conn: sqlite3.Connection) -> dict[str, Any]:
    tables = [
        "settings", "staff", "patients", "wards", "beds", "admissions", "ipd_notes",
        "opd_visits", "prescriptions", "prescription_items", "suppliers", "medicines",
        "medicine_batches", "supplier_payments", "medicine_returns", "stock_movements",
        "panchakarma_catalog", "panchakarma_sessions",
        "reference_books", "disease_catalog", "medicine_references",
        "lab_tests_catalog", "lab_orders", "invoices", "invoice_items", "payments",
        "expenses", "staff_attendance", "audit_logs",
    ]
    export: dict[str, Any] = {"exported_at": now_iso(), "tables": {}}
    for tbl in tables:
        rows = conn.execute(f"SELECT * FROM {tbl}").fetchall()
        if tbl == "staff":
            cleaned = []
            for r in rows:
                d = dict(r)
                d.pop("pin_hash", None)
                cleaned.append(d)
            export["tables"][tbl] = cleaned
        else:
            export["tables"][tbl] = [dict(r) for r in rows]
    return export


def handle_backup_db_bytes() -> bytes:
    """Create a consistent SQLite hot backup in memory/temp file and return bytes."""
    import tempfile

    db_path = get_db_path()
    src = get_connection(db_path)
    try:
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
            tmp_path = tmp.name
        dst = sqlite3.connect(tmp_path)
        try:
            src.backup(dst)
        finally:
            dst.close()
        with open(tmp_path, "rb") as fh:
            data = fh.read()
        return data
    finally:
        src.close()
        try:
            import os as _os
            if "tmp_path" in locals() and _os.path.exists(tmp_path):
                _os.remove(tmp_path)
        except OSError:
            pass


# ---------- Panchakarma & Therapies ----------

def handle_list_panchakarma_catalog(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return rows_to_dicts(conn.execute("SELECT * FROM panchakarma_catalog ORDER BY category, name").fetchall())


def handle_create_panchakarma_catalog(conn: sqlite3.Connection, body: dict[str, Any], actor: str) -> dict[str, Any]:
    name = str(body.get("name") or "").strip()
    if not name:
        raise APIError("Therapy name is required.")
    code = str(body.get("therapy_code") or "").strip() or next_code(conn, "panchakarma_catalog", "therapy_code", "PK-T", 3)
    try:
        cur = conn.execute(
            """
            INSERT INTO panchakarma_catalog (therapy_code, name, category, duration_mins, price, default_oil, description)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                code,
                name,
                str(body.get("category") or "Purvakarma"),
                max(5, int(body.get("duration_mins") or 45)),
                max(0.0, float(body.get("price") or 800)),
                str(body.get("default_oil") or ""),
                str(body.get("description") or ""),
            ),
        )
    except sqlite3.IntegrityError as exc:
        raise APIError(f"Therapy code '{code}' already exists.") from exc
    log_audit(conn, actor, "CREATE", "PanchakarmaCatalog", code, f"Added therapy {name}")
    conn.commit()
    return row_to_dict(conn.execute("SELECT * FROM panchakarma_catalog WHERE id = ?", (cur.lastrowid,)).fetchone()) or {}


def handle_update_panchakarma_catalog(conn: sqlite3.Connection, pk_id: int, body: dict[str, Any], actor: str) -> dict[str, Any]:
    existing = conn.execute("SELECT * FROM panchakarma_catalog WHERE id = ?", (pk_id,)).fetchone()
    if not existing:
        raise APIError("Panchakarma procedure not found.", status=404)
    name = str(body.get("name") or existing["name"]).strip()
    conn.execute(
        """
        UPDATE panchakarma_catalog
        SET name = ?, category = ?, duration_mins = ?, price = ?, default_oil = ?, description = ?
        WHERE id = ?
        """,
        (
            name,
            str(body.get("category") or existing["category"]),
            max(5, int(body.get("duration_mins") if body.get("duration_mins") is not None else existing["duration_mins"])),
            max(0.0, float(body.get("price") if body.get("price") is not None else existing["price"])),
            str(body.get("default_oil") if body.get("default_oil") is not None else existing["default_oil"]),
            str(body.get("description") if body.get("description") is not None else existing["description"]),
            pk_id,
        ),
    )
    log_audit(conn, actor, "UPDATE", "PanchakarmaCatalog", existing["therapy_code"], f"Updated {name}")
    conn.commit()
    return row_to_dict(conn.execute("SELECT * FROM panchakarma_catalog WHERE id = ?", (pk_id,)).fetchone()) or {}


def handle_delete_panchakarma_catalog(conn: sqlite3.Connection, pk_id: int, actor: str) -> dict[str, Any]:
    existing = conn.execute("SELECT * FROM panchakarma_catalog WHERE id = ?", (pk_id,)).fetchone()
    if not existing:
        raise APIError("Panchakarma procedure not found.", status=404)
    conn.execute("DELETE FROM panchakarma_catalog WHERE id = ?", (pk_id,))
    log_audit(conn, actor, "DELETE", "PanchakarmaCatalog", existing["therapy_code"], f"Deleted {existing['name']}")
    conn.commit()
    return {"deleted": True}


def handle_list_panchakarma_sessions(conn: sqlite3.Connection, session_date: str = "", status: str = "") -> list[dict[str, Any]]:
    target_date = session_date or today_iso()
    query = """
        SELECT ps.*, p.uhid, p.full_name AS patient_name, p.age, p.gender, p.prakriti, p.phone AS patient_phone,
               d.name AS doctor_name, t.name AS therapist_name
        FROM panchakarma_sessions ps
        JOIN patients p ON p.id = ps.patient_id
        LEFT JOIN staff d ON d.id = ps.doctor_id
        LEFT JOIN staff t ON t.id = ps.therapist_id
        WHERE 1 = 1
    """
    params: list[Any] = []
    if target_date != "all":
        query += " AND ps.session_date = ?"
        params.append(target_date)
    if status and status != "all":
        query += " AND ps.status = ?"
        params.append(status)
    query += " ORDER BY ps.session_date DESC, ps.id ASC"
    return rows_to_dicts(conn.execute(query, params).fetchall())


def handle_create_panchakarma_session(conn: sqlite3.Connection, body: dict[str, Any], actor: str) -> dict[str, Any]:
    patient_id = body.get("patient_id")
    therapy_id = body.get("therapy_id")
    if not patient_id or not therapy_id:
        raise APIError("Patient and Panchakarma therapy are required.")

    pat = conn.execute("SELECT id, full_name FROM patients WHERE id = ?", (int(patient_id),)).fetchone()
    if not pat:
        raise APIError("Patient not found.", status=404)
    therapy = conn.execute("SELECT * FROM panchakarma_catalog WHERE id = ?", (int(therapy_id),)).fetchone()
    if not therapy:
        raise APIError("Panchakarma therapy not found.", status=404)

    doctor_id = int(body["doctor_id"]) if body.get("doctor_id") else None
    therapist_id = int(body["therapist_id"]) if body.get("therapist_id") else None
    admission_id = int(body["admission_id"]) if body.get("admission_id") else None
    total_days = max(1, min(60, int(body.get("total_days") or 1)))
    start_str = str(body.get("session_date") or today_iso())
    start_date = datetime.strptime(start_str, "%Y-%m-%d").date()
    unit_price = float(body.get("price") if body.get("price") not in (None, "") else therapy["price"])
    room_name = str(body.get("room_name") or "Panchakarma Room 1")
    oil_or_med = str(body.get("oil_or_medicine") or therapy["default_oil"])
    notes = str(body.get("notes") or "")

    invoice = None
    if body.get("create_invoice", True) and unit_price > 0:
        settings = get_settings_dict(conn)
        tax_rate = float(settings.get("tax_rate") or 0)
        total_course_amt = round(unit_price * total_days, 2)
        paid_amt = total_course_amt if body.get("paid_now", False) else 0.0
        invoice = _create_invoice_internal(
            conn=conn,
            patient_id=int(patient_id),
            source_type="Panchakarma",
            source_id=None,
            items=[{
                "category": "Panchakarma",
                "description": f"{therapy['name']} ({total_days} day course)",
                "quantity": total_days,
                "unit_price": unit_price,
            }],
            tax_rate=tax_rate,
            paid_amount=paid_amt,
            payment_method=str(body.get("payment_method") or "Cash"),
            notes=f"Panchakarma Course starting {start_str}",
            invoice_date=today_iso(),
            actor=actor,
        )

    created_ids = []
    ts = now_iso()
    for day in range(1, total_days + 1):
        s_date = (start_date + timedelta(days=day - 1)).strftime("%Y-%m-%d")
        sess_no = next_code(conn, "panchakarma_sessions", "session_no", "PK-", 4)
        sid = conn.execute(
            """
            INSERT INTO panchakarma_sessions (session_no, patient_id, doctor_id, therapist_id, admission_id,
                                              therapy_id, therapy_name, session_date, day_number, total_days,
                                              room_name, oil_or_medicine, price, status, notes, referred_by_doctor, invoice_id, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Scheduled', ?, ?, ?, ?)
            """,
            (
                sess_no,
                int(patient_id),
                doctor_id,
                therapist_id,
                admission_id,
                therapy["id"],
                therapy["name"],
                s_date,
                day,
                total_days,
                room_name,
                oil_or_med,
                unit_price,
                notes,
                str(body.get("referred_by_doctor") or ""),
                invoice["id"] if invoice else None,
                ts,
            ),
        ).lastrowid
        created_ids.append(sid)

    if invoice and created_ids:
        conn.execute("UPDATE invoices SET source_id = ? WHERE id = ?", (created_ids[0], invoice["id"]))

    log_audit(conn, actor, "CREATE", "Panchakarma", created_ids[0], f"Scheduled {total_days}x {therapy['name']} for {pat['full_name']}")
    conn.commit()
    return {"ok": True, "session_ids": created_ids, "invoice": invoice}


def handle_update_panchakarma_session(conn: sqlite3.Connection, session_id: int, body: dict[str, Any], actor: str) -> dict[str, Any]:
    existing = conn.execute("SELECT * FROM panchakarma_sessions WHERE id = ?", (session_id,)).fetchone()
    if not existing:
        raise APIError("Panchakarma session not found.", status=404)
    conn.execute(
        """
        UPDATE panchakarma_sessions
        SET status = ?, therapist_id = ?, room_name = ?, oil_or_medicine = ?, notes = ?
        WHERE id = ?
        """,
        (
            str(body.get("status") or existing["status"]),
            int(body["therapist_id"]) if body.get("therapist_id") else existing["therapist_id"],
            str(body.get("room_name") or existing["room_name"]),
            str(body.get("oil_or_medicine") if body.get("oil_or_medicine") is not None else existing["oil_or_medicine"]),
            str(body.get("notes") if body.get("notes") is not None else existing["notes"]),
            session_id,
        ),
    )
    log_audit(conn, actor, "UPDATE", "Panchakarma", existing["session_no"], f"Status={body.get('status', existing['status'])}")
    conn.commit()
    return row_to_dict(conn.execute("SELECT * FROM panchakarma_sessions WHERE id = ?", (session_id,)).fetchone()) or {}


# ---------- Reference Books, Disease Directory & Medicine Formulations ----------

def handle_list_reference_books(conn: sqlite3.Connection, q: str = "") -> list[dict[str, Any]]:
    like = f"%{q.strip()}%"
    return rows_to_dicts(
        conn.execute(
            """
            SELECT b.*,
                   (SELECT COUNT(*) FROM disease_catalog d WHERE d.book_id = b.id) AS disease_count,
                   (SELECT COUNT(*) FROM medicine_references mr WHERE mr.book_id = b.id) AS medicine_count
            FROM reference_books b
            WHERE (? = '' OR b.title LIKE ? OR b.author LIKE ? OR b.category LIKE ? OR b.description LIKE ?)
            ORDER BY b.title ASC
            """,
            (q.strip(), like, like, like, like),
        ).fetchall()
    )


def handle_create_reference_book(conn: sqlite3.Connection, body: dict[str, Any], actor: str) -> dict[str, Any]:
    title = str(body.get("title") or "").strip()
    if not title:
        raise APIError("Book title is required.")
    bcode = str(body.get("book_code") or "").strip() or next_code(conn, "reference_books", "book_code", "BK-", 3)
    try:
        cur = conn.execute(
            """
            INSERT INTO reference_books (book_code, title, author, category, language, description, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                bcode,
                title,
                str(body.get("author") or ""),
                str(body.get("category") or "Classical Samhita"),
                str(body.get("language") or "Sanskrit / Hindi / English"),
                str(body.get("description") or ""),
                str(body.get("notes") or ""),
            ),
        )
    except sqlite3.IntegrityError as exc:
        raise APIError(f"Book code '{bcode}' already exists.") from exc
    log_audit(conn, actor, "CREATE", "ReferenceBook", bcode, f"Added reference book {title}")
    conn.commit()
    return row_to_dict(conn.execute("SELECT * FROM reference_books WHERE id = ?", (cur.lastrowid,)).fetchone()) or {}


def handle_delete_reference_book(conn: sqlite3.Connection, book_id: int, actor: str) -> dict[str, Any]:
    existing = conn.execute("SELECT * FROM reference_books WHERE id = ?", (book_id,)).fetchone()
    if not existing:
        raise APIError("Reference book not found.", status=404)
    conn.execute("DELETE FROM reference_books WHERE id = ?", (book_id,))
    log_audit(conn, actor, "DELETE", "ReferenceBook", existing["book_code"], f"Deleted {existing['title']}")
    conn.commit()
    return {"deleted": True}


def handle_list_diseases(conn: sqlite3.Connection, q: str = "", category: str = "") -> list[dict[str, Any]]:
    like = f"%{q.strip()}%"
    return rows_to_dicts(
        conn.execute(
            """
            SELECT d.*, COALESCE(b.title, '') AS book_title
            FROM disease_catalog d
            LEFT JOIN reference_books b ON b.id = d.book_id
            WHERE (? = '' OR ? = 'all' OR d.category = ?)
              AND (? = '' OR d.name LIKE ? OR d.modern_name LIKE ? OR d.symptoms LIKE ? OR d.chikitsa_line LIKE ? OR d.book_citation LIKE ?)
            ORDER BY d.category ASC, d.name ASC
            """,
            (category, category, category, q.strip(), like, like, like, like, like),
        ).fetchall()
    )


def handle_create_disease(conn: sqlite3.Connection, body: dict[str, Any], actor: str) -> dict[str, Any]:
    name = str(body.get("name") or "").strip()
    if not name:
        raise APIError("Disease name is required.")
    dcode = str(body.get("disease_code") or "").strip() or next_code(conn, "disease_catalog", "disease_code", "DIS-", 3)
    book_id = int(body["book_id"]) if body.get("book_id") else None
    try:
        cur = conn.execute(
            """
            INSERT INTO disease_catalog (disease_code, name, modern_name, category, dosha, symptoms,
                                         chikitsa_line, panchakarma_advice, pathya_apathya, book_id, book_citation, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                dcode,
                name,
                str(body.get("modern_name") or ""),
                str(body.get("category") or "Kayachikitsa"),
                str(body.get("dosha") or "Tridosha"),
                str(body.get("symptoms") or ""),
                str(body.get("chikitsa_line") or ""),
                str(body.get("panchakarma_advice") or ""),
                str(body.get("pathya_apathya") or ""),
                book_id,
                str(body.get("book_citation") or ""),
                str(body.get("notes") or ""),
            ),
        )
    except sqlite3.IntegrityError as exc:
        raise APIError(f"Disease code '{dcode}' already exists.") from exc
    log_audit(conn, actor, "CREATE", "Disease", dcode, f"Added disease {name}")
    conn.commit()
    return row_to_dict(conn.execute("SELECT * FROM disease_catalog WHERE id = ?", (cur.lastrowid,)).fetchone()) or {}


def handle_update_disease(conn: sqlite3.Connection, disease_id: int, body: dict[str, Any], actor: str) -> dict[str, Any]:
    existing = conn.execute("SELECT * FROM disease_catalog WHERE id = ?", (disease_id,)).fetchone()
    if not existing:
        raise APIError("Disease record not found.", status=404)
    book_id = int(body["book_id"]) if body.get("book_id") else (None if body.get("book_id") == "" else existing["book_id"])
    conn.execute(
        """
        UPDATE disease_catalog
        SET name = ?, modern_name = ?, category = ?, dosha = ?, symptoms = ?,
            chikitsa_line = ?, panchakarma_advice = ?, pathya_apathya = ?, book_id = ?, book_citation = ?, notes = ?
        WHERE id = ?
        """,
        (
            str(body.get("name") or existing["name"]).strip(),
            str(body.get("modern_name") if body.get("modern_name") is not None else existing["modern_name"]),
            str(body.get("category") or existing["category"]),
            str(body.get("dosha") or existing["dosha"]),
            str(body.get("symptoms") if body.get("symptoms") is not None else existing["symptoms"]),
            str(body.get("chikitsa_line") if body.get("chikitsa_line") is not None else existing["chikitsa_line"]),
            str(body.get("panchakarma_advice") if body.get("panchakarma_advice") is not None else existing["panchakarma_advice"]),
            str(body.get("pathya_apathya") if body.get("pathya_apathya") is not None else existing["pathya_apathya"]),
            book_id,
            str(body.get("book_citation") if body.get("book_citation") is not None else existing["book_citation"]),
            str(body.get("notes") if body.get("notes") is not None else existing["notes"]),
            disease_id,
        ),
    )
    log_audit(conn, actor, "UPDATE", "Disease", existing["disease_code"], f"Updated disease {body.get('name', existing['name'])}")
    conn.commit()
    return row_to_dict(conn.execute("SELECT * FROM disease_catalog WHERE id = ?", (disease_id,)).fetchone()) or {}


def handle_delete_disease(conn: sqlite3.Connection, disease_id: int, actor: str) -> dict[str, Any]:
    existing = conn.execute("SELECT * FROM disease_catalog WHERE id = ?", (disease_id,)).fetchone()
    if not existing:
        raise APIError("Disease record not found.", status=404)
    conn.execute("DELETE FROM disease_catalog WHERE id = ?", (disease_id,))
    log_audit(conn, actor, "DELETE", "Disease", existing["disease_code"], f"Deleted {existing['name']}")
    conn.commit()
    return {"deleted": True}


def handle_list_medicine_refs(conn: sqlite3.Connection, q: str = "", medicine_type: str = "") -> list[dict[str, Any]]:
    like = f"%{q.strip()}%"
    return rows_to_dicts(
        conn.execute(
            """
            SELECT mr.*, COALESCE(b.title, '') AS book_title
            FROM medicine_references mr
            LEFT JOIN reference_books b ON b.id = mr.book_id
            WHERE (? = '' OR ? = 'all' OR mr.medicine_type = ?)
              AND (? = '' OR mr.medicine_name LIKE ? OR mr.ingredients LIKE ? OR mr.indications LIKE ? OR mr.book_citation LIKE ?)
            ORDER BY mr.medicine_type ASC, mr.medicine_name ASC
            """,
            (medicine_type, medicine_type, medicine_type, q.strip(), like, like, like, like),
        ).fetchall()
    )


def handle_create_medicine_ref(conn: sqlite3.Connection, body: dict[str, Any], actor: str) -> dict[str, Any]:
    mname = str(body.get("medicine_name") or "").strip()
    if not mname:
        raise APIError("Medicine name is required.")
    rcode = str(body.get("ref_code") or "").strip() or next_code(conn, "medicine_references", "ref_code", "MEDR-", 3)
    book_id = int(body["book_id"]) if body.get("book_id") else None
    try:
        cur = conn.execute(
            """
            INSERT INTO medicine_references (ref_code, medicine_name, medicine_type, ingredients,
                                             indications, dosage_anupana, book_id, book_citation, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                rcode,
                mname,
                str(body.get("medicine_type") or "Churna (Powder)"),
                str(body.get("ingredients") or ""),
                str(body.get("indications") or ""),
                str(body.get("dosage_anupana") or ""),
                book_id,
                str(body.get("book_citation") or ""),
                str(body.get("notes") or ""),
            ),
        )
    except sqlite3.IntegrityError as exc:
        raise APIError(f"Reference code '{rcode}' already exists.") from exc
    log_audit(conn, actor, "CREATE", "MedicineRef", rcode, f"Added formulation reference {mname}")
    conn.commit()
    return row_to_dict(conn.execute("SELECT * FROM medicine_references WHERE id = ?", (cur.lastrowid,)).fetchone()) or {}


def handle_update_medicine_ref(conn: sqlite3.Connection, ref_id: int, body: dict[str, Any], actor: str) -> dict[str, Any]:
    existing = conn.execute("SELECT * FROM medicine_references WHERE id = ?", (ref_id,)).fetchone()
    if not existing:
        raise APIError("Medicine reference not found.", status=404)
    book_id = int(body["book_id"]) if body.get("book_id") else (None if body.get("book_id") == "" else existing["book_id"])
    mname = str(body.get("medicine_name") or existing["medicine_name"]).strip()
    conn.execute(
        """
        UPDATE medicine_references
        SET medicine_name = ?, medicine_type = ?, ingredients = ?, indications = ?, dosage_anupana = ?, book_id = ?, book_citation = ?, notes = ?
        WHERE id = ?
        """,
        (
            mname,
            str(body.get("medicine_type") or existing["medicine_type"]),
            str(body.get("ingredients") if body.get("ingredients") is not None else existing["ingredients"]),
            str(body.get("indications") if body.get("indications") is not None else existing["indications"]),
            str(body.get("dosage_anupana") if body.get("dosage_anupana") is not None else existing["dosage_anupana"]),
            book_id,
            str(body.get("book_citation") if body.get("book_citation") is not None else existing["book_citation"]),
            str(body.get("notes") if body.get("notes") is not None else existing["notes"]),
            ref_id,
        ),
    )
    log_audit(conn, actor, "UPDATE", "MedicineRef", existing["ref_code"], f"Updated formulation {mname}")
    conn.commit()
    return row_to_dict(conn.execute("SELECT * FROM medicine_references WHERE id = ?", (ref_id,)).fetchone()) or {}


def handle_delete_medicine_ref(conn: sqlite3.Connection, ref_id: int, actor: str) -> dict[str, Any]:
    existing = conn.execute("SELECT * FROM medicine_references WHERE id = ?", (ref_id,)).fetchone()
    if not existing:
        raise APIError("Medicine reference not found.", status=404)
    conn.execute("DELETE FROM medicine_references WHERE id = ?", (ref_id,))
    log_audit(conn, actor, "DELETE", "MedicineRef", existing["ref_code"], f"Deleted {existing['medicine_name']}")
    conn.commit()
    return {"deleted": True}


def handle_delete_opd(conn: sqlite3.Connection, visit_id: int, actor: str) -> dict[str, Any]:
    existing = conn.execute("SELECT * FROM opd_visits WHERE id = ?", (visit_id,)).fetchone()
    if not existing:
        raise APIError("OPD visit not found.", status=404)
    conn.execute("DELETE FROM opd_visits WHERE id = ?", (visit_id,))
    log_audit(conn, actor, "DELETE", "OPDVisit", f"T-{existing['token_no']}", f"Deleted OPD visit #{visit_id}")
    conn.commit()
    return {"deleted": True}


def handle_delete_panchakarma_session(conn: sqlite3.Connection, session_id: int, actor: str) -> dict[str, Any]:
    existing = conn.execute("SELECT * FROM panchakarma_sessions WHERE id = ?", (session_id,)).fetchone()
    if not existing:
        raise APIError("Panchakarma session not found.", status=404)
    conn.execute("DELETE FROM panchakarma_sessions WHERE id = ?", (session_id,))
    log_audit(conn, actor, "DELETE", "Panchakarma", existing["session_no"], f"Deleted session {existing['therapy_name']}")
    conn.commit()
    return {"deleted": True}


def handle_delete_lab_order(conn: sqlite3.Connection, order_id: int, actor: str) -> dict[str, Any]:
    existing = conn.execute("SELECT * FROM lab_orders WHERE id = ?", (order_id,)).fetchone()
    if not existing:
        raise APIError("Lab order not found.", status=404)
    conn.execute("DELETE FROM lab_orders WHERE id = ?", (order_id,))
    log_audit(conn, actor, "DELETE", "LabOrder", existing["order_no"], f"Deleted lab order {existing['test_name']}")
    conn.commit()
    return {"deleted": True}


def handle_delete_invoice(conn: sqlite3.Connection, invoice_id: int, actor: str) -> dict[str, Any]:
    existing = conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
    if not existing:
        raise APIError("Invoice not found.", status=404)
    conn.execute("DELETE FROM invoices WHERE id = ?", (invoice_id,))
    log_audit(conn, actor, "DELETE", "Invoice", existing["invoice_no"], f"Deleted invoice {existing['invoice_no']}")
    conn.commit()
    return {"deleted": True}

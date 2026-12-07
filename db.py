"""SQLite database schema, safe migrations, security helpers, and Ayurvedic Hospital sample data."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

from ayurved_catalog_data import CLASSICAL_BOOKS, CLASSICAL_DISEASES, CLASSICAL_MED_REFS

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DEFAULT_DB_PATH = DATA_DIR / "hospital.db"


def get_db_path() -> Path:
    """Return configured database path (overridable via HOSPITAL_DB_PATH for tests)."""
    override = os.environ.get("HOSPITAL_DB_PATH")
    if override:
        path = Path(override)
        path.parent.mkdir(parents=True, exist_ok=True)
        return path
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    return DEFAULT_DB_PATH


def get_connection(db_path: Path | None = None) -> sqlite3.Connection:
    """Open a SQLite connection configured with foreign keys and Row dict access."""
    path = db_path or get_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = WAL;")
    return conn


def hash_pin(pin: str) -> str:
    """Hash a numeric or alphanumeric PIN using PBKDF2-HMAC-SHA256 with random salt."""
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), salt.encode("utf-8"), 120_000).hex()
    return f"pbkdf2${salt}${digest}"


def verify_pin(pin: str, stored_hash: str) -> bool:
    """Constant-time verification of a PIN against a stored PBKDF2 hash."""
    if not stored_hash or not stored_hash.startswith("pbkdf2$"):
        return False
    parts = stored_hash.split("$", 2)
    if len(parts) != 3:
        return False
    _, salt, expected = parts
    candidate = hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), salt.encode("utf-8"), 120_000).hex()
    return hmac.compare_digest(candidate, expected)


def now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def today_iso() -> str:
    return date.today().strftime("%Y-%m-%d")


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS staff (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    staff_code TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    role TEXT NOT NULL,
    department TEXT NOT NULL DEFAULT 'Kayachikitsa',
    specialty TEXT NOT NULL DEFAULT '',
    qualification TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    consultation_fee REAL NOT NULL DEFAULT 0,
    salary REAL NOT NULL DEFAULT 0,
    shift_pattern TEXT NOT NULL DEFAULT 'Morning (08:00-16:00)',
    on_duty INTEGER NOT NULL DEFAULT 1,
    active INTEGER NOT NULL DEFAULT 1,
    pin_hash TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS patients (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uhid TEXT UNIQUE NOT NULL,
    full_name TEXT NOT NULL,
    age INTEGER NOT NULL DEFAULT 0,
    dob TEXT NOT NULL DEFAULT '',
    gender TEXT NOT NULL DEFAULT 'Other',
    blood_group TEXT NOT NULL DEFAULT '',
    prakriti TEXT NOT NULL DEFAULT 'Not Assessed',
    agni TEXT NOT NULL DEFAULT 'Sama',
    koshtha TEXT NOT NULL DEFAULT 'Madhyama',
    phone TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    address TEXT NOT NULL DEFAULT '',
    city TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT '',
    emergency_contact TEXT NOT NULL DEFAULT '',
    allergies TEXT NOT NULL DEFAULT 'None known',
    chronic_conditions TEXT NOT NULL DEFAULT 'None',
    insurance_provider TEXT NOT NULL DEFAULT '',
    insurance_id TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    gynec_history_json TEXT NOT NULL DEFAULT '{}',
    referred_by_doctor TEXT NOT NULL DEFAULT '',
    previous_hospital TEXT NOT NULL DEFAULT '',
    previous_treatment TEXT NOT NULL DEFAULT '',
    custom_fields_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS wards (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    ward_type TEXT NOT NULL,
    floor TEXT NOT NULL DEFAULT 'Ground Floor',
    daily_rate REAL NOT NULL DEFAULT 1500,
    description TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS beds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ward_id INTEGER NOT NULL REFERENCES wards(id) ON DELETE CASCADE,
    bed_number TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL DEFAULT 'Available',
    current_admission_id INTEGER
);

CREATE TABLE IF NOT EXISTS admissions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ipd_no TEXT UNIQUE NOT NULL,
    patient_id INTEGER NOT NULL REFERENCES patients(id) ON DELETE CASCADE,
    bed_id INTEGER REFERENCES beds(id) ON DELETE SET NULL,
    doctor_id INTEGER REFERENCES staff(id) ON DELETE SET NULL,
    admitted_at TEXT NOT NULL,
    discharged_at TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'Admitted',
    admission_reason TEXT NOT NULL DEFAULT '',
    provisional_diagnosis TEXT NOT NULL DEFAULT '',
    final_diagnosis TEXT NOT NULL DEFAULT '',
    discharge_summary TEXT NOT NULL DEFAULT '',
    discharge_instructions TEXT NOT NULL DEFAULT '',
    discharge_medications TEXT NOT NULL DEFAULT '',
    advance_amount REAL NOT NULL DEFAULT 0,
    final_invoice_id INTEGER,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ipd_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    admission_id INTEGER NOT NULL REFERENCES admissions(id) ON DELETE CASCADE,
    recorded_at TEXT NOT NULL,
    note_type TEXT NOT NULL DEFAULT 'Vaidya Round',
    recorded_by TEXT NOT NULL DEFAULT '',
    vitals_json TEXT NOT NULL DEFAULT '{}',
    notes TEXT NOT NULL DEFAULT '',
    charge_amount REAL NOT NULL DEFAULT 0,
    billed INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS opd_visits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token_no INTEGER NOT NULL,
    visit_date TEXT NOT NULL,
    patient_id INTEGER NOT NULL REFERENCES patients(id) ON DELETE CASCADE,
    doctor_id INTEGER REFERENCES staff(id) ON DELETE SET NULL,
    department TEXT NOT NULL DEFAULT 'Kayachikitsa',
    visit_type TEXT NOT NULL DEFAULT 'Consultation',
    status TEXT NOT NULL DEFAULT 'Waiting',
    chief_complaint TEXT NOT NULL DEFAULT '',
    vitals_json TEXT NOT NULL DEFAULT '{}',
    ayurved_exam_json TEXT NOT NULL DEFAULT '{}',
    custom_fields_json TEXT NOT NULL DEFAULT '{}',
    diagnosis TEXT NOT NULL DEFAULT '',
    clinical_notes TEXT NOT NULL DEFAULT '',
    follow_up_date TEXT NOT NULL DEFAULT '',
    referred_by_doctor TEXT NOT NULL DEFAULT '',
    previous_treatment TEXT NOT NULL DEFAULT '',
    consultation_fee REAL NOT NULL DEFAULT 0,
    invoice_id INTEGER,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS prescriptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    opd_visit_id INTEGER REFERENCES opd_visits(id) ON DELETE SET NULL,
    admission_id INTEGER REFERENCES admissions(id) ON DELETE SET NULL,
    patient_id INTEGER NOT NULL REFERENCES patients(id) ON DELETE CASCADE,
    doctor_id INTEGER REFERENCES staff(id) ON DELETE SET NULL,
    prescribed_at TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    pathya TEXT NOT NULL DEFAULT '',
    apathya TEXT NOT NULL DEFAULT '',
    dispensed INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS prescription_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    prescription_id INTEGER NOT NULL REFERENCES prescriptions(id) ON DELETE CASCADE,
    medicine_id INTEGER,
    medicine_name TEXT NOT NULL,
    dosage TEXT NOT NULL DEFAULT '',
    frequency TEXT NOT NULL DEFAULT '',
    anupana TEXT NOT NULL DEFAULT '',
    duration TEXT NOT NULL DEFAULT '',
    quantity INTEGER NOT NULL DEFAULT 1,
    instructions TEXT NOT NULL DEFAULT '',
    dispensed_qty INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS suppliers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    phone TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    address TEXT NOT NULL DEFAULT '',
    gst_no TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS medicines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    medicine_code TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL,
    generic_name TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT 'Churna',
    batch_no TEXT NOT NULL DEFAULT '',
    expiry_date TEXT NOT NULL DEFAULT '',
    quantity INTEGER NOT NULL DEFAULT 0,
    unit TEXT NOT NULL DEFAULT 'Units',
    reorder_level INTEGER NOT NULL DEFAULT 20,
    purchase_price REAL NOT NULL DEFAULT 0,
    selling_price REAL NOT NULL DEFAULT 0,
    supplier TEXT NOT NULL DEFAULT '',
    rack_location TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS medicine_batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    medicine_id INTEGER NOT NULL REFERENCES medicines(id) ON DELETE CASCADE,
    supplier_id INTEGER REFERENCES suppliers(id) ON DELETE SET NULL,
    supplier_name TEXT NOT NULL DEFAULT '',
    batch_no TEXT NOT NULL,
    expiry_date TEXT NOT NULL DEFAULT '',
    qty_received REAL NOT NULL DEFAULT 0,
    remaining_qty REAL NOT NULL DEFAULT 0,
    purchase_cost REAL NOT NULL DEFAULT 0,
    selling_price REAL NOT NULL DEFAULT 0,
    invoice_ref TEXT NOT NULL DEFAULT '',
    total_cost REAL NOT NULL DEFAULT 0,
    paid_amount REAL NOT NULL DEFAULT 0,
    balance_due REAL NOT NULL DEFAULT 0,
    received_date TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS supplier_payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    supplier_id INTEGER REFERENCES suppliers(id) ON DELETE SET NULL,
    batch_id INTEGER REFERENCES medicine_batches(id) ON DELETE SET NULL,
    payment_date TEXT NOT NULL,
    amount REAL NOT NULL,
    method TEXT NOT NULL DEFAULT 'Bank Transfer',
    reference_no TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS stock_movements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    medicine_id INTEGER NOT NULL REFERENCES medicines(id) ON DELETE CASCADE,
    batch_id INTEGER,
    batch_no TEXT NOT NULL DEFAULT '',
    movement_type TEXT NOT NULL,
    direction TEXT NOT NULL DEFAULT 'IN',
    quantity_delta INTEGER NOT NULL,
    unit_cost REAL NOT NULL DEFAULT 0,
    balance_after INTEGER NOT NULL,
    reference TEXT NOT NULL DEFAULT '',
    actor TEXT NOT NULL DEFAULT 'System',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS panchakarma_catalog (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    therapy_code TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'Purvakarma',
    duration_mins INTEGER NOT NULL DEFAULT 45,
    price REAL NOT NULL DEFAULT 800,
    default_oil TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS panchakarma_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_no TEXT UNIQUE NOT NULL,
    patient_id INTEGER NOT NULL REFERENCES patients(id) ON DELETE CASCADE,
    doctor_id INTEGER REFERENCES staff(id) ON DELETE SET NULL,
    therapist_id INTEGER REFERENCES staff(id) ON DELETE SET NULL,
    opd_visit_id INTEGER REFERENCES opd_visits(id) ON DELETE SET NULL,
    admission_id INTEGER REFERENCES admissions(id) ON DELETE SET NULL,
    therapy_id INTEGER REFERENCES panchakarma_catalog(id) ON DELETE SET NULL,
    therapy_name TEXT NOT NULL,
    session_date TEXT NOT NULL,
    day_number INTEGER NOT NULL DEFAULT 1,
    total_days INTEGER NOT NULL DEFAULT 1,
    room_name TEXT NOT NULL DEFAULT 'Panchakarma Room 1',
    oil_or_medicine TEXT NOT NULL DEFAULT '',
    price REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'Scheduled',
    notes TEXT NOT NULL DEFAULT '',
    referred_by_doctor TEXT NOT NULL DEFAULT '',
    invoice_id INTEGER,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS lab_tests_catalog (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    test_code TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'Biochemistry',
    sample_type TEXT NOT NULL DEFAULT 'Blood',
    price REAL NOT NULL DEFAULT 300,
    reference_range TEXT NOT NULL DEFAULT '',
    unit TEXT NOT NULL DEFAULT '',
    parameters_json TEXT NOT NULL DEFAULT '[]'
);

CREATE TABLE IF NOT EXISTS lab_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_no TEXT UNIQUE NOT NULL,
    patient_id INTEGER NOT NULL REFERENCES patients(id) ON DELETE CASCADE,
    doctor_id INTEGER REFERENCES staff(id) ON DELETE SET NULL,
    opd_visit_id INTEGER REFERENCES opd_visits(id) ON DELETE SET NULL,
    admission_id INTEGER REFERENCES admissions(id) ON DELETE SET NULL,
    test_id INTEGER REFERENCES lab_tests_catalog(id) ON DELETE SET NULL,
    test_name TEXT NOT NULL,
    price REAL NOT NULL DEFAULT 0,
    priority TEXT NOT NULL DEFAULT 'Routine',
    status TEXT NOT NULL DEFAULT 'Ordered',
    ordered_at TEXT NOT NULL,
    completed_at TEXT NOT NULL DEFAULT '',
    results_json TEXT NOT NULL DEFAULT '[]',
    overall_flag TEXT NOT NULL DEFAULT 'Pending',
    technician_notes TEXT NOT NULL DEFAULT '',
    verified_by TEXT NOT NULL DEFAULT '',
    referred_by_doctor TEXT NOT NULL DEFAULT '',
    invoice_id INTEGER
);

CREATE TABLE IF NOT EXISTS invoices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_no TEXT UNIQUE NOT NULL,
    patient_id INTEGER REFERENCES patients(id) ON DELETE SET NULL,
    source_type TEXT NOT NULL DEFAULT 'General',
    source_id INTEGER,
    invoice_date TEXT NOT NULL,
    subtotal REAL NOT NULL DEFAULT 0,
    discount_amount REAL NOT NULL DEFAULT 0,
    tax_rate REAL NOT NULL DEFAULT 0,
    tax_amount REAL NOT NULL DEFAULT 0,
    total_amount REAL NOT NULL DEFAULT 0,
    paid_amount REAL NOT NULL DEFAULT 0,
    balance_due REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'Unpaid',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS invoice_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_id INTEGER NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
    category TEXT NOT NULL DEFAULT 'Service',
    description TEXT NOT NULL,
    quantity REAL NOT NULL DEFAULT 1,
    unit_price REAL NOT NULL DEFAULT 0,
    total_price REAL NOT NULL DEFAULT 0,
    cogs_amount REAL NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_id INTEGER NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
    payment_date TEXT NOT NULL,
    amount REAL NOT NULL,
    method TEXT NOT NULL DEFAULT 'Cash',
    reference_no TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS expenses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    expense_date TEXT NOT NULL,
    category TEXT NOT NULL,
    description TEXT NOT NULL,
    vendor TEXT NOT NULL DEFAULT '',
    amount REAL NOT NULL DEFAULT 0,
    payment_method TEXT NOT NULL DEFAULT 'Cash',
    reference_no TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS staff_attendance (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    staff_id INTEGER NOT NULL REFERENCES staff(id) ON DELETE CASCADE,
    att_date TEXT NOT NULL,
    shift TEXT NOT NULL DEFAULT 'Morning',
    status TEXT NOT NULL DEFAULT 'Present',
    notes TEXT NOT NULL DEFAULT '',
    UNIQUE(staff_id, att_date)
);

CREATE TABLE IF NOT EXISTS medicine_returns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    return_no TEXT UNIQUE NOT NULL,
    patient_id INTEGER REFERENCES patients(id) ON DELETE SET NULL,
    invoice_id INTEGER REFERENCES invoices(id) ON DELETE SET NULL,
    medicine_id INTEGER NOT NULL REFERENCES medicines(id) ON DELETE CASCADE,
    batch_id INTEGER REFERENCES medicine_batches(id) ON DELETE SET NULL,
    batch_no TEXT NOT NULL DEFAULT '',
    quantity INTEGER NOT NULL,
    unit_price REAL NOT NULL DEFAULT 0,
    refund_amount REAL NOT NULL DEFAULT 0,
    refund_method TEXT NOT NULL DEFAULT 'Cash',
    reason TEXT NOT NULL DEFAULT '',
    actor TEXT NOT NULL DEFAULT 'System',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reference_books (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    book_code TEXT UNIQUE NOT NULL,
    title TEXT NOT NULL,
    author TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT 'Classical Samhita',
    language TEXT NOT NULL DEFAULT 'Sanskrit / Hindi / English',
    description TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS disease_catalog (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    disease_code TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    modern_name TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT 'Kayachikitsa',
    dosha TEXT NOT NULL DEFAULT 'Tridosha',
    symptoms TEXT NOT NULL DEFAULT '',
    chikitsa_line TEXT NOT NULL DEFAULT '',
    panchakarma_advice TEXT NOT NULL DEFAULT '',
    pathya_apathya TEXT NOT NULL DEFAULT '',
    book_id INTEGER REFERENCES reference_books(id) ON DELETE SET NULL,
    book_citation TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS medicine_references (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ref_code TEXT UNIQUE NOT NULL,
    medicine_name TEXT NOT NULL,
    medicine_type TEXT NOT NULL DEFAULT 'Churna (Powder)',
    ingredients TEXT NOT NULL DEFAULT '',
    indications TEXT NOT NULL DEFAULT '',
    dosage_anupana TEXT NOT NULL DEFAULT '',
    book_id INTEGER REFERENCES reference_books(id) ON DELETE SET NULL,
    book_citation TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    actor TEXT NOT NULL DEFAULT 'Vaidya Admin',
    action TEXT NOT NULL,
    entity TEXT NOT NULL,
    entity_id TEXT NOT NULL DEFAULT '',
    details TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_patients_uhid ON patients(uhid);
CREATE INDEX IF NOT EXISTS idx_patients_phone ON patients(phone);
CREATE INDEX IF NOT EXISTS idx_opd_date ON opd_visits(visit_date);
CREATE INDEX IF NOT EXISTS idx_admissions_status ON admissions(status);
CREATE INDEX IF NOT EXISTS idx_invoices_date ON invoices(invoice_date);
CREATE INDEX IF NOT EXISTS idx_lab_status ON lab_orders(status);
CREATE INDEX IF NOT EXISTS idx_medicines_expiry ON medicines(expiry_date);
CREATE INDEX IF NOT EXISTS idx_pk_date ON panchakarma_sessions(session_date);
CREATE INDEX IF NOT EXISTS idx_batches_med ON medicine_batches(medicine_id, received_date, id);
CREATE INDEX IF NOT EXISTS idx_stock_mov_date ON stock_movements(created_at);
"""


DEFAULT_CUSTOMIZER_CONFIG = {
    "theme": {
        "primary": "#0f766e",
        "primary_hover": "#0d9488",
        "sidebar_bg": "#0f172a",
        "sidebar_mode": "dark",
        "bg_canvas": "#f4f7fa",
        "bg_surface": "#ffffff",
        "text_primary": "#0f172a",
        "font_family": "system",
        "font_scale": "14",
        "corner_style": "rounded",
        "density": "comfortable",
    },
    "brand_sub": "Ayurvedic Hospital HMS",
    "default_route": "dashboard",
    "dashboard_banner": "",
    "logo_data_url": "",
    "nav_labels": {
        "dashboard": "Dashboard",
        "opd": "OPD & Queue",
        "patients": "Patients & EMR",
        "panchakarma": "Panchakarma",
        "pharmacy": "Pharmacy",
        "suppliers": "Suppliers",
        "reference": "Reference Books",
        "lab": "Laboratory",
        "billing": "Billing & Accounts",
        "staff": "Doctors & Staff",
        "reports": "Reports & Export",
        "customize": "Customize App",
        "settings": "Settings & Backup",
    },
    "nav_icons": {
        "dashboard": "📊",
        "opd": "🩺",
        "patients": "🗂️",
        "panchakarma": "🌿",
        "pharmacy": "💊",
        "suppliers": "🏭",
        "reference": "📚",
        "lab": "🔬",
        "billing": "🧾",
        "staff": "👩‍⚕️",
        "reports": "📈",
        "customize": "🎨",
        "settings": "⚙️",
    },
    "route_subtitles": {
        "dashboard": "Live OPD, Panchakarma, pharmacy & financial overview",
        "opd": "Outpatient tokens, triage vitals, consultations & Rx",
        "patients": "Patient registry, Prakriti, Agni, longitudinal history & ledger",
        "panchakarma": "Therapy rooms, therapists, multi-day courses & medicated oils",
        "pharmacy": "Medicines, purchase batches, FIFO dispensing, returns & stock ledger",
        "suppliers": "Distributors, batch purchases, supplier dues & payment ledger",
        "reference": "Classical Granthas, all Ayurvedic disease guides & formulation references",
        "lab": "Test orders, sample tracking, verified reports & catalog",
        "billing": "Patient invoices, split payments & hospital cashbook expenses",
        "staff": "Medical team directory, shifts & daily attendance",
        "reports": "Date-range financials, P&L statement, inventory valuation & CSV exports",
        "customize": "Customize theme colors, fonts, layout, labels, forms, lists, print templates & catalogs",
        "settings": "Letterhead profile, Google Drive sync, PIN lock & reset",
    },
    "hidden_modules": [],
    "dashboard_widgets": {
        "show_chart": True,
        "show_opd_queue": True,
        "show_panchakarma": True,
        "show_alerts": True,
        "show_revenue_kpi": True,
        "show_followups": True,
        "show_quick_ops": True,
        "show_recent_patients": True,
    },
    "form_sections": {
        "show_prakriti": True,
        "show_agni": True,
        "show_koshtha": True,
        "show_gynec": True,
        "show_referral": True,
        "show_blood_group": True,
        "show_city_state": True,
        "show_emergency": True,
        "show_allergies": True,
        "show_chronic": True,
    },
    "field_labels": {
        "patient_name": "Full Name",
        "patient_id": "Patient ID",
        "phone": "Phone Number",
        "prakriti": "Prakriti (Body Constitution)",
        "agni": "Agni (Digestive Fire)",
        "koshtha": "Koshtha (Bowel Nature)",
        "diagnosis": "Roga Vinishchaya (Diagnosis)",
        "chief_complaint": "Chief Complaint (Lakshana)",
        "pathya": "Pathya (Recommended Diet)",
        "apathya": "Apathya (Foods / Habits to Avoid)",
        "anupana": "Anupana (Vehicle)",
    },
    "print_config": {
        "show_logo": True,
        "show_address": True,
        "show_reg_no": True,
        "body_font_size": "13",
        "signature_label": "Authorized Signatory",
        "invoice_title": "HOSPITAL BILL / RECEIPT",
        "show_referral_on_rx": True,
        "show_gynec_on_rx": True,
        "show_prakriti_on_rx": True,
    },
    "lists": {
        "departments": ["Kayachikitsa", "Panchakarma", "Shalya Tantra", "Prasuti & Balaroga", "Shalakya", "Rasayana"],
        "prakriti_options": ["Not Assessed", "Vata", "Pitta", "Kapha", "Vata-Pitta", "Pitta-Kapha", "Vata-Kapha", "Tridoshaja"],
        "agni_options": ["Sama", "Vishama", "Tikshna", "Manda"],
        "koshtha_options": ["Madhyama", "Mridu", "Krura"],
        "anupana_presets": ["Warm Water (Ushnajala)", "Honey (Madhu)", "Cow Ghee (Ghrita)", "Warm Milk", "Lukewarm Buttermilk (Takra)", "Ginger Juice"],
        "dosage_frequencies": ["1-0-1 (After Meals)", "1-0-1 (Before Meals)", "1-1-1 (TDS)", "0-0-1 (Bedtime)", "1-0-0 (Morning Empty Stomach)", "SOS"],
        "payment_methods": ["Cash", "UPI", "Card", "Bank Transfer", "Free / Seva"],
        "therapy_rooms": ["Panchakarma Room 1", "Panchakarma Room 2", "Shirodhara Suite", "Swedana / Steam Cabin", "Kriyakalpa Room"],
        "medicine_categories": [
            "Churna (Powder)",
            "Vati / Gutika (Tablets / Pills)",
            "Guggulu",
            "Kwath / Kashayam (Decoction)",
            "Asava / Arishta (Fermented Liquid)",
            "Tailam (Medicated Oil)",
            "Ghritam (Medicated Ghee)",
            "Avaleha / Pak / Modaka (Electuary)",
            "Rasa / Bhasma / Pishti / Parpati",
            "Lepa / Malahar / Upanaha (External)",
            "Swarasa / Hima / Phanta (Infusions)",
            "Ark (Distillate)",
            "Netra / Nasya / Karna Bindu (Drops)",
            "Kshara / Lavana / Mashi",
            "Capsule / Syrup (Proprietary)",
            "Raw Herb / Single Dravya",
            "Consumable",
        ],
        "expense_categories": ["Salaries", "Medicines & Supplies", "Utilities", "Equipment", "Maintenance", "Housekeeping", "Other"],
        "return_reasons": ["Extra unused medicine returned", "Course changed by Vaidya", "Patient intolerance / Allergy", "Replaced / Exchanged", "Near expiry exchange"],
        "chief_complaint_presets": [
            "Sandhishoola (Joint Pain)",
            "Amlapitta (Acidity)",
            "Agnimandya (Low Digestion)",
            "Vibandha (Constipation)",
            "Katishoola (Backache)",
            "Nidranasha (Insomnia)",
            "Shwasa / Kasa (Cough)",
            "Twak Vikara (Skin Disorder)",
            "Shirahshoola (Headache)",
            "Prameha / Madhumeha",
            "Artava Kshaya (Irregular Cycles)",
            "Daurbalya (Weakness)",
        ],
        "custom_medicine_suggestions": [],
    },
    "defaults": {
        "patient_id_prefix": "UHID-",
        "invoice_prefix": "INV-",
        "default_city": "",
        "default_state": "",
        "consultation_fee": 500,
        "medicine_reorder_level": 20,
        "rx_duration": "15 Days",
        "rx_title": "AYURVEDIC PRESCRIPTION (CHIKITSA PATRA)",
        "show_vitals_on_rx": True,
        "show_nadi_on_rx": True,
        "show_pathya_on_rx": True,
    },
    "custom_patient_fields": [
        {"key": "occupation", "label": "Occupation", "type": "text"},
    ],
    "custom_opd_fields": [
        {"key": "diet_habit", "label": "Diet Habit (Veg / Mixed)", "type": "text"},
        {"key": "sleep_quality", "label": "Nidra (Sleep Pattern)", "type": "text"},
    ],
}

DEFAULT_SETTINGS = {
    "hospital_name": "Dhanvantari Ayurved Chikitsalaya & Panchakarma Kendra",
    "tagline": "Authentic Ayurveda • Panchakarma • Holistic Healing",
    "director_name": "Vaidya R. K. Sharma (B.A.M.S., M.D. Ayurved)",
    "registration_no": "AYUSH/HOS/2026/1042",
    "address": "142 Dhanvantari Marg, Civil Lines",
    "phone": "+91 98765 43210",
    "email": "care@dhanvantariayurved.local",
    "currency_symbol": "₹",
    "tax_rate": "0",
    "print_footer": "Shubhamastu • Follow Pathya-Apathya & Anupana as advised • Panchakarma & Chikitsa Kendra",
    "pin_lock_enabled": "0",
    "sample_data_loaded": "0",
    "backup_auto_enabled": "1",
    "backup_interval_minutes": "360",
    "backup_max_keep": "10",
    "backup_local_folder": "",
    "last_local_backup_at": "",
    "last_gdrive_backup_at": "",
    "last_backup_status": "",
    "app_customizer_json": json.dumps(DEFAULT_CUSTOMIZER_CONFIG),
}


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def init_db(db_path: Path | None = None, seed: bool = True) -> None:
    """Initialize schema, run safe column migrations, default settings, and sample data."""
    conn = get_connection(db_path)
    try:
        conn.executescript(SCHEMA_SQL)
        # Safe migrations for pre-existing DBs
        _ensure_column(conn, "patients", "prakriti", "TEXT NOT NULL DEFAULT 'Not Assessed'")
        _ensure_column(conn, "patients", "agni", "TEXT NOT NULL DEFAULT 'Sama'")
        _ensure_column(conn, "patients", "koshtha", "TEXT NOT NULL DEFAULT 'Madhyama'")
        _ensure_column(conn, "patients", "city", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "patients", "state", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "patients", "gynec_history_json", "TEXT NOT NULL DEFAULT '{}'")
        _ensure_column(conn, "patients", "referred_by_doctor", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "patients", "previous_hospital", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "patients", "previous_treatment", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "patients", "custom_fields_json", "TEXT NOT NULL DEFAULT '{}'")
        _ensure_column(conn, "opd_visits", "ayurved_exam_json", "TEXT NOT NULL DEFAULT '{}'")
        _ensure_column(conn, "opd_visits", "referred_by_doctor", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "opd_visits", "previous_treatment", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "opd_visits", "custom_fields_json", "TEXT NOT NULL DEFAULT '{}'")
        _ensure_column(conn, "panchakarma_sessions", "referred_by_doctor", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "lab_orders", "referred_by_doctor", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "prescriptions", "pathya", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "prescriptions", "apathya", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "prescription_items", "anupana", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "medicines", "medicine_code", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "stock_movements", "batch_id", "INTEGER")
        _ensure_column(conn, "stock_movements", "batch_no", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "stock_movements", "direction", "TEXT NOT NULL DEFAULT 'IN'")
        _ensure_column(conn, "stock_movements", "unit_cost", "REAL NOT NULL DEFAULT 0")
        _ensure_column(conn, "stock_movements", "actor", "TEXT NOT NULL DEFAULT 'System'")
        _ensure_column(conn, "invoice_items", "cogs_amount", "REAL NOT NULL DEFAULT 0")

        # Backfill stock_movements direction & medicine_batches for pre-existing DBs
        conn.execute("UPDATE stock_movements SET direction = CASE WHEN quantity_delta < 0 THEN 'OUT' ELSE 'IN' END WHERE direction = '' OR direction IS NULL")
        existing_meds = conn.execute("SELECT * FROM medicines ORDER BY id").fetchall()
        for med in existing_meds:
            if not (med["medicine_code"] or "").strip():
                conn.execute("UPDATE medicines SET medicine_code = ? WHERE id = ?", (f"MED-{med['id']:03d}", med["id"]))
            sup_name = (med["supplier"] or "").strip()
            sup_id = None
            if sup_name:
                conn.execute(
                    "INSERT OR IGNORE INTO suppliers (name, created_at) VALUES (?, ?)",
                    (sup_name, now_iso()),
                )
                srow = conn.execute("SELECT id FROM suppliers WHERE name = ?", (sup_name,)).fetchone()
                sup_id = srow["id"] if srow else None
            bcount = conn.execute("SELECT COUNT(*) FROM medicine_batches WHERE medicine_id = ?", (med["id"],)).fetchone()[0]
            if bcount == 0 and (med["quantity"] or 0) > 0:
                bno = (med["batch_no"] or "").strip() or f"INIT-{med['id']:03d}"
                qty = float(med["quantity"] or 0)
                pcost = float(med["purchase_price"] or 0)
                sprice = float(med["selling_price"] or 0)
                tcost = round(qty * pcost, 2)
                b_id = conn.execute(
                    """
                    INSERT INTO medicine_batches (medicine_id, supplier_id, supplier_name, batch_no, expiry_date,
                                                  qty_received, remaining_qty, purchase_cost, selling_price,
                                                  invoice_ref, total_cost, paid_amount, balance_due, received_date, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPENING', ?, ?, 0, ?, ?)
                    """,
                    (med["id"], sup_id, sup_name, bno, med["expiry_date"] or "", qty, qty, pcost, sprice, tcost, tcost, today_iso(), now_iso()),
                ).lastrowid
                conn.execute(
                    "UPDATE stock_movements SET batch_id = ?, batch_no = ?, unit_cost = ? WHERE medicine_id = ? AND batch_id IS NULL",
                    (b_id, bno, pcost, med["id"]),
                )

        for key, val in DEFAULT_SETTINGS.items():
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                (key, val),
            )
        # Ensure app_customizer_json includes new medicine types and Reference Books nav label if missing
        cust_row = conn.execute("SELECT value FROM settings WHERE key = 'app_customizer_json'").fetchone()
        if cust_row:
            try:
                cust_obj = json.loads(cust_row["value"] or "{}")
                changed = False
                nav_l = cust_obj.setdefault("nav_labels", {})
                for nk, nv in DEFAULT_CUSTOMIZER_CONFIG["nav_labels"].items():
                    if nk not in nav_l:
                        nav_l[nk] = nv
                        changed = True
                lists_obj = cust_obj.setdefault("lists", {})
                med_cats = lists_obj.get("medicine_categories") or []
                for mc in DEFAULT_CUSTOMIZER_CONFIG["lists"]["medicine_categories"]:
                    base_mc = mc.split(" (")[0]
                    if mc not in med_cats and base_mc not in med_cats:
                        med_cats.append(mc)
                        changed = True
                if changed:
                    lists_obj["medicine_categories"] = med_cats
                    conn.execute(
                        "INSERT OR REPLACE INTO settings (key, value) VALUES ('app_customizer_json', ?)",
                        (json.dumps(cust_obj),),
                    )
            except Exception:
                pass
        conn.commit()

        if seed:
            seed_master_catalogs(conn)
            if os.environ.get("HOSPITAL_DEMO_SEED") == "1":
                pat_count = conn.execute("SELECT COUNT(*) FROM patients").fetchone()[0]
                if pat_count == 0:
                    seed_sample_data(conn)
    finally:
        conn.close()


def log_audit(conn: sqlite3.Connection, actor: str, action: str, entity: str, entity_id: str | int = "", details: str = "") -> None:
    conn.execute(
        """
        INSERT INTO audit_logs (created_at, actor, action, entity, entity_id, details)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (now_iso(), actor or "Vaidya Admin", action, entity, str(entity_id), details),
    )


def seed_master_catalogs(conn: sqlite3.Connection) -> None:
    """Seed essential hospital catalogs (default doctor, Panchakarma, Lab, Diseases & Reference Books) with zero patient data."""
    if conn.execute("SELECT COUNT(*) FROM staff").fetchone()[0] == 0:
        conn.execute(
            """
            INSERT INTO staff (staff_code, name, role, department, specialty, qualification, phone, email,
                               consultation_fee, salary, shift_pattern, on_duty, active, pin_hash, created_at)
            VALUES ('STF-001', 'Vaidya Rajesh Sharma', 'Admin', 'Kayachikitsa', 'Chief Ayurvedic Physician & Director',
                    'B.A.M.S., M.D. (Ayurved)', '9876500001', 'director@ayurved.local', 500, 0,
                    'Full Day (09:00-19:00)', 1, 1, ?, ?)
            """,
            (hash_pin("1234"), now_iso()),
        )

    pk_catalog = [
        ("PK-ABH", "Sarvanga Abhyanga", "Purvakarma", 45, 900, "Dhanwantharam Tailam", "Synchronized full-body warm medicated oil massage for Vata shamana"),
        ("PK-SHR", "Taila Shirodhara", "Murdhni Taila", 45, 1400, "Brahmi / Ksheerabala Tailam", "Continuous rhythmic warm medicated oil stream on forehead for stress & nidra"),
        ("PK-SWD", "Bashpa Swedana (Herbal Steam)", "Purvakarma", 20, 450, "Dashamoola Kwath Steam", "Medicated herbal steam bath post-Abhyanga to liquefy Ama"),
        ("PK-KAT", "Kati Basti (Lumbar Oil Pool)", "Sthanika Basti", 40, 850, "Mahanarayana / Sahacharadi Tailam", "Warm oil retention over lower back for Katishoola & sciatica"),
        ("PK-JAN", "Janu Basti (Knee Oil Pool)", "Sthanika Basti", 40, 850, "Ksheerabala / Murivenna Tailam", "Targeted warm oil retention over knee joint for Sandhivata"),
        ("PK-PPS", "Patra Pinda Sweda (Elakizhi)", "Swedana", 45, 1200, "Nirgundi & Eranda Patra Bolus", "Herbal leaf bolus fomentation for joint stiffness & neuromuscular pain"),
        ("PK-BST", "Matra / Yoga Basti", "Pradhana Karma", 30, 750, "Sahacharadi / Dashamoola Tailam", "Medicated enema therapy — prime Ardha-Chikitsa for Vata disorders"),
        ("PK-VAM", "Vamana Karma (Therapeutic Emesis)", "Pradhana Karma", 90, 3000, "Madanaphala Yoga + Yashti Kashaya", "Controlled Kapha Shodhana for Tamaka Shwasa, Kushtha & PCOS"),
        ("PK-VRC", "Virechana Karma", "Pradhana Karma", 60, 2500, "Trivrit Lehyam / Eranda Taila", "Supervised therapeutic purgation for Pitta & Rakta disorders"),
        ("PK-NSY", "Pratimarsha / Marsha Nasya", "Pradhana Karma", 25, 600, "Anu Tailam / Shadbindu Tailam", "Nasal drops therapy for sinusitis, migraine & cervical stiffness"),
        ("PK-RKT", "Raktamokshana (Jalauka / Siravedha)", "Pradhana Karma", 35, 1000, "Jalauka (Leech Therapy)", "Targeted bloodletting for Vatarakta, Eczema, Venous Ulcers & Sciatica"),
        ("PK-UDW", "Udwartana (Dry Herbal Massage)", "Purvakarma", 45, 950, "Triphala & Kolakulathadi Churna", "Upward herbal powder massage for Sthaulya & Kapha reduction"),
        ("PK-NTR", "Netra Tarpana", "Kriyakalpa", 30, 900, "Triphala Ghritam", "Medicated ghee pooling over eyes for digital strain & vision care"),
    ]
    for item in pk_catalog:
        conn.execute(
            """
            INSERT OR IGNORE INTO panchakarma_catalog (therapy_code, name, category, duration_mins, price, default_oil, description)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            item,
        )

    lab_catalog = [
        ("LAB-CBC", "Complete Blood Count (CBC)", "Hematology", "Whole Blood (EDTA)", 350, "Hb: 12-16 g/dL, WBC: 4-11k", "various",
         json.dumps([
             {"name": "Hemoglobin (Hb)", "unit": "g/dL", "range": "12.0 - 16.0"},
             {"name": "Total WBC Count", "unit": "cells/uL", "range": "4000 - 11000"},
             {"name": "Platelet Count", "unit": "lakh/uL", "range": "1.5 - 4.5"},
         ])),
        ("LAB-FBS", "Fasting Blood Glucose (Madhumeha Check)", "Biochemistry", "Fluoride Plasma", 180, "70 - 100", "mg/dL",
         json.dumps([{"name": "Fasting Glucose", "unit": "mg/dL", "range": "70 - 100"}])),
        ("LAB-ESR", "ESR & RA Factor (Amavata Panel)", "Roga Nidana", "Whole Blood / Serum", 450, "ESR < 20 mm/hr, RA Negative", "mm/hr",
         json.dumps([
             {"name": "ESR (Westergren)", "unit": "mm/hr", "range": "0 - 20"},
             {"name": "RA Factor", "unit": "IU/mL", "range": "< 14 (Negative)"},
         ])),
        ("LAB-LIPID", "Lipid Profile (Medoroga Panel)", "Biochemistry", "Serum", 650, "TC < 200, LDL < 100", "mg/dL",
         json.dumps([
             {"name": "Total Cholesterol", "unit": "mg/dL", "range": "< 200"},
             {"name": "Triglycerides", "unit": "mg/dL", "range": "< 150"},
             {"name": "HDL Cholesterol", "unit": "mg/dL", "range": "> 40"},
         ])),
        ("LAB-LFT", "Liver Function Test (Yakrit Panel)", "Biochemistry", "Serum", 700, "Bilirubin 0.2-1.2", "U/L",
         json.dumps([
             {"name": "Total Bilirubin", "unit": "mg/dL", "range": "0.2 - 1.2"},
             {"name": "SGOT (AST)", "unit": "U/L", "range": "5 - 40"},
             {"name": "SGPT (ALT)", "unit": "U/L", "range": "7 - 56"},
         ])),
        ("LAB-KFT", "Kidney Function Test (Vrikka Panel)", "Biochemistry", "Serum", 650, "Creatinine 0.6-1.3", "mg/dL",
         json.dumps([
             {"name": "Blood Urea", "unit": "mg/dL", "range": "15 - 40"},
             {"name": "Serum Creatinine", "unit": "mg/dL", "range": "0.6 - 1.3"},
             {"name": "Serum Uric Acid (Vatarakta)", "unit": "mg/dL", "range": "3.4 - 7.0"},
         ])),
        ("LAB-TSH", "Thyroid Profile (T3, T4, TSH)", "Biochemistry", "Serum", 550, "TSH: 0.4 - 4.5", "uIU/mL",
         json.dumps([
             {"name": "TSH", "unit": "uIU/mL", "range": "0.4 - 4.5"},
             {"name": "Free T4", "unit": "ng/dL", "range": "0.8 - 1.8"},
         ])),
        ("LAB-ECG", "12-Lead Electrocardiogram (ECG)", "Cardiology", "Diagnostic", 300, "Normal Sinus Rhythm", "bpm",
         json.dumps([{"name": "Heart Rate", "unit": "bpm", "range": "60 - 100"}])),
    ]
    for item in lab_catalog:
        conn.execute(
            """
            INSERT OR IGNORE INTO lab_tests_catalog (test_code, name, category, sample_type, price, reference_range, unit, parameters_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            item,
        )

    for bcode, title, author, cat, lang, desc in CLASSICAL_BOOKS:
        conn.execute(
            """
            INSERT OR IGNORE INTO reference_books (book_code, title, author, category, language, description)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (bcode, title, author, cat, lang, desc),
        )
    book_map = {r["book_code"]: r["id"] for r in conn.execute("SELECT id, book_code FROM reference_books").fetchall()}

    for dcode, name, mname, cat, dosha, symp, chik, pk_adv, pa, bcode, cite in CLASSICAL_DISEASES:
        conn.execute(
            """
            INSERT OR IGNORE INTO disease_catalog (disease_code, name, modern_name, category, dosha, symptoms, chikitsa_line, panchakarma_advice, pathya_apathya, book_id, book_citation)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (dcode, name, mname, cat, dosha, symp, chik, pk_adv, pa, book_map.get(bcode), cite),
        )

    for rcode, mname, mtype, ing, ind, dose, bcode, cite in CLASSICAL_MED_REFS:
        conn.execute(
            """
            INSERT OR IGNORE INTO medicine_references (ref_code, medicine_name, medicine_type, ingredients, indications, dosage_anupana, book_id, book_citation)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (rcode, mname, mtype, ing, ind, dose, book_map.get(bcode), cite),
        )
    conn.commit()


def seed_sample_data(conn: sqlite3.Connection) -> None:
    """Populate authentic Ayurvedic hospital & Panchakarma records relative to today's date."""
    seed_master_catalogs(conn)
    today = date.today()
    d_str = lambda delta: (today + timedelta(days=delta)).strftime("%Y-%m-%d")
    ts_str = lambda delta_days=0, hm="09:30:00": f"{d_str(delta_days)} {hm}"

    # Staff (Vaidyas, Panchakarma Therapists, Nurses, Reception, Ayurvedic Pharmacist, Lab Tech)
    default_admin_pin = hash_pin("9999")
    staff_rows = [
        ("STF-001", "Vaidya Rajesh Sharma", "Admin", "Kayachikitsa", "Chief Ayurvedic Physician & Director", "B.A.M.S., M.D. (Ayurved)", "9876500001", "director@ayurved.local", 500, 0, "Full Day (09:00-19:00)", 1, 1, default_admin_pin),
        ("STF-002", "Vaidya Meera Deshpande", "Doctor", "Panchakarma", "Panchakarma & Rasayana Chikitsa", "B.A.M.S., M.D. (Panchakarma)", "9876500002", "meera@ayurved.local", 400, 85000, "Morning (08:00-16:00)", 1, 1, hash_pin("9999")),
        ("STF-003", "Vaidya Arjun Kulkarni", "Doctor", "Shalya Tantra", "Anorectal (Ksharasutra) & Marma Care", "B.A.M.S., M.S. (Shalya)", "9876500003", "arjun@ayurved.local", 600, 110000, "Morning (09:00-17:00)", 1, 1, hash_pin("9999")),
        ("STF-004", "Vaidya Priya Nair", "Doctor", "Prasuti & Balaroga", "Stri Roga & Kaumarabhritya", "B.A.M.S., M.D. (Prasuti)", "9876500004", "priya@ayurved.local", 450, 80000, "Evening (13:00-21:00)", 1, 1, hash_pin("9999")),
        ("STF-005", "Rameshwar Joshi", "Panchakarma Therapist", "Panchakarma", "Abhyanga, Swedana, Basti & Kati Basti", "Cert. Panchakarma Technician", "9876500005", "", 0, 26000, "Morning (07:30-15:30)", 1, 1, hash_pin("9999")),
        ("STF-006", "Lata Sawant", "Panchakarma Therapist", "Panchakarma", "Female Panchakarma, Shirodhara & Udwartana", "Dip. Panchakarma Therapy", "9876500006", "", 0, 26000, "Morning (08:00-16:00)", 1, 1, hash_pin("9999")),
        ("STF-009", "Rohan Tripathi", "Pharmacist", "Bhaishajya Kalpana", "Ayurvedic Rasashastra Dispensary", "D.Pharm (Ayurved)", "9876500009", "", 0, 24000, "Morning (08:30-17:30)", 1, 1, hash_pin("9999")),
        ("STF-010", "Neha Gupta", "Lab Tech", "Roga Nidana Lab", "Pathology & Prakriti Diagnostics", "DMLT", "9876500010", "", 0, 24000, "Morning (08:00-16:00)", 1, 1, hash_pin("9999")),
    ]
    staff_ids_inserted = []
    for row in staff_rows:
        conn.execute(
            """
            INSERT OR IGNORE INTO staff (staff_code, name, role, department, specialty, qualification, phone, email,
                                         consultation_fee, salary, shift_pattern, on_duty, active, pin_hash, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (*row, ts_str(-30)),
        )
        sid_row = conn.execute("SELECT id FROM staff WHERE staff_code = ?", (row[0],)).fetchone()
        staff_ids_inserted.append(sid_row["id"])

    # Wards & Beds (Authentic Ayurvedic Inpatient Wards & Panchakarma Cottages)
    wards_data = [
        ("Kayachikitsa Ward - Male", "General", "1st Floor", 1000, "General Ayurvedic medical & Rasayana inpatient ward", ["KC-101", "KC-102", "KC-103", "KC-104"]),
        ("Kayachikitsa Ward - Female", "General", "1st Floor", 1000, "Female Ayurvedic medical & Stri Roga ward", ["KC-201", "KC-202", "KC-203", "KC-204"]),
        ("Panchakarma Semi-Private", "Semi-Private", "2nd Floor", 2200, "Twin-sharing peaceful recovery rooms near therapy wing", ["PKR-201", "PKR-202", "PKR-203", "PKR-204"]),
        ("Panchakarma Kutir (Private Suites)", "Private", "3rd Floor", 4200, "Private sattvic suites with attached steam & bath", ["KUT-301", "KUT-302", "KUT-303"]),
        ("Shalya / Post-Ksharasutra Care", "ICU", "Ground Floor", 3000, "Close monitoring for Shalya & acute Vata-vyadhi care", ["SHL-01", "SHL-02", "SHL-03"]),
    ]
    for w_name, w_type, floor, rate, desc, bed_nums in wards_data:
        cur = conn.execute(
            "INSERT INTO wards (name, ward_type, floor, daily_rate, description) VALUES (?, ?, ?, ?, ?)",
            (w_name, w_type, floor, rate, desc),
        )
        ward_id = cur.lastrowid
        for bnum in bed_nums:
            conn.execute(
                "INSERT INTO beds (ward_id, bed_number, status) VALUES (?, ?, 'Available')",
                (ward_id, bnum),
            )

    # Patients with Prakriti, Agni, Koshtha, City & State
    patients_data = [
        ("UHID-0001", "Ramesh Chandra Verma", 58, "1968-04-12", "Male", "B+", "Vata-Pitta", "Vishama", "Krura", "9820112233", "", "45 Shastri Nagar", "Ahmedabad", "Gujarat", "Sunita Verma (9820112234)", "None known", "Sandhivata (Osteoarthritis), Madhumeha", "Star Health", "SH-90812", "Responds well to Matra Basti"),
        ("UHID-0002", "Lakshmi Devi Iyer", 64, "1962-09-21", "Female", "O+", "Vata-Kapha", "Manda", "Krura", "9820223344", "", "12 Gandhi Colony", "Botad", "Gujarat", "Karthik Iyer (9820223345)", "Sulfa drugs", "Amavata (Rheumatoid Arthritis), Gridhrasi", "", "", "Scheduled for 14-day Panchakarma"),
        ("UHID-0003", "Aarav Singhania", 7, "2019-06-15", "Male", "A+", "Kapha-Pitta", "Manda", "Madhyama", "9820334455", "", "88 Park Avenue", "Botad", "Gujarat", "Vikram Singhania (9820334456)", "None known", "Tamaka Shwasa (Childhood Asthma)", "", "", "Swarnaprashana enrolled"),
        ("UHID-0004", "Fatima Begum Khan", 42, "1984-01-08", "Female", "AB+", "Kapha-Vata", "Manda", "Madhyama", "9820445566", "", "19 Station Road", "Bhavnagar", "Gujarat", "Imran Khan (9820445567)", "None known", "Sthaulya & Hypothyroidism", "", "", "Udwartana therapy advised"),
        ("UHID-0005", "Suresh Babu Reddy", 51, "1975-11-30", "Male", "O-", "Pitta-Vata", "Tikshna", "Mridu", "9820556677", "", "7 Lake View", "Rajkot", "Gujarat", "Padma Reddy (9820556678)", "None known", "Amlapitta, Anidra (Insomnia) & Stress", "", "", "Shirodhara course ongoing"),
        ("UHID-0006", "Pooja Kumari Tiwari", 29, "1997-03-18", "Female", "B-", "Pitta-Kapha", "Sama", "Madhyama", "9820667788", "", "104 Civil Lines", "Botad", "Gujarat", "Manoj Tiwari (9820667789)", "None known", "Migraine (Ardhavabhedaka)", "", "", ""),
        ("UHID-0007", "Harpreet Singh Gill", 36, "1990-08-05", "Male", "A-", "Vata", "Vishama", "Krura", "9820778899", "", "23 Model Town", "Surat", "Gujarat", "Gurpreet Gill (9820778800)", "None known", "Katishoola (Lumbar Spondylosis)", "", "", "Kati Basti + Patra Pinda Sweda"),
    ]
    pat_ids = []
    for p in patients_data:
        cur = conn.execute(
            """
            INSERT INTO patients (uhid, full_name, age, dob, gender, blood_group, prakriti, agni, koshtha,
                                  phone, email, address, city, state, emergency_contact, allergies, chronic_conditions,
                                  insurance_provider, insurance_id, notes, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (*p, ts_str(-20), ts_str(-1)),
        )
        pat_ids.append(cur.lastrowid)

    # Suppliers Directory
    supplier_rows = [
        ("Kottakkal Arya Vaidya", "9847011223", "orders@kottakkal.local", "Kottakkal, Kerala", "32AAACK1234A1Z5", "Classical Kashayam, Tailam & Arishta distributor"),
        ("Dabur Ayurved Supply", "9811022334", "supply@daburayur.local", "Ahmedabad Depot, Gujarat", "24AAACD4567B1Z2", "Churna & classical Bhaishajya stockist"),
        ("Baidyanath Chikitsa", "9825033445", "sales@baidyanath.local", "Nagpur / Gujarat Agency", "24AAACB7890C1Z8", "Asava-Arishta & Guggulu formulations"),
        ("Vaidyaratnam Oushadhasala", "9846044556", "care@vaidyaratnam.local", "Thrissur, Kerala", "32AAACV2233D1Z1", "Panchakarma Tailam & Ghritam"),
        ("Dhootapapeshwar", "9820055667", "pharma@dhootapapeshwar.local", "Panvel / Surat Distributor", "27AAACD9988E1Z3", "Vati, Guggulu & Rasayana tablets"),
        ("AVN Formulations", "9842066778", "dist@avnformulations.local", "Madurai", "33AAACA1122F1Z9", "Specialized Ghritam & tablets"),
        ("Zandu Ayurved", "9824077889", "botad@zandu.local", "Rajkot / Botad Agency", "24AAACZ5544G1Z4", "Digestive Churnas & Balms"),
    ]
    supplier_map = {}
    for srow in supplier_rows:
        sid = conn.execute(
            """
            INSERT INTO suppliers (name, phone, email, address, gst_no, notes, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (*srow, ts_str(-25)),
        ).lastrowid
        supplier_map[srow[0]] = sid

    # Ayurvedic Pharmacy Medicines & Multi-Batch FIFO Stock
    medicines_data = [
        ("TRP-01", "Triphala Churna (500g Jar)", "Haritaki, Bibhitaki, Amalaki", "Churna", "TRP-2510", d_str(180), 85, "Jars", 20, 85.0, 180.0, "Kottakkal Arya Vaidya", "Rack A-1"),
        ("ASH-01", "Ashwagandha Churna (250g)", "Withania somnifera", "Churna", "ASH-410", d_str(280), 60, "Jars", 20, 120.0, 220.0, "Dabur Ayurved Supply", "Rack A-2"),
        ("DMR-01", "Dashamoolarishta (450ml)", "Dashamoola Fermented Decoction", "Asava / Arishta", "DMR-884", d_str(420), 48, "Bottles", 15, 110.0, 195.0, "Baidyanath Chikitsa", "Rack B-1"),
        ("MRK-01", "Maharasnadi Kwath (450ml)", "Rasna, Eranda, Devdaru", "Kwath / Kashayam", "MRK-119", d_str(190), 12, "Bottles", 20, 105.0, 185.0, "Kottakkal Arya Vaidya", "Rack B-3"),
        ("KBT-01", "Ksheerabala Tailam (200ml)", "Bala, Ksheera, Tila Taila", "Tailam", "KBT-903", d_str(310), 42, "Bottles", 15, 160.0, 290.0, "Vaidyaratnam Oushadhasala", "Panchakarma Store 1"),
        ("DHT-01", "Dhanwantharam Tailam (200ml)", "Bala, Dashamoola, Tila Taila", "Tailam", "DHT-712", d_str(365), 36, "Bottles", 15, 155.0, 280.0, "Kottakkal Arya Vaidya", "Panchakarma Store 1"),
        ("BRG-01", "Brahmi Ghritam (150g)", "Brahmi, Vacha, Go-Ghrita", "Ghritam", "BRG-305", d_str(35), 9, "Jars", 12, 220.0, 390.0, "AVN Formulations", "Cold Shelf 1"),
        ("YGG-01", "Yogaraja Guggulu (60 Tabs)", "Guggulu, Chitraka, Triphala", "Guggulu", "YGG-210", d_str(300), 55, "Packs", 20, 75.0, 140.0, "Dhootapapeshwar", "Rack C-1"),
        ("CPV-01", "Chandraprabha Vati (60 Tabs)", "Shilajatu, Guggulu, Musta", "Vati / Gutika", "CPV-518", d_str(290), 70, "Packs", 20, 80.0, 150.0, "Dhootapapeshwar", "Rack C-2"),
        ("GGV-01", "Guduchi (Giloy) Ghanavati (60 Tabs)", "Tinospora cordifolia", "Vati / Gutika", "GGV-991", d_str(450), 90, "Packs", 25, 65.0, 125.0, "Baidyanath Chikitsa", "Rack C-4"),
        ("AVP-01", "Avipattikar Churna (100g)", "Trivrit, Lavanga, Sharkara", "Churna", "AVP-104", d_str(45), 18, "Packs", 20, 60.0, 115.0, "Zandu Ayurved", "Rack A-4"),
        ("CHY-01", "Chyawanprash Avaleha (500g)", "Amalaki & Ashtavarga", "Avaleha / Rasayana", "CHY-602", d_str(360), 34, "Jars", 10, 175.0, 320.0, "Kottakkal Arya Vaidya", "Rack D-1"),
    ]
    med_ids = []
    for idx, m in enumerate(medicines_data):
        code, name, generic, cat, bno, exp, qty, unit, reorder, pcost, sprice, sup_name, rack = m
        cur = conn.execute(
            """
            INSERT INTO medicines (medicine_code, name, generic_name, category, batch_no, expiry_date, quantity, unit,
                                   reorder_level, purchase_price, selling_price, supplier, rack_location, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (*m, ts_str(-2)),
        )
        med_id = cur.lastrowid
        med_ids.append(med_id)
        sup_id = supplier_map.get(sup_name)

        if idx == 0:
            # Split Triphala Churna across 2 FIFO batches to demonstrate FIFO valuation & dispensing
            b1_id = conn.execute(
                """
                INSERT INTO medicine_batches (medicine_id, supplier_id, supplier_name, batch_no, expiry_date,
                                              qty_received, remaining_qty, purchase_cost, selling_price,
                                              invoice_ref, total_cost, paid_amount, balance_due, received_date, created_at)
                VALUES (?, ?, ?, 'TRP-2510', ?, 25, 25, 85.0, 180.0, 'KOT-8801', 2125.0, 2125.0, 0.0, ?, ?)
                """,
                (med_id, sup_id, sup_name, d_str(180), d_str(-20), ts_str(-20)),
            ).lastrowid
            b2_id = conn.execute(
                """
                INSERT INTO medicine_batches (medicine_id, supplier_id, supplier_name, batch_no, expiry_date,
                                              qty_received, remaining_qty, purchase_cost, selling_price,
                                              invoice_ref, total_cost, paid_amount, balance_due, received_date, created_at)
                VALUES (?, ?, ?, 'TRP-2601', ?, 60, 60, 95.0, 180.0, 'KOT-9104', 5700.0, 3000.0, 2700.0, ?, ?)
                """,
                (med_id, sup_id, sup_name, d_str(320), d_str(-4), ts_str(-4)),
            ).lastrowid
            conn.execute(
                """
                INSERT INTO stock_movements (medicine_id, batch_id, batch_no, movement_type, direction, quantity_delta,
                                             unit_cost, balance_after, reference, actor, notes, created_at)
                VALUES (?, ?, 'TRP-2510', 'Purchase', 'IN', 25, 85.0, 25, 'KOT-8801', 'Vaidya Admin', 'Batch 1 purchase received', ?),
                       (?, ?, 'TRP-2601', 'Purchase', 'IN', 60, 95.0, 85, 'KOT-9104', 'Vaidya Admin', 'Batch 2 purchase received (₹2,700 due)', ?)
                """,
                (med_id, b1_id, ts_str(-20), med_id, b2_id, ts_str(-4)),
            )
            conn.execute(
                """
                INSERT INTO supplier_payments (supplier_id, batch_id, payment_date, amount, method, reference_no, notes, created_at)
                VALUES (?, ?, ?, 3000.0, 'Bank Transfer', 'NEFT-9104', 'Advance payment on KOT-9104', ?)
                """,
                (sup_id, b2_id, d_str(-4), ts_str(-4)),
            )
        else:
            tcost = round(qty * pcost, 2)
            # Leave 40% due on Dashamoolarishta so Supplier Dues is visible immediately
            paid = round(tcost * 0.6, 2) if idx == 2 else tcost
            due = round(tcost - paid, 2)
            b_id = conn.execute(
                """
                INSERT INTO medicine_batches (medicine_id, supplier_id, supplier_name, batch_no, expiry_date,
                                              qty_received, remaining_qty, purchase_cost, selling_price,
                                              invoice_ref, total_cost, paid_amount, balance_due, received_date, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (med_id, sup_id, sup_name, bno, exp, qty, qty, pcost, sprice, f"PO-{1000 + idx}", tcost, paid, due, d_str(-5), ts_str(-5)),
            ).lastrowid
            conn.execute(
                """
                INSERT INTO stock_movements (medicine_id, batch_id, batch_no, movement_type, direction, quantity_delta,
                                             unit_cost, balance_after, reference, actor, notes, created_at)
                VALUES (?, ?, ?, 'Purchase', 'IN', ?, ?, ?, ?, 'Vaidya Admin', 'Initial Ayurvedic pharmacy batch stock', ?)
                """,
                (med_id, b_id, bno, qty, pcost, qty, f"PO-{1000 + idx}", ts_str(-5)),
            )
            if paid > 0 and idx == 2:
                conn.execute(
                    """
                    INSERT INTO supplier_payments (supplier_id, batch_id, payment_date, amount, method, reference_no, notes, created_at)
                    VALUES (?, ?, ?, ?, 'Bank Transfer', 'NEFT-1002', 'Partial batch settlement', ?)
                    """,
                    (sup_id, b_id, d_str(-5), paid, ts_str(-5)),
                )

    pk_rows = conn.execute("SELECT id, therapy_code FROM panchakarma_catalog ORDER BY id").fetchall()
    pk_map = {r["therapy_code"]: r["id"] for r in pk_rows}
    pk_ids = [
        pk_map.get("PK-ABH"), pk_map.get("PK-SHR"), pk_map.get("PK-SWD"), pk_map.get("PK-KAT"),
        pk_map.get("PK-JAN"), pk_map.get("PK-PPS"), pk_map.get("PK-BST"), pk_map.get("PK-VRC"),
        pk_map.get("PK-NSY"), pk_map.get("PK-UDW"), pk_map.get("PK-NTR"),
    ]

    test_rows = conn.execute("SELECT id, test_code FROM lab_tests_catalog ORDER BY id").fetchall()
    t_map = {r["test_code"]: r["id"] for r in test_rows}
    test_ids = [
        t_map.get("LAB-CBC"), t_map.get("LAB-FBS"), t_map.get("LAB-ESR"), t_map.get("LAB-LIPID"),
        t_map.get("LAB-LFT"), t_map.get("LAB-KFT"), t_map.get("LAB-TSH"), t_map.get("LAB-ECG"),
    ]

    vaidya_rajesh, vaidya_meera, vaidya_arjun, vaidya_priya = (
        staff_ids_inserted[0], staff_ids_inserted[1], staff_ids_inserted[2], staff_ids_inserted[3]
    )
    therapist_ram, therapist_lata = staff_ids_inserted[4], staff_ids_inserted[5]

    # Panchakarma Sessions (Today's Therapy Schedule - OPD & Daycare)
    pk_sessions = [
        ("PK-0001", pat_ids[4], vaidya_meera, therapist_ram, None, None, pk_ids[1], "Taila Shirodhara", d_str(0), 3, 7, "Shirodhara Suite", "Brahmi Ghrita + Ksheerabala Tailam", 1400, "Completed", "45 min uninterrupted dhara. Patient felt deep relaxation."),
        ("PK-0002", pat_ids[1], vaidya_meera, therapist_lata, None, None, pk_ids[4], "Janu Basti (Knee Oil Pool)", d_str(0), 2, 7, "Panchakarma Room 2", "Ksheerabala Tailam", 850, "In Progress", "Warm oil retention over bilateral knees."),
        ("PK-0003", pat_ids[6], vaidya_arjun, therapist_ram, None, None, pk_ids[3], "Kati Basti (Lumbar Oil Pool)", d_str(0), 4, 7, "Panchakarma Room 1", "Dhanwantharam Tailam", 850, "Scheduled", "Followed by Patra Pinda Sweda."),
        ("PK-0004", pat_ids[3], vaidya_meera, therapist_lata, None, None, pk_ids[9], "Udwartana (Dry Herbal Massage)", d_str(0), 1, 7, "Panchakarma Room 2", "Triphala & Kolakulathadi Churna", 950, "Scheduled", "Morning Kapha-hara dry massage."),
    ]
    for s in pk_sessions:
        conn.execute(
            """
            INSERT INTO panchakarma_sessions (session_no, patient_id, doctor_id, therapist_id, opd_visit_id, admission_id,
                                              therapy_id, therapy_name, session_date, day_number, total_days, room_name,
                                              oil_or_medicine, price, status, notes, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (*s, ts_str(0, "08:30:00")),
        )

    # OPD Visits (Today) with Nadi/Ashtavidha Pariksha
    opd_today = [
        (1, d_str(0), pat_ids[0], vaidya_rajesh, "Kayachikitsa", "Follow-up", "Completed", "Knee pain & morning stiffness, blood sugar review",
         json.dumps({"bp": "130/82", "pulse": "76", "temp": "98.4", "spo2": "98", "weight": "74"}),
         json.dumps({"nadi": "Vata-Pitta", "jihva": "Nirama (Clean)", "mala": "Baddha (Constipated)", "mutra": "Normal", "nidra": "Sound", "vikriti_dosha": "Vata Vriddhi in Sandhi", "pathya": "Warm water, Moong dal khichdi, Cow ghee", "apathya": "Curd at night, cold drinks, dry fried foods"}),
         "Sandhivata + Prameha", "Continue Maharasnadi Kwath and Triphala at bedtime; advised Janu Basti.", d_str(15), 500),
        (2, d_str(0), pat_ids[2], vaidya_priya, "Prasuti & Balaroga", "Consultation", "In Consultation", "Recurrent morning cough & nasal congestion",
         json.dumps({"bp": "100/66", "pulse": "94", "temp": "99.4", "spo2": "98", "weight": "24"}),
         json.dumps({"nadi": "Kapha-Pitta", "jihva": "Sama (Coated)", "vikriti_dosha": "Kapha Sanchaya in Pranavaha Srotas", "pathya": "Tulsi ginger warm water, light warm meals", "apathya": "Ice cream, chilled milk, banana at night"}),
         "Tamaka Shwasa (Mild Kaphaja Kasa)", "Advised Guduchi Ghanavati & warm water.", d_str(7), 450),
        (3, d_str(0), pat_ids[3], vaidya_meera, "Panchakarma", "Consultation", "Waiting", "Weight gain, sluggish digestion & fatigue",
         json.dumps({"bp": "118/76", "pulse": "80", "temp": "98.6", "spo2": "99", "weight": "72"}),
         json.dumps({}), "", "", "", 400),
        (4, d_str(0), pat_ids[5], vaidya_rajesh, "Kayachikitsa", "Walk-in", "Waiting", "One-sided headache & acidity since 3 days",
         json.dumps({"bp": "114/74", "pulse": "84", "temp": "98.6", "spo2": "99", "weight": "56"}),
         json.dumps({}), "", "", "", 500),
    ]
    # Add one prior visit with follow-up due today so Dashboard Clinical Follow-ups populates
    conn.execute(
        """
        INSERT INTO opd_visits (token_no, visit_date, patient_id, doctor_id, department, visit_type, status,
                                chief_complaint, vitals_json, ayurved_exam_json, diagnosis, clinical_notes, follow_up_date, consultation_fee, created_at)
        VALUES (1, ?, ?, ?, 'Panchakarma', 'Follow-up', 'Completed', 'Post-Basti recovery review',
                '{}', '{}', 'Amavata (Stable)', 'Review ESR & joint stiffness after 7 days', ?, 400, ?)
        """,
        (d_str(-7), pat_ids[1], vaidya_meera, d_str(0), ts_str(-7, "10:15:00")),
    )
    for v in opd_today:
        cur = conn.execute(
            """
            INSERT INTO opd_visits (token_no, visit_date, patient_id, doctor_id, department, visit_type, status,
                                    chief_complaint, vitals_json, ayurved_exam_json, diagnosis, clinical_notes, follow_up_date, consultation_fee, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (*v, ts_str(0, "09:10:00")),
        )
        visit_id = cur.lastrowid
        if v[0] == 1:
            rx_id = conn.execute(
                """
                INSERT INTO prescriptions (opd_visit_id, patient_id, doctor_id, prescribed_at, notes, pathya, apathya, dispensed)
                VALUES (?, ?, ?, ?, 'Follow Pathya strictly for 15 days.',
                        'Warm water (Ushnajala), Moong dal khichdi, 1 tsp Cow ghee',
                        'Curd at night, cold drinks, fermented & fried foods', 0)
                """,
                (visit_id, pat_ids[0], vaidya_rajesh, ts_str(0, "09:25:00")),
            ).lastrowid
            conn.execute(
                """
                INSERT INTO prescription_items (prescription_id, medicine_id, medicine_name, dosage, frequency, anupana, duration, quantity, instructions)
                VALUES (?, ?, 'Yogaraja Guggulu (60 Tabs)', '2 Tabs', '1-0-1 (After Meals)', 'Warm Water (Ushnajala)', '15 Days', 1, 'After lunch & dinner'),
                       (?, ?, 'Triphala Churna (500g Jar)', '1 Tsp', '0-0-1 (Bedtime)', 'Lukewarm Water', '30 Days', 1, 'At bedtime for Koshtha shuddhi')
                """,
                (rx_id, med_ids[7], rx_id, med_ids[0]),
            )

    # Past 6 days Invoices & Collections (OPD, Panchakarma, Pharmacy, Lab)
    past_invoices = [
        ("INV-2026-001", pat_ids[0], "OPD", d_str(-6), 500, 0, 500, 500, "Paid", "Cash"),
        ("INV-2026-002", pat_ids[3], "Panchakarma", d_str(-5), 1850, 0, 1850, 1850, "Paid", "UPI"),
        ("INV-2026-003", pat_ids[2], "Pharmacy", d_str(-4), 635, 0, 635, 635, "Paid", "Cash"),
        ("INV-2026-004", pat_ids[6], "Panchakarma", d_str(-3), 5950, 0, 5950, 5950, "Paid", "Card"),
        ("INV-2026-005", pat_ids[4], "Panchakarma", d_str(-2), 9800, 0, 9800, 9800, "Paid", "UPI"),
        ("INV-2026-006", pat_ids[1], "Pharmacy", d_str(-1), 2450, 0, 2450, 2450, "Paid", "Bank Transfer"),
        ("INV-2026-007", pat_ids[0], "OPD", d_str(0), 500, 0, 500, 500, "Paid", "UPI"),
        ("INV-2026-008", pat_ids[4], "Panchakarma", d_str(0), 1400, 0, 1400, 800, "Partial", "Cash"),
    ]
    for inv_no, pat_id, src, idate, sub, disc, tot, paid, st, method in past_invoices:
        bal = round(tot - paid, 2)
        inv_id = conn.execute(
            """
            INSERT INTO invoices (invoice_no, patient_id, source_type, invoice_date, subtotal, discount_amount,
                                  tax_rate, tax_amount, total_amount, paid_amount, balance_due, status, notes, created_at)
            VALUES (?, ?, ?, ?, ?, ?, 0, 0, ?, ?, ?, ?, ?, ?)
            """,
            (inv_no, pat_id, src, idate, sub, disc, tot, paid, bal, st, f"{src} billing", f"{idate} 11:00:00"),
        ).lastrowid
        cogs = round(sub * 0.54, 2) if src == "Pharmacy" else 0.0
        conn.execute(
            """
            INSERT INTO invoice_items (invoice_id, category, description, quantity, unit_price, total_price, cogs_amount)
            VALUES (?, ?, ?, 1, ?, ?, ?)
            """,
            (inv_id, src, f"{src} Chikitsa / Hospital Charges", sub, sub, cogs),
        )
        if paid > 0:
            conn.execute(
                """
                INSERT INTO payments (invoice_id, payment_date, amount, method, reference_no, notes, created_at)
                VALUES (?, ?, ?, ?, ?, 'Counter receipt', ?)
                """,
                (inv_id, idate, paid, method, f"TXN-{inv_id:04d}", f"{idate} 11:05:00"),
            )

    # Lab Orders
    conn.execute(
        """
        INSERT INTO lab_orders (order_no, patient_id, doctor_id, admission_id, test_id, test_name, price, priority,
                                status, ordered_at, completed_at, results_json, overall_flag, technician_notes, verified_by)
        VALUES ('LAB-0001', ?, ?, NULL, ?, 'ESR & RA Factor (Amavata Panel)', 450, 'Urgent', 'Completed', ?, ?, ?, 'Abnormal',
                'Mildly elevated ESR consistent with Amavata.', 'Neha Gupta'),
               ('LAB-0002', ?, ?, NULL, ?, 'Complete Blood Count (CBC)', 350, 'Routine', 'Sample Collected', ?, '', ?, 'Pending',
                'Sample received in Roga Nidana Lab.', ''),
               ('LAB-0003', ?, ?, NULL, ?, 'Thyroid Profile (T3, T4, TSH)', 550, 'Routine', 'Ordered', ?, '', ?, 'Pending',
                '', '')
        """,
        (
            pat_ids[1], vaidya_meera, test_ids[2], ts_str(-1, "16:00:00"), ts_str(-1, "17:30:00"),
            json.dumps([{"name": "ESR (Westergren)", "value": "34", "unit": "mm/hr", "range": "0 - 20", "flag": "High"},
                        {"name": "RA Factor", "value": "11", "unit": "IU/mL", "range": "< 14 (Negative)", "flag": "Normal"}]),
            pat_ids[5], vaidya_rajesh, test_ids[0], ts_str(0, "09:15:00"),
            json.dumps([{"name": "Hemoglobin (Hb)", "value": "", "unit": "g/dL", "range": "12.0 - 16.0", "flag": "Pending"},
                        {"name": "Total WBC Count", "unit": "cells/uL", "value": "", "range": "4000 - 11000", "flag": "Pending"},
                        {"name": "Platelet Count", "unit": "lakh/uL", "value": "", "range": "1.5 - 4.5", "flag": "Pending"}]),
            pat_ids[3], vaidya_meera, test_ids[6], ts_str(0, "09:20:00"),
            json.dumps([{"name": "TSH", "value": "", "unit": "uIU/mL", "range": "0.4 - 4.5", "flag": "Pending"},
                        {"name": "Free T4", "value": "", "unit": "ng/dL", "range": "0.8 - 1.8", "flag": "Pending"}]),
        ),
    )

    # Expenses
    expenses_data = [
        (d_str(-5), "Medicines & Supplies", "Kottakkal Tailam & Kashayam Bulk Procurement", "Kottakkal Arya Vaidya", 14200, "Bank Transfer", "NEFT-8821"),
        (d_str(-3), "Utilities", "Panchakarma Steam Boilers & Electricity Bill", "State Power Grid", 5400, "UPI", "UPI-5520"),
        (d_str(-1), "Housekeeping", "Sattvic Kitchen Groceries & Herbs Supply", "AyurAgro Traders", 3100, "Cash", "BILL-441"),
        (d_str(0), "Equipment", "Brass Shirodhara Vessel & Droni Maintenance", "Vaidya Craft Works", 1600, "Cash", "SRV-109"),
    ]
    for exp in expenses_data:
        conn.execute(
            """
            INSERT INTO expenses (expense_date, category, description, vendor, amount, payment_method, reference_no, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (*exp, ts_str(0, "09:00:00")),
        )

    for sid in staff_ids_inserted:
        conn.execute(
            """
            INSERT OR IGNORE INTO staff_attendance (staff_id, att_date, shift, status, notes)
            VALUES (?, ?, 'Morning', 'Present', 'Checked in')
            """,
            (sid, d_str(0)),
        )

    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('sample_data_loaded', '1')")
    log_audit(conn, "System", "SEED", "Database", "", "Loaded Ayurvedic Hospital & Panchakarma dataset")
    conn.commit()


def clear_clinical_data(conn: sqlite3.Connection) -> None:
    """Remove all patient, visit, IPD, Panchakarma sessions, pharmacy stock, lab, billing, and expense records."""
    tables = [
        "payments",
        "invoice_items",
        "invoices",
        "ipd_notes",
        "prescription_items",
        "prescriptions",
        "panchakarma_sessions",
        "lab_orders",
        "admissions",
        "opd_visits",
        "stock_movements",
        "medicine_returns",
        "supplier_payments",
        "medicine_batches",
        "medicines",
        "suppliers",
        "expenses",
        "staff_attendance",
        "patients",
        "audit_logs",
    ]
    for tbl in tables:
        conn.execute(f"DELETE FROM {tbl}")
    conn.execute("UPDATE beds SET status = 'Available', current_admission_id = NULL")
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('sample_data_loaded', '0')")
    log_audit(conn, "Vaidya Admin", "CLEAR_DATA", "Database", "", "Cleared sample/clinical records for fresh hospital start")
    conn.commit()


def restore_sample_data(conn: sqlite3.Connection) -> None:
    """Reset all data tables and load a fresh Ayurvedic Hospital demonstration dataset."""
    tables = [
        "payments",
        "invoice_items",
        "invoices",
        "ipd_notes",
        "prescription_items",
        "prescriptions",
        "panchakarma_sessions",
        "panchakarma_catalog",
        "lab_orders",
        "admissions",
        "opd_visits",
        "stock_movements",
        "medicine_returns",
        "supplier_payments",
        "medicine_batches",
        "medicines",
        "suppliers",
        "expenses",
        "staff_attendance",
        "patients",
        "beds",
        "wards",
        "lab_tests_catalog",
        "disease_catalog",
        "medicine_references",
        "reference_books",
        "staff",
        "audit_logs",
    ]
    for tbl in tables:
        conn.execute(f"DELETE FROM {tbl}")
    conn.execute("DELETE FROM sqlite_sequence")
    for key, val in DEFAULT_SETTINGS.items():
        conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, val))
    seed_sample_data(conn)

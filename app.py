"""Main HTTP server and API router for the private Hospital Management System."""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import mimetypes
import os
import secrets
import sys
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from api_handlers import (
    APIError,
    get_settings_dict,
    handle_add_ipd_note,
    handle_admit_patient,
    handle_backup_db_bytes,
    handle_bootstrap,
    handle_cancel_invoice,
    handle_create_bed,
    handle_create_disease,
    handle_create_expense,
    handle_create_invoice,
    handle_create_lab_order,
    handle_create_lab_test_catalog,
    handle_create_medicine,
    handle_create_medicine_ref,
    handle_create_opd,
    handle_create_panchakarma_catalog,
    handle_create_panchakarma_session,
    handle_create_patient,
    handle_create_reference_book,
    handle_create_staff,
    handle_create_supplier,
    handle_create_ward,
    handle_dashboard,
    handle_delete_disease,
    handle_delete_expense,
    handle_delete_invoice,
    handle_delete_lab_order,
    handle_delete_lab_test_catalog,
    handle_delete_medicine,
    handle_delete_medicine_ref,
    handle_delete_opd,
    handle_delete_panchakarma_catalog,
    handle_delete_panchakarma_session,
    handle_delete_patient,
    handle_delete_reference_book,
    handle_delete_staff,
    handle_delete_supplier,
    handle_discharge_patient,
    handle_dispense_pharmacy,
    handle_export_json,
    handle_get_admission,
    handle_get_invoice,
    handle_get_patient,
    handle_get_prescription,
    handle_global_search,
    handle_ipd_overview,
    handle_list_diseases,
    handle_list_expenses,
    handle_list_invoices,
    handle_list_lab_orders,
    handle_list_medicine_batches,
    handle_list_medicine_refs,
    handle_list_medicine_returns,
    handle_list_medicines,
    handle_list_opd,
    handle_list_panchakarma_catalog,
    handle_list_panchakarma_sessions,
    handle_list_patients,
    handle_list_prescriptions,
    handle_list_reference_books,
    handle_list_staff,
    handle_list_supplier_payments,
    handle_list_suppliers,
    handle_mark_attendance,
    handle_opd_consult,
    handle_pay_supplier,
    handle_receive_purchase_batch,
    handle_record_payment,
    handle_reports,
    handle_reset_customizer,
    handle_restock_medicine,
    handle_return_medicine,
    handle_transfer_bed,
    handle_update_bed_status,
    handle_update_disease,
    handle_update_lab_order,
    handle_update_lab_test_catalog,
    handle_update_medicine,
    handle_update_medicine_ref,
    handle_update_opd,
    handle_update_panchakarma_catalog,
    handle_update_panchakarma_session,
    handle_update_patient,
    handle_update_settings,
    handle_update_staff,
    handle_update_supplier,
    handle_verify_pin,
    rows_to_dicts,
)
from db import DATA_DIR, clear_clinical_data, get_connection, init_db, restore_sample_data
from backup_manager import (
    build_gdrive_auth_url,
    complete_gdrive_oauth,
    configure_gdrive_credentials,
    get_backup_dir,
    get_backup_status,
    run_backup_now,
    start_backup_scheduler,
    unlink_gdrive,
)

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("image/svg+xml", ".svg")
mimetypes.add_type("image/x-icon", ".ico")


def _load_session_secret() -> bytes:
    env_secret = os.environ.get("HOSPITAL_SESSION_SECRET")
    if env_secret:
        return env_secret.encode("utf-8")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    secret_file = DATA_DIR / ".session_secret"
    if secret_file.exists():
        return secret_file.read_text(encoding="utf-8").strip().encode("utf-8")
    secret = secrets.token_hex(32)
    secret_file.write_text(secret, encoding="utf-8")
    return secret.encode("utf-8")


SESSION_SECRET = _load_session_secret()


def sign_session_token(user: dict[str, Any]) -> str:
    payload = base64.urlsafe_b64encode(json.dumps(user, separators=(",", ":")).encode("utf-8")).decode("ascii")
    sig = hmac.new(SESSION_SECRET, payload.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def verify_session_token(token: str) -> dict[str, Any] | None:
    if not token or "." not in token:
        return None
    payload, sig = token.rsplit(".", 1)
    expected = hmac.new(SESSION_SECRET, payload.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        raw = base64.urlsafe_b64decode(payload.encode("ascii")).decode("utf-8")
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


class HospitalRequestHandler(BaseHTTPRequestHandler):
    """HTTP handler serving SPA static files and REST JSON API endpoints."""

    server_version = "HospitalHMS/1.0"

    def log_message(self, format: str, *args: Any) -> None:
        # Keep console concise; silence noisy 200 static logs if desired or print clean timestamp
        if os.environ.get("HOSPITAL_QUIET_LOGS") == "1":
            return
        sys.stdout.write(f"[{self.log_date_time_string()}] {format % args}\n")

    def _send_json(self, data: Any, status: int = 200, extra_headers: list[tuple[str, str]] | None = None) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers:
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(self, content: bytes, content_type: str, status: int = 200, filename: str | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        else:
            self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(content)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        if length > 5 * 1024 * 1024:
            raise APIError("Request body too large.", status=413)
        raw = self.rfile.read(length).decode("utf-8")
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise APIError("Invalid JSON request body.") from exc
        if not isinstance(parsed, dict):
            raise APIError("JSON body must be an object.")
        return parsed

    def _current_user(self) -> dict[str, Any] | None:
        cookie_header = self.headers.get("Cookie", "")
        if not cookie_header:
            return None
        jar = cookies.SimpleCookie()
        try:
            jar.load(cookie_header)
        except Exception:
            return None
        morsel = jar.get("hms_session")
        if not morsel:
            return None
        return verify_session_token(morsel.value)

    def _serve_static(self, rel_path: str) -> None:
        cleaned = rel_path.lstrip("/") or "index.html"
        target = (STATIC_DIR / cleaned).resolve()
        if not str(target).startswith(str(STATIC_DIR.resolve())) or not target.is_file():
            target = STATIC_DIR / "index.html"
        ctype, _ = mimetypes.guess_type(str(target))
        content = target.read_bytes()
        self._send_bytes(content, ctype or "application/octet-stream")

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if not parsed.path.startswith("/api/"):
            self._serve_static(parsed.path)
            return
        self._dispatch_api("GET", parsed)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if not parsed.path.startswith("/api/"):
            self._send_json({"error": "Not found"}, status=404)
            return
        self._dispatch_api("POST", parsed)

    def do_PUT(self) -> None:
        parsed = urlparse(self.path)
        if not parsed.path.startswith("/api/"):
            self._send_json({"error": "Not found"}, status=404)
            return
        self._dispatch_api("PUT", parsed)

    def do_DELETE(self) -> None:
        parsed = urlparse(self.path)
        if not parsed.path.startswith("/api/"):
            self._send_json({"error": "Not found"}, status=404)
            return
        self._dispatch_api("DELETE", parsed)

    def _dispatch_api(self, method: str, parsed: Any) -> None:
        path = parsed.path.rstrip("/")
        qs = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        parts = [p for p in path.split("/") if p]  # ['api', ...]
        user = self._current_user()

        conn = get_connection()
        try:
            # Public/auth routes
            if method == "GET" and path == "/api/bootstrap":
                self._send_json(handle_bootstrap(conn, user))
                return

            if method == "POST" and path == "/api/auth/verify-pin":
                body = self._read_json_body()
                res = handle_verify_pin(conn, body)
                token = sign_session_token(res["user"])
                cookie_val = f"hms_session={token}; Path=/; HttpOnly; SameSite=Lax"
                self._send_json(res, extra_headers=[("Set-Cookie", cookie_val)])
                return

            if method == "POST" and path == "/api/auth/logout":
                self._send_json({"ok": True}, extra_headers=[("Set-Cookie", "hms_session=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax")])
                return

            if method == "GET" and path == "/api/backup/gdrive/callback":
                from html import escape as html_escape
                err_param = qs.get("error")
                if err_param:
                    html = f"<html><body style='font-family:sans-serif;padding:30px;'><h2>Google Drive Link Cancelled</h2><p>{html_escape(err_param)}</p><script>window.close();</script></body></html>"
                    self._send_bytes(html.encode("utf-8"), "text/html; charset=utf-8", status=400)
                    return
                code = qs.get("code", "")
                state = qs.get("state", "")
                res = complete_gdrive_oauth(code, state)
                email = res.get("email", "")
                html = f"""<!DOCTYPE html><html><body style="font-family:sans-serif;padding:32px;text-align:center;">
                  <h2 style="color:#0f766e;">Google Drive Linked Successfully!</h2>
                  <p>Connected Gmail account: <strong>{html_escape(email)}</strong></p>
                  <p>You can close this window and return to the Hospital App.</p>
                  <script>
                    if (window.opener) {{
                      window.opener.postMessage({{ type: "gdrive-linked", email: {json.dumps(email)} }}, "*");
                    }}
                    setTimeout(() => window.close(), 1500);
                  </script>
                </body></html>"""
                self._send_bytes(html.encode("utf-8"), "text/html; charset=utf-8")
                return
            
            # PIN lock disabled: always allow authenticated workspace access
            settings = get_settings_dict(conn)

            actor = (user or {}).get("name") or settings.get("director_name") or "Hospital Admin"
            
            # Dashboard & Search & Reports
            if method == "GET" and path == "/api/dashboard":
                self._send_json(handle_dashboard(conn))
                return
            if method == "GET" and path == "/api/search":
                self._send_json(handle_global_search(conn, qs.get("q", "")))
                return
            if method == "GET" and path == "/api/reports/summary":
                self._send_json(handle_reports(conn, qs.get("from", ""), qs.get("to", "")))
                return

            # Settings & Backup
            if method == "GET" and path == "/api/settings":
                self._send_json(settings)
                return
            if method == "PUT" and path == "/api/settings":
                self._send_json(handle_update_settings(conn, self._read_json_body(), actor))
                return
            if method == "POST" and path == "/api/customizer/reset":
                self._send_json(handle_reset_customizer(conn, actor))
                return
            if method == "POST" and path == "/api/settings/clear-data":
                clear_clinical_data(conn)
                self._send_json({"ok": True})
                return
            if method == "POST" and path == "/api/settings/restore-sample":
                restore_sample_data(conn)
                self._send_json({"ok": True})
                return
            if method == "GET" and path == "/api/backup/db":
                db_bytes = handle_backup_db_bytes()
                self._send_bytes(db_bytes, "application/octet-stream", filename="hospital_backup.db")
                return
            if method == "GET" and path == "/api/backup/json":
                payload = json.dumps(handle_export_json(conn), indent=2, ensure_ascii=False).encode("utf-8")
                self._send_bytes(payload, "application/json; charset=utf-8", filename="hospital_export.json")
                return
            if method == "GET" and path == "/api/backup/status":
                include_drive = qs.get("drive", "0") == "1"
                self._send_json(get_backup_status(include_drive_files=include_drive))
                return
            if method == "POST" and path == "/api/backup/run-now":
                body = self._read_json_body()
                self._send_json(run_backup_now(trigger="Manual", upload_drive=body.get("upload_drive", True), actor=actor))
                return
            if method == "POST" and path == "/api/backup/gdrive/config":
                body = self._read_json_body()
                self._send_json(configure_gdrive_credentials(
                    client_id=str(body.get("client_id") or ""),
                    client_secret=str(body.get("client_secret") or ""),
                    credentials_json_text=str(body.get("credentials_json") or ""),
                ))
                return
            if method == "GET" and path == "/api/backup/gdrive/auth-url":
                host_hdr = self.headers.get("Host") or "127.0.0.1:8080"
                redirect_uri = f"http://{host_hdr}/api/backup/gdrive/callback"
                self._send_json({"url": build_gdrive_auth_url(redirect_uri)})
                return
            if method == "POST" and path == "/api/backup/gdrive/unlink":
                unlink_gdrive()
                self._send_json({"ok": True})
                return
            if method == "GET" and len(parts) == 4 and parts[1] == "backup" and parts[2] == "local":
                safe_name = Path(parts[3]).name
                target_file = (get_backup_dir() / safe_name).resolve()
                if not str(target_file).startswith(str(get_backup_dir().resolve())) or not target_file.is_file():
                    raise APIError("Backup file not found.", status=404)
                self._send_bytes(target_file.read_bytes(), "application/octet-stream", filename=safe_name)
                return
            if method == "GET" and path == "/api/audit-logs":
                logs = rows_to_dicts(conn.execute("SELECT * FROM audit_logs ORDER BY id DESC LIMIT 100").fetchall())
                self._send_json(logs)
                return

            # Patients
            if path == "/api/patients":
                if method == "GET":
                    self._send_json(handle_list_patients(conn, qs.get("q", "")))
                    return
                if method == "POST":
                    self._send_json(handle_create_patient(conn, self._read_json_body(), actor), status=201)
                    return
            if len(parts) == 3 and parts[1] == "patients" and parts[2].isdigit():
                pid = int(parts[2])
                if method == "GET":
                    self._send_json(handle_get_patient(conn, pid))
                    return
                if method == "PUT":
                    self._send_json(handle_update_patient(conn, pid, self._read_json_body(), actor))
                    return
                if method == "DELETE":
                    self._send_json(handle_delete_patient(conn, pid, actor))
                    return

            # OPD & Prescriptions
            if path == "/api/opd":
                if method == "GET":
                    self._send_json(handle_list_opd(conn, qs.get("date", ""), qs.get("status", ""), qs.get("doctor_id", "")))
                    return
                if method == "POST":
                    self._send_json(handle_create_opd(conn, self._read_json_body(), actor), status=201)
                    return
            if len(parts) == 3 and parts[1] == "opd" and parts[2].isdigit():
                oid = int(parts[2])
                if method == "PUT":
                    self._send_json(handle_update_opd(conn, oid, self._read_json_body(), actor))
                    return
                if method == "DELETE":
                    self._send_json(handle_delete_opd(conn, oid, actor))
                    return
            if len(parts) == 4 and parts[1] == "opd" and parts[2].isdigit() and parts[3] == "consult" and method == "POST":
                self._send_json(handle_opd_consult(conn, int(parts[2]), self._read_json_body(), actor))
                return
            if path == "/api/prescriptions" and method == "GET":
                self._send_json(handle_list_prescriptions(conn, qs.get("dispensed", ""), qs.get("patient_id", "")))
                return
            if len(parts) == 3 and parts[1] == "prescriptions" and parts[2].isdigit() and method == "GET":
                self._send_json(handle_get_prescription(conn, int(parts[2])))
                return

            # Panchakarma & Therapies
            if path == "/api/panchakarma/catalog":
                if method == "GET":
                    self._send_json(handle_list_panchakarma_catalog(conn))
                    return
                if method == "POST":
                    self._send_json(handle_create_panchakarma_catalog(conn, self._read_json_body(), actor), status=201)
                    return
            if len(parts) == 4 and parts[1] == "panchakarma" and parts[2] == "catalog" and parts[3].isdigit():
                pk_id = int(parts[3])
                if method == "PUT":
                    self._send_json(handle_update_panchakarma_catalog(conn, pk_id, self._read_json_body(), actor))
                    return
                if method == "DELETE":
                    self._send_json(handle_delete_panchakarma_catalog(conn, pk_id, actor))
                    return
            if path == "/api/panchakarma/sessions":
                if method == "GET":
                    self._send_json(handle_list_panchakarma_sessions(conn, qs.get("date", ""), qs.get("status", "")))
                    return
                if method == "POST":
                    self._send_json(handle_create_panchakarma_session(conn, self._read_json_body(), actor), status=201)
                    return
            if len(parts) == 4 and parts[1] == "panchakarma" and parts[2] == "sessions" and parts[3].isdigit():
                sid = int(parts[3])
                if method == "PUT":
                    self._send_json(handle_update_panchakarma_session(conn, sid, self._read_json_body(), actor))
                    return
                if method == "DELETE":
                    self._send_json(handle_delete_panchakarma_session(conn, sid, actor))
                    return

            # IPD, Wards & Beds
            if path == "/api/ipd/overview" and method == "GET":
                self._send_json(handle_ipd_overview(conn))
                return
            if path == "/api/wards" and method == "POST":
                self._send_json(handle_create_ward(conn, self._read_json_body(), actor), status=201)
                return
            if path == "/api/beds" and method == "POST":
                self._send_json(handle_create_bed(conn, self._read_json_body(), actor), status=201)
                return
            if len(parts) == 4 and parts[1] == "beds" and parts[2].isdigit() and parts[3] == "status" and method == "PUT":
                self._send_json(handle_update_bed_status(conn, int(parts[2]), self._read_json_body(), actor))
                return
            if path == "/api/ipd/admit" and method == "POST":
                self._send_json(handle_admit_patient(conn, self._read_json_body(), actor), status=201)
                return
            if len(parts) == 4 and parts[1] == "ipd" and parts[2] == "admissions" and parts[3].isdigit() and method == "GET":
                self._send_json(handle_get_admission(conn, int(parts[3])))
                return
            if len(parts) == 5 and parts[1] == "ipd" and parts[2] == "admissions" and parts[3].isdigit():
                adm_id = int(parts[3])
                action = parts[4]
                if action == "notes" and method == "POST":
                    self._send_json(handle_add_ipd_note(conn, adm_id, self._read_json_body(), actor), status=201)
                    return
                if action == "transfer" and method == "POST":
                    self._send_json(handle_transfer_bed(conn, adm_id, self._read_json_body(), actor))
                    return
                if action == "discharge" and method == "POST":
                    self._send_json(handle_discharge_patient(conn, adm_id, self._read_json_body(), actor))
                    return

            # Suppliers & Procurement
            if path == "/api/suppliers":
                if method == "GET":
                    self._send_json(handle_list_suppliers(conn, qs.get("q", "")))
                    return
                if method == "POST":
                    self._send_json(handle_create_supplier(conn, self._read_json_body(), actor), status=201)
                    return
            if len(parts) == 3 and parts[1] == "suppliers" and parts[2].isdigit():
                sid = int(parts[2])
                if method == "PUT":
                    self._send_json(handle_update_supplier(conn, sid, self._read_json_body(), actor))
                    return
                if method == "DELETE":
                    self._send_json(handle_delete_supplier(conn, sid, actor))
                    return
            if path == "/api/suppliers/payments":
                if method == "GET":
                    sid_p = int(qs["supplier_id"]) if qs.get("supplier_id") and qs["supplier_id"].isdigit() else None
                    self._send_json(handle_list_supplier_payments(conn, sid_p))
                    return
                if method == "POST":
                    self._send_json(handle_pay_supplier(conn, self._read_json_body(), actor), status=201)
                    return

            # Pharmacy
            if path == "/api/pharmacy/batches":
                if method == "GET":
                    mid_p = int(qs["medicine_id"]) if qs.get("medicine_id") and qs["medicine_id"].isdigit() else None
                    sid_p = int(qs["supplier_id"]) if qs.get("supplier_id") and qs["supplier_id"].isdigit() else None
                    only_act = qs.get("active", "0") == "1"
                    self._send_json(handle_list_medicine_batches(conn, mid_p, sid_p, only_act))
                    return
                if method == "POST":
                    self._send_json(handle_receive_purchase_batch(conn, self._read_json_body(), actor), status=201)
                    return
            if len(parts) == 5 and parts[1] == "pharmacy" and parts[2] == "batches" and parts[3].isdigit() and parts[4] == "pay" and method == "POST":
                body = self._read_json_body()
                body["batch_id"] = int(parts[3])
                self._send_json(handle_pay_supplier(conn, body, actor), status=201)
                return
            if path == "/api/pharmacy/medicines":
                if method == "GET":
                    self._send_json(handle_list_medicines(conn, qs.get("q", ""), qs.get("filter", "all")))
                    return
                if method == "POST":
                    self._send_json(handle_create_medicine(conn, self._read_json_body(), actor), status=201)
                    return
            if len(parts) == 4 and parts[1] == "pharmacy" and parts[2] == "medicines" and parts[3].isdigit():
                med_id = int(parts[3])
                if method == "PUT":
                    self._send_json(handle_update_medicine(conn, med_id, self._read_json_body(), actor))
                    return
                if method == "DELETE":
                    self._send_json(handle_delete_medicine(conn, med_id, actor))
                    return
            if len(parts) == 5 and parts[1] == "pharmacy" and parts[2] == "medicines" and parts[3].isdigit() and parts[4] == "restock" and method == "POST":
                self._send_json(handle_restock_medicine(conn, int(parts[3]), self._read_json_body(), actor))
                return
            if path == "/api/pharmacy/movements" and method == "GET":
                d_from = qs.get("from", "").strip()
                d_to = qs.get("to", "").strip()
                if d_from and d_to:
                    rows = rows_to_dicts(
                        conn.execute(
                            """
                            SELECT sm.*, m.name AS medicine_name, m.medicine_code, m.unit
                            FROM stock_movements sm
                            JOIN medicines m ON m.id = sm.medicine_id
                            WHERE substr(sm.created_at, 1, 10) BETWEEN ? AND ?
                            ORDER BY sm.id DESC LIMIT 200
                            """,
                            (d_from, d_to),
                        ).fetchall()
                    )
                else:
                    rows = rows_to_dicts(
                        conn.execute(
                            """
                            SELECT sm.*, m.name AS medicine_name, m.medicine_code, m.unit
                            FROM stock_movements sm
                            JOIN medicines m ON m.id = sm.medicine_id
                            ORDER BY sm.id DESC LIMIT 150
                            """
                        ).fetchall()
                    )
                self._send_json(rows)
                return
            if path == "/api/pharmacy/dispense" and method == "POST":
                self._send_json(handle_dispense_pharmacy(conn, self._read_json_body(), actor))
                return
            if path == "/api/pharmacy/returns":
                if method == "GET":
                    self._send_json(handle_list_medicine_returns(conn))
                    return
                if method == "POST":
                    self._send_json(handle_return_medicine(conn, self._read_json_body(), actor), status=201)
                    return

            # Reference Books, Diseases & Medicine Formulations
            if path == "/api/reference/books":
                if method == "GET":
                    self._send_json(handle_list_reference_books(conn, qs.get("q", "")))
                    return
                if method == "POST":
                    self._send_json(handle_create_reference_book(conn, self._read_json_body(), actor), status=201)
                    return
            if len(parts) == 4 and parts[1] == "reference" and parts[2] == "books" and parts[3].isdigit() and method == "DELETE":
                self._send_json(handle_delete_reference_book(conn, int(parts[3]), actor))
                return
            if path == "/api/reference/diseases":
                if method == "GET":
                    self._send_json(handle_list_diseases(conn, qs.get("q", ""), qs.get("category", "")))
                    return
                if method == "POST":
                    self._send_json(handle_create_disease(conn, self._read_json_body(), actor), status=201)
                    return
            if len(parts) == 4 and parts[1] == "reference" and parts[2] == "diseases" and parts[3].isdigit():
                did = int(parts[3])
                if method == "PUT":
                    self._send_json(handle_update_disease(conn, did, self._read_json_body(), actor))
                    return
                if method == "DELETE":
                    self._send_json(handle_delete_disease(conn, did, actor))
                    return
            if path == "/api/reference/medicines":
                if method == "GET":
                    self._send_json(handle_list_medicine_refs(conn, qs.get("q", ""), qs.get("type", "")))
                    return
                if method == "POST":
                    self._send_json(handle_create_medicine_ref(conn, self._read_json_body(), actor), status=201)
                    return
            if len(parts) == 4 and parts[1] == "reference" and parts[2] == "medicines" and parts[3].isdigit():
                ref_id = int(parts[3])
                if method == "PUT":
                    self._send_json(handle_update_medicine_ref(conn, ref_id, self._read_json_body(), actor))
                    return
                if method == "DELETE":
                    self._send_json(handle_delete_medicine_ref(conn, ref_id, actor))
                    return

            # Laboratory
            if path == "/api/lab/catalog":
                if method == "GET":
                    self._send_json(rows_to_dicts(conn.execute("SELECT * FROM lab_tests_catalog ORDER BY category, name").fetchall()))
                    return
                if method == "POST":
                    self._send_json(handle_create_lab_test_catalog(conn, self._read_json_body(), actor), status=201)
                    return
            if len(parts) == 4 and parts[1] == "lab" and parts[2] == "catalog" and parts[3].isdigit():
                tid = int(parts[3])
                if method == "PUT":
                    self._send_json(handle_update_lab_test_catalog(conn, tid, self._read_json_body(), actor))
                    return
                if method == "DELETE":
                    self._send_json(handle_delete_lab_test_catalog(conn, tid, actor))
                    return
            if path == "/api/lab/orders":
                if method == "GET":
                    self._send_json(handle_list_lab_orders(conn, qs.get("status", ""), qs.get("q", "")))
                    return
                if method == "POST":
                    self._send_json(handle_create_lab_order(conn, self._read_json_body(), actor), status=201)
                    return
            if len(parts) == 4 and parts[1] == "lab" and parts[2] == "orders" and parts[3].isdigit():
                oid = int(parts[3])
                if method == "PUT":
                    self._send_json(handle_update_lab_order(conn, oid, self._read_json_body(), actor))
                    return
                if method == "DELETE":
                    self._send_json(handle_delete_lab_order(conn, oid, actor))
                    return

            # Billing & Expenses
            if path == "/api/billing/invoices":
                if method == "GET":
                    self._send_json(handle_list_invoices(conn, qs.get("status", ""), qs.get("q", "")))
                    return
                if method == "POST":
                    self._send_json(handle_create_invoice(conn, self._read_json_body(), actor), status=201)
                    return
            if len(parts) == 4 and parts[1] == "billing" and parts[2] == "invoices" and parts[3].isdigit():
                iid = int(parts[3])
                if method == "GET":
                    self._send_json(handle_get_invoice(conn, iid))
                    return
                if method == "DELETE":
                    self._send_json(handle_delete_invoice(conn, iid, actor))
                    return
            if len(parts) == 5 and parts[1] == "billing" and parts[2] == "invoices" and parts[3].isdigit():
                inv_id = int(parts[3])
                if parts[4] == "payments" and method == "POST":
                    self._send_json(handle_record_payment(conn, inv_id, self._read_json_body(), actor))
                    return
                if parts[4] == "cancel" and method == "PUT":
                    self._send_json(handle_cancel_invoice(conn, inv_id, actor))
                    return

            if path == "/api/expenses":
                if method == "GET":
                    self._send_json(handle_list_expenses(conn, qs.get("from", ""), qs.get("to", "")))
                    return
                if method == "POST":
                    self._send_json(handle_create_expense(conn, self._read_json_body(), actor), status=201)
                    return
            if len(parts) == 3 and parts[1] == "expenses" and parts[2].isdigit() and method == "DELETE":
                self._send_json(handle_delete_expense(conn, int(parts[2]), actor))
                return

            # Staff
            if path == "/api/staff":
                if method == "GET":
                    self._send_json(handle_list_staff(conn))
                    return
                if method == "POST":
                    self._send_json(handle_create_staff(conn, self._read_json_body(), actor), status=201)
                    return
            if len(parts) == 3 and parts[1] == "staff" and parts[2].isdigit():
                sid = int(parts[2])
                if method == "PUT":
                    self._send_json(handle_update_staff(conn, sid, self._read_json_body(), actor))
                    return
                if method == "DELETE":
                    self._send_json(handle_delete_staff(conn, sid, actor))
                    return
            if len(parts) == 4 and parts[1] == "staff" and parts[2].isdigit() and parts[3] == "attendance" and method == "POST":
                self._send_json(handle_mark_attendance(conn, int(parts[2]), self._read_json_body(), actor))
                return

            raise APIError(f"Endpoint not found: {method} {path}", status=404)

        except APIError as err:
            conn.rollback()
            self._send_json({"error": err.message}, status=err.status)
        except Exception as exc:
            conn.rollback()
            self._send_json({"error": f"Internal server error: {exc}"}, status=500)
        finally:
            conn.close()


def create_server(host: str = "127.0.0.1", port: int = 8080) -> ThreadingHTTPServer:
    """Initialize DB, start auto-backup scheduler, and create configured ThreadingHTTPServer."""
    init_db()
    start_backup_scheduler()
    return ThreadingHTTPServer((host, port), HospitalRequestHandler)


def main() -> None:
    parser = argparse.ArgumentParser(description="Hospital Management System Local Server")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (use 0.0.0.0 for hospital LAN access)")
    parser.add_argument("--port", type=int, default=8080, help="HTTP port (default: 8080)")
    args = parser.parse_args()

    server = create_server(args.host, args.port)
    bound_host, bound_port = server.server_address
    print(f"Hospital Management System running at http://{bound_host}:{bound_port}")
    if bound_host == "0.0.0.0":
        import socket
        try:
            lan_ip = socket.gethostbyname(socket.gethostname())
            print(f"LAN Access URL: http://{lan_ip}:{bound_port}")
        except OSError:
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down Hospital Management System...")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()

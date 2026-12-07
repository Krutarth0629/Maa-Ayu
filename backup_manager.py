"""Local rolling SQLite backups, Google Drive OAuth 2.0 + Drive v3 sync, and auto-backup scheduler."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

from db import DATA_DIR, get_connection, get_db_path, log_audit, now_iso

_BACKUP_LOCK = threading.Lock()
_PENDING_OAUTH: dict[str, dict[str, str]] = {}
_SCHEDULER_STARTED = False


def get_backup_dir() -> Path:
    custom = os.environ.get("HOSPITAL_BACKUP_DIR")
    bdir = Path(custom) if custom else (get_db_path().parent / "auto_backups")
    bdir.mkdir(parents=True, exist_ok=True)
    return bdir


def get_gdrive_auth_path() -> Path:
    override = os.environ.get("HOSPITAL_GDRIVE_AUTH_PATH")
    if override:
        path = Path(override)
        path.parent.mkdir(parents=True, exist_ok=True)
        return path
    db_parent = get_db_path().parent
    db_parent.mkdir(parents=True, exist_ok=True)
    return db_parent / ".gdrive_auth.json"


def load_gdrive_auth() -> dict[str, Any]:
    path = get_gdrive_auth_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_gdrive_auth(data: dict[str, Any]) -> None:
    path = get_gdrive_auth_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _get_settings_map(conn: sqlite3.Connection) -> dict[str, str]:
    rows = conn.execute("SELECT key, value FROM settings").fetchall()
    return {r["key"]: r["value"] for r in rows}


def _set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, value))


def create_hot_sqlite_backup(dest_path: Path) -> Path:
    """Safely snapshot the active SQLite database (with WAL checkpoint) to dest_path."""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    src = get_connection(get_db_path())
    try:
        dst = sqlite3.connect(str(dest_path))
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    return dest_path


def prune_local_backups(folder: Path, max_keep: int) -> int:
    """Keep only the newest max_keep .db backups in folder; return count removed."""
    if max_keep <= 0 or not folder.is_dir():
        return 0
    files = sorted(
        [p for p in folder.iterdir() if p.is_file() and p.name.startswith("hospital_backup_") and p.suffix == ".db"],
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    removed = 0
    for old_file in files[max_keep:]:
        try:
            old_file.unlink()
            removed += 1
        except OSError:
            pass
    return removed


def list_local_backups() -> list[dict[str, Any]]:
    bdir = get_backup_dir()
    files = sorted(
        [p for p in bdir.iterdir() if p.is_file() and p.suffix == ".db"],
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    out = []
    for p in files[:30]:
        st = p.stat()
        out.append({
            "name": p.name,
            "path": str(p),
            "size_kb": round(st.st_size / 1024, 1),
            "modified_at": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
        })
    return out


# ---------- Google OAuth 2.0 & Drive v3 Helpers ----------

def _http_json(url: str, method: str = "GET", headers: dict[str, str] | None = None, data: bytes | None = None) -> dict[str, Any]:
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as err:
        detail = err.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Google API error ({err.code}): {detail}") from err


def configure_gdrive_credentials(client_id: str = "", client_secret: str = "", credentials_json_text: str = "") -> dict[str, Any]:
    """Save Google Cloud OAuth Desktop App client_id and client_secret."""
    cid = client_id.strip()
    csec = client_secret.strip()

    if credentials_json_text.strip():
        try:
            parsed = json.loads(credentials_json_text)
        except json.JSONDecodeError as exc:
            raise ValueError("Invalid Google credentials JSON format.") from exc
        block = parsed.get("installed") or parsed.get("web") or parsed
        cid = str(block.get("client_id") or "").strip()
        csec = str(block.get("client_secret") or "").strip()

    if not cid:
        raise ValueError("Google OAuth Client ID is required.")

    auth = load_gdrive_auth()
    auth["client_id"] = cid
    if csec:
        auth["client_secret"] = csec
    save_gdrive_auth(auth)
    return {"configured": True, "client_id": cid}


def build_gdrive_auth_url(redirect_uri: str) -> str:
    """Create a Google OAuth 2.0 authorization URL using PKCE for linking Gmail / Google Drive."""
    auth = load_gdrive_auth()
    client_id = str(auth.get("client_id") or "").strip()
    if not client_id:
        raise ValueError("Please enter your Google OAuth Client ID (or paste credentials.json) first.")

    state = secrets.token_urlsafe(24)
    code_verifier = secrets.token_urlsafe(48)
    challenge_digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    code_challenge = base64.urlsafe_b64encode(challenge_digest).rstrip(b"=").decode("ascii")

    _PENDING_OAUTH[state] = {
        "code_verifier": code_verifier,
        "redirect_uri": redirect_uri,
        "created_at": str(time.time()),
    }

    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": "https://www.googleapis.com/auth/drive.file https://www.googleapis.com/auth/userinfo.email",
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    return "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode(params)


def complete_gdrive_oauth(code: str, state: str) -> dict[str, Any]:
    """Exchange OAuth authorization code for refresh_token and fetch linked Gmail address."""
    pending = _PENDING_OAUTH.pop(state, None)
    if not pending:
        raise ValueError("Invalid or expired OAuth state. Please try linking again.")

    auth = load_gdrive_auth()
    client_id = str(auth.get("client_id") or "")
    client_secret = str(auth.get("client_secret") or "")

    form_data = {
        "code": code,
        "client_id": client_id,
        "redirect_uri": pending["redirect_uri"],
        "grant_type": "authorization_code",
        "code_verifier": pending["code_verifier"],
    }
    if client_secret:
        form_data["client_secret"] = client_secret

    token_resp = _http_json(
        "https://oauth2.googleapis.com/token",
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data=urllib.parse.urlencode(form_data).encode("utf-8"),
    )

    access_token = token_resp.get("access_token")
    refresh_token = token_resp.get("refresh_token") or auth.get("refresh_token")
    if not access_token or not refresh_token:
        raise RuntimeError("Google did not return a refresh token. Ensure consent prompt completed.")

    email = ""
    try:
        profile = _http_json(
            "https://www.googleapis.com/oauth2/v2/userinfo",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        email = str(profile.get("email") or "")
    except Exception:
        email = "Linked Google Account"

    auth["refresh_token"] = refresh_token
    auth["linked_email"] = email
    auth["linked_at"] = now_iso()
    save_gdrive_auth(auth)

    conn = get_connection()
    try:
        log_audit(conn, "Admin", "LINK_GDRIVE", "Backup", email, "Linked Google Drive account for backups")
        conn.commit()
    finally:
        conn.close()
    return {"email": email}


def _refresh_access_token(auth: dict[str, Any]) -> str:
    client_id = str(auth.get("client_id") or "")
    client_secret = str(auth.get("client_secret") or "")
    refresh_token = str(auth.get("refresh_token") or "")
    if not client_id or not refresh_token:
        raise RuntimeError("Google Drive account is not linked.")

    form = {
        "client_id": client_id,
        "refresh_token": refresh_token,
        "grant_type": "refresh_token",
    }
    if client_secret:
        form["client_secret"] = client_secret

    resp = _http_json(
        "https://oauth2.googleapis.com/token",
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data=urllib.parse.urlencode(form).encode("utf-8"),
    )
    token = resp.get("access_token")
    if not token:
        raise RuntimeError("Failed to refresh Google access token.")
    return str(token)


def _ensure_drive_folder(access_token: str, auth: dict[str, Any], folder_name: str = "Ayurvedic Hospital Backups") -> str:
    folder_id = str(auth.get("folder_id") or "")
    if folder_id:
        try:
            meta = _http_json(
                f"https://www.googleapis.com/drive/v3/files/{urllib.parse.quote(folder_id)}?fields=id,trashed",
                headers={"Authorization": f"Bearer {access_token}"},
            )
            if meta.get("id") and not meta.get("trashed"):
                return folder_id
        except Exception:
            pass

    q = urllib.parse.quote(f"name='{folder_name}' and mimeType='application/vnd.google-apps.folder' and trashed=false")
    search = _http_json(
        f"https://www.googleapis.com/drive/v3/files?q={q}&fields=files(id,name)",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    files = search.get("files") or []
    if files:
        folder_id = files[0]["id"]
    else:
        created = _http_json(
            "https://www.googleapis.com/drive/v3/files",
            method="POST",
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "application/json",
            },
            data=json.dumps({"name": folder_name, "mimeType": "application/vnd.google-apps.folder"}).encode("utf-8"),
        )
        folder_id = created["id"]

    auth["folder_id"] = folder_id
    save_gdrive_auth(auth)
    return folder_id


def _upload_file_to_drive(access_token: str, folder_id: str, file_path: Path) -> dict[str, Any]:
    boundary = "hms_drive_boundary_" + secrets.token_hex(8)
    metadata = json.dumps({
        "name": file_path.name,
        "parents": [folder_id],
    }).encode("utf-8")
    file_bytes = file_path.read_bytes()

    body = (
        f"--{boundary}\r\n"
        f"Content-Type: application/json; charset=UTF-8\r\n\r\n"
    ).encode("utf-8") + metadata + (
        f"\r\n--{boundary}\r\n"
        f"Content-Type: application/octet-stream\r\n\r\n"
    ).encode("utf-8") + file_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")

    return _http_json(
        "https://www.googleapis.com/upload/drive/v3/files?uploadType=multipart&fields=id,name,size,createdTime",
        method="POST",
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": f"multipart/related; boundary={boundary}",
        },
        data=body,
    )


def _prune_drive_backups(access_token: str, folder_id: str, max_keep: int) -> int:
    if max_keep <= 0:
        return 0
    q = urllib.parse.quote(f"'{folder_id}' in parents and trashed=false")
    resp = _http_json(
        f"https://www.googleapis.com/drive/v3/files?q={q}&orderBy=createdTime desc&pageSize=100&fields=files(id,name,createdTime)",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    files = resp.get("files") or []
    removed = 0
    for f in files[max_keep:]:
        try:
            _http_json(
                f"https://www.googleapis.com/drive/v3/files/{urllib.parse.quote(f['id'])}",
                method="DELETE",
                headers={"Authorization": f"Bearer {access_token}"},
            )
            removed += 1
        except Exception:
            pass
    return removed


def list_drive_backups() -> list[dict[str, Any]]:
    auth = load_gdrive_auth()
    if not auth.get("refresh_token"):
        return []
    access_token = _refresh_access_token(auth)
    folder_id = _ensure_drive_folder(access_token, auth)
    q = urllib.parse.quote(f"'{folder_id}' in parents and trashed=false")
    resp = _http_json(
        f"https://www.googleapis.com/drive/v3/files?q={q}&orderBy=createdTime desc&pageSize=20&fields=files(id,name,size,createdTime)",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    return resp.get("files") or []


def unlink_gdrive() -> None:
    auth = load_gdrive_auth()
    for k in ("refresh_token", "linked_email", "linked_at", "folder_id"):
        auth.pop(k, None)
    save_gdrive_auth(auth)


def run_backup_now(trigger: str = "Manual", upload_drive: bool = True, actor: str = "Hospital Admin") -> dict[str, Any]:
    """Perform a hot SQLite backup locally (plus optional custom folder & Google Drive upload) and apply retention limits."""
    with _BACKUP_LOCK:
        conn = get_connection()
        try:
            settings = _get_settings_map(conn)
            max_keep = max(1, int(settings.get("backup_max_keep") or 10))
            custom_folder = str(settings.get("backup_local_folder") or "").strip()
        finally:
            conn.close()

        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"hospital_backup_{stamp}.db"
        local_dir = get_backup_dir()
        local_file = create_hot_sqlite_backup(local_dir / filename)
        prune_local_backups(local_dir, max_keep)

        custom_copied = None
        if custom_folder:
            cpath = Path(custom_folder)
            if cpath.is_dir():
                custom_copied = create_hot_sqlite_backup(cpath / filename)
                prune_local_backups(cpath, max_keep)

        drive_result = None
        drive_error = ""
        auth = load_gdrive_auth()
        if upload_drive and auth.get("refresh_token"):
            try:
                access_token = _refresh_access_token(auth)
                folder_id = _ensure_drive_folder(access_token, auth)
                drive_result = _upload_file_to_drive(access_token, folder_id, local_file)
                _prune_drive_backups(access_token, folder_id, max_keep)
            except Exception as exc:
                drive_error = str(exc)

        ts = now_iso()
        status_msg = f"{trigger} local backup saved ({filename})"
        if drive_result:
            status_msg += f" • Uploaded to Google Drive ({drive_result.get('name')})"
        elif drive_error:
            status_msg += f" • Drive upload warning: {drive_error}"

        conn = get_connection()
        try:
            _set_setting(conn, "last_local_backup_at", ts)
            if drive_result:
                _set_setting(conn, "last_gdrive_backup_at", ts)
            _set_setting(conn, "last_backup_status", status_msg)
            log_audit(conn, actor, "BACKUP", "Database", filename, status_msg)
            conn.commit()
        finally:
            conn.close()

        return {
            "ok": True,
            "filename": filename,
            "local_path": str(local_file),
            "custom_path": str(custom_copied) if custom_copied else "",
            "gdrive_uploaded": bool(drive_result),
            "gdrive_file": drive_result,
            "gdrive_error": drive_error,
            "status_message": status_msg,
            "timestamp": ts,
        }


def get_backup_status(include_drive_files: bool = False) -> dict[str, Any]:
    conn = get_connection()
    try:
        settings = _get_settings_map(conn)
    finally:
        conn.close()

    auth = load_gdrive_auth()
    drive_files = []
    drive_list_error = ""
    if include_drive_files and auth.get("refresh_token"):
        try:
            drive_files = list_drive_backups()
        except Exception as exc:
            drive_list_error = str(exc)

    return {
        "auto_enabled": settings.get("backup_auto_enabled", "1") == "1",
        "interval_minutes": int(settings.get("backup_interval_minutes") or 360),
        "max_keep": int(settings.get("backup_max_keep") or 10),
        "local_folder": settings.get("backup_local_folder", ""),
        "default_backup_dir": str(get_backup_dir()),
        "last_local_backup_at": settings.get("last_local_backup_at", ""),
        "last_gdrive_backup_at": settings.get("last_gdrive_backup_at", ""),
        "last_backup_status": settings.get("last_backup_status", ""),
        "local_backups": list_local_backups(),
        "gdrive": {
            "has_client_id": bool(auth.get("client_id")),
            "client_id_preview": (auth.get("client_id", "")[:18] + "...") if auth.get("client_id") else "",
            "linked": bool(auth.get("refresh_token")),
            "linked_email": auth.get("linked_email", ""),
            "linked_at": auth.get("linked_at", ""),
            "files": drive_files,
            "list_error": drive_list_error,
        },
    }


def _scheduler_loop() -> None:
    while True:
        try:
            time.sleep(30)
            conn = get_connection()
            try:
                settings = _get_settings_map(conn)
            finally:
                conn.close()

            if settings.get("backup_auto_enabled", "1") != "1":
                continue
            interval_mins = int(settings.get("backup_interval_minutes") or 0)
            if interval_mins <= 0:
                continue

            last_str = settings.get("last_local_backup_at", "")
            due = False
            if not last_str:
                due = True
            else:
                try:
                    last_dt = datetime.strptime(last_str, "%Y-%m-%d %H:%M:%S")
                    elapsed_mins = (datetime.now() - last_dt).total_seconds() / 60.0
                    due = elapsed_mins >= interval_mins
                except ValueError:
                    due = True

            if due:
                run_backup_now(trigger="Auto-Scheduled", upload_drive=True, actor="AutoBackup")
        except Exception:
            # Never crash background scheduler thread
            pass


def start_backup_scheduler() -> None:
    """Start the background auto-backup daemon thread once per server process."""
    global _SCHEDULER_STARTED
    if _SCHEDULER_STARTED:
        return
    if os.environ.get("HOSPITAL_DISABLE_SCHEDULER") == "1":
        return
    _SCHEDULER_STARTED = True
    t = threading.Thread(target=_scheduler_loop, name="HospitalBackupScheduler", daemon=True)
    t.start()

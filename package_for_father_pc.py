"""Package the Ayurvedic Hospital App into a clean, portable ZIP ready to send to another Windows PC."""

from __future__ import annotations

import shutil
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TOP_FOLDER = "Ayurvedic_Hospital_App"

INCLUDE_FILES = [
    "1_EXTRACT_ZIP_FIRST.txt",
    "app.py",
    "db.py",
    "ayurved_catalog_data.py",
    "api_handlers.py",
    "backup_manager.py",
    "desktop_app.pyw",
    "make_icon.py",
    "hospital.ico",
    "start_hospital.bat",
    "start_hospital_lan.bat",
    "SETUP_ON_FATHER_PC.bat",
    "README.md",
]

INCLUDE_DIRS = ["static", "tests", "runtime"]


def build_zip() -> tuple[Path, Path]:
    dist_dir = ROOT / "dist"
    dist_dir.mkdir(parents=True, exist_ok=True)
    zip_path = dist_dir / "Ayurvedic_Hospital_For_Dad.zip"

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel in INCLUDE_FILES:
            src = ROOT / rel
            if src.is_file():
                zf.write(src, f"{TOP_FOLDER}/{rel}")

        for dir_name in INCLUDE_DIRS:
            base = ROOT / dir_name
            if not base.is_dir():
                continue
            for file in base.rglob("*"):
                if not file.is_file():
                    continue
                if "__pycache__" in file.parts or file.suffix == ".pyc":
                    continue
                arc = f"{TOP_FOLDER}/{file.relative_to(ROOT).as_posix()}"
                zf.write(file, arc)

    desktop_dir = Path.home() / "Desktop"
    desktop_zip = desktop_dir / "Ayurvedic_Hospital_For_Dad.zip"
    if desktop_dir.is_dir():
        shutil.copy2(zip_path, desktop_zip)
    return zip_path, desktop_zip


if __name__ == "__main__":
    zpath, dpath = build_zip()
    size_kb = round(zpath.stat().st_size / 1024, 1)
    print(f"Packaged cleanly: {zpath} ({size_kb} KB)")
    if dpath.exists():
        print(f"Copied to Desktop: {dpath}")

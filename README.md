# Ayurvedic Hospital & Panchakarma Management System

A private, zero-dependency, offline-first Windows desktop & LAN web application built specifically for an **Ayurvedic Doctor, Chikitsalaya & Panchakarma Hospital**.

## Features Included
- **Dashboard:** Live OPD & Panchakarma therapy counts, inpatient ward occupancy, daily revenue vs. expenses chart, pending dues, and low-stock/expiry alerts.
- **Ayurvedic OPD & Vaidya Consultations:** Token queue, vitals, **Prakriti, Agni, Koshtha, Nadi Pariksha & Ashtavidha examination**, **Aushadha Rx with Anupana (vehicle)**, **Pathya / Apathya diet chart**, printable Chikitsa Patra, and one-click Panchakarma / Lab ordering.
- **Panchakarma & Therapies:** Daily Therapy Board (`Abhyanga`, `Shirodhara`, `Swedana`, `Kati/Janu Basti`, `Virechana`, `Basti`, `Nasya`, `Patra Pinda Sweda`, `Udwartana`, `Netra Tarpana`), multi-day course scheduling, therapist & therapy room assignment, medicated oil (`Tailam`/`Kwath`) tracking, and course billing.
- **Patients & Prakriti EMR:** Auto-generated `UHID`, Prakriti/Agni/Koshtha profile, allergy & chronic disease tracking, longitudinal OPD/IPD/Panchakarma/Rx/Lab/Billing history.
- **IPD, Wards & Beds:** Visual ward & bed board (`Kayachikitsa Wards`, `Panchakarma Kutir Suites`, `Shalya Care`), admissions with advance deposits, Vaidya rounds, bed transfers, and discharge summary + settlement billing.
- **Ayurvedic Pharmacy:** Churna, Kwath/Kashayam, Asava/Arishta, Tailam, Ghritam, Vati/Gutika, Guggulu & Rasayana inventory, batch & expiry alerts, Rx dispensing, and stock ledger.
- **Laboratory & Roga Nidana:** Diagnostic test catalog, sample collection, structured parameter reports, and printable lab reports.
- **Billing, Accounts, Staff & Backup:** Split/partial payments, Hospital Expenses cashbook, Vaidya & Therapist attendance, CSV exports, hot SQLite `.db` backups, and optional Staff PIN Lock (`1234` default Admin PIN).

## How to Run
### Option 1: Standalone Desktop App (Recommended)
Double-click the **`Hospital Management`** icon on your Windows Desktop (`C:\Users\kruta\Desktop\Hospital Management.lnk`), or run `pythonw desktop_app.pyw` in this directory.
This opens a dedicated Hospital Management desktop window (no browser tabs or terminal window), starts the local SQLite server automatically, and saves/closes cleanly when you close the window.

### Option 2: Standard Web Browser Mode
Double-click **`start_hospital.bat`** (or run `python app.py` in this directory).
Your browser will open `http://127.0.0.1:8080`.

### Option 2: Hospital LAN (Multiple Desks on Same Wi-Fi / Network)
Double-click **`start_hospital_lan.bat`** (or run `python app.py --host 0.0.0.0 --port 8080`).
Other computers or tablets (Reception, Doctor Chamber, Pharmacy, Lab) on the same hospital Wi-Fi can open the LAN URL printed in the terminal window.

## Going Live for Your Father's Hospital
1. Open **Settings & Backup** from the left menu.
2. Update your **Hospital Name**, **Director Name**, **Registration No.**, **Address**, **Phone**, **Currency Symbol** (`₹`, `$`, etc.), and **Print Footer**, then click **Save Hospital Settings**.
3. When ready to start entering real patients, click **Clear Patient & Clinical Records** (this removes the demonstration patients, bills, and stock while keeping your Wards, Beds, Staff, and Hospital Profile).
4. Optionally enable **Internal Staff PIN Lock** (default Admin PIN is `1234` — you can change PINs per staff member in **Doctors & Staff**).

## Sending This App to Your Father's PC (Windows 7 / 8 / 10 / 11 Ready!)
1. Send **`Ayurvedic_Hospital_For_Dad.zip`** (`C:\Users\kruta\Desktop\Ayurvedic_Hospital_For_Dad.zip`) via WhatsApp, Email, Google Drive, or USB pendrive to your father's PC.
2. On your father's PC, right-click the ZIP → **Extract All...** (e.g., to `Documents\Ayurvedic_Hospital_App`).
3. Open the extracted folder and double-click **`SETUP_ON_FATHER_PC.bat`**.
   - **Zero Python installation needed:** Portable **Python 3.8.10 (32-bit)** is already bundled inside the `runtime/` folder, so it works on both 32-bit and 64-bit Windows 7, 8, 10, and 11.
   - It creates a fresh Ayurvedic database, puts the **`Hospital Management`** icon on your father's Desktop, and launches the app.
   - **Windows 7 Browser Note:** Internet Explorer is too old for modern web apps. If Chrome or Edge isn't already on his Windows 7 PC, install **Firefox 115 ESR** or **Supermium** once (or use **LAN Mode** via `start_hospital_lan.bat` to open the clinic from any newer laptop/tablet/phone on the same Wi-Fi!).
   - **If Windows 7 shows a missing `api-ms-win-crt` DLL error:** Install Microsoft's free *Visual C++ 2015–2019 Redistributable (x86)* once.

## Google Drive (Gmail) & Auto-Backup Setup
1. Inside the app, open **Settings & Backup** from the left menu.
2. Under **Auto-Backup Schedule (Limited Interval)**, choose your interval (e.g., `Every 6 Hours`) and retention limit (e.g., `Keep Latest 10 Backups`), then click **Save Schedule**. Local rolling backups start automatically under `data/auto_backups/` (and any optional synced folder such as Google Drive for Desktop).
3. To link Gmail / Google Drive directly inside the app:
   - In [Google Cloud Console](https://console.cloud.google.com/), create a free project, enable **Google Drive API**, configure OAuth Consent Screen (add your father's Gmail as a Test User if in Testing mode), and create an **OAuth Client ID → Desktop app**.
   - Paste the downloaded `credentials.json` (or Client ID & Secret) into **Link Google Drive (Gmail Account)** → click **Save Google Credentials** → click **Link Gmail Account** and sign in once.
   - Click **Backup Now (1-Click)** anytime, or let the auto-scheduler upload backups to `"Ayurvedic Hospital Backups"` on Google Drive and prune old copies automatically.

## Running Automated Tests
```powershell
python tests\test_hospital_api.py
```

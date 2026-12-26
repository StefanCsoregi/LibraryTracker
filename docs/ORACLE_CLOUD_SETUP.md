# Oracle Cloud Linux Setup Guide

This guide walks you through running both the **Nintendo Store Tracker background refresh daemon** and the **LibraryTracker dark-theme web app** 24/7 on an **Oracle Cloud Infrastructure (OCI)** Always Free Linux VM. Everything uses pure Python + SQLite (no Node.js build step, no external database), so it works identically on **Ubuntu (22.04 / 24.04)** and **Oracle Linux (8 / 9)**, on **ARM64 (Ampere A1)** and **x86_64 (E2.1.Micro)**.

---

## 1. Create an Oracle Cloud Always Free VM

1. Sign in to the Oracle Cloud Console.
2. Go to **Compute** → **Instances** → **Create instance**.
3. Choose an image:
   - Recommended: **Canonical Ubuntu 24.04** (default SSH user: `ubuntu`)
   - Alternative: **Oracle Linux 9** (default SSH user: `opc`)
4. Choose an Always Free eligible shape:
   - **VM.Standard.E2.1.Micro** (1 OCPU, 1 GB RAM) — plenty for both services, or
   - **VM.Standard.A1.Flex** (ARM64 Ampere, up to 4 OCPUs / 24 GB RAM Always Free)
5. Download your **SSH private key** when prompted and ensure the VM has a **public IPv4 address**.

Connect to the VM:

```bash
chmod 600 /path/to/your-key.key
ssh -i /path/to/your-key.key ubuntu@<YOUR_PUBLIC_IP>
# (Use opc@<YOUR_PUBLIC_IP> on Oracle Linux)
```

---

## 2. Install System Packages

### Ubuntu 22.04 / 24.04

```bash
sudo apt-get update
sudo apt-get install -y python3 python3-venv python3-pip sqlite3 git
```

### Oracle Linux 8 / 9

```bash
sudo dnf install -y python3 python3-pip sqlite git
```

Verify Python 3.10+ is installed:

```bash
python3 --version
```

---

## 3. Clone the Repository

```bash
sudo mkdir -p /opt/nintendo_store_tracker
sudo chown "$USER:$USER" /opt/nintendo_store_tracker
git clone https://github.com/StefanCsoregi/LibraryTracker.git /opt/nintendo_store_tracker
cd /opt/nintendo_store_tracker
```

*(To pull future updates later: `cd /opt/nintendo_store_tracker && git pull`, reinstall requirements if needed, and restart the services.)*

---

## 4. Create the Virtual Environment & Install Dependencies

```bash
cd /opt/nintendo_store_tracker
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```

Run the test suite to verify everything on the VM:

```bash
python3 -m unittest discover -s tests -v
```

---

## 5. Review `config.yaml`

```bash
nano /opt/nintendo_store_tracker/config.yaml
```

Key sections:

```yaml
schedule:
  timezone: "UTC" # e.g. "Europe/Bucharest"
  refresh_times:
    - name: "Refresh 1"
      time: "04:00"   # 4 AM
    - name: "Refresh 2"
      time: "16:00"   # 4 PM
  run_on_startup_if_empty: true

web:
  host: "0.0.0.0"
  port: 8080
  page_size: 25
  store_base_url: "https://www.nintendo.com"
  secure_cookie: false   # Set to true when serving behind HTTPS (Caddy/Nginx)
  auth:
    username: 'nintendogameslib'
    password: 'L18r4ryG4m3$F0rTh3N!nt3nd0'
```

> **Security tip:** You can override credentials with environment variables (`NINTENDO_WEB_USERNAME`, `NINTENDO_WEB_PASSWORD`, `NINTENDO_WEB_SECRET_KEY`) and restrict file permissions with `chmod 600 config.yaml`. Keep single quotes around the password in YAML so `$` and `!` are treated literally.

---

## 6. Run a Smoke Test & Initial Sync

```bash
cd /opt/nintendo_store_tracker
source .venv/bin/activate
python3 main.py run-once --max-games 50
python3 main.py status
```

A full refresh fetches ~24,000+ games (including Nintendo Switch 2, Nintendo Switch, categories, PEGI rating, co-op, player counts, demos) and queries EUR prices in batches of 50 (roughly 2–5 minutes). Running it manually once or letting the daemon start it on an empty DB populates your library right away.

> **Upgrading from an older DB:** If you already ran an earlier version of the tracker, the database schema automatically migrates new columns (`game_categories_json`, `product_catalog_description`, `age_rating_value`, `coop_play`, `players_from_*`/`players_to_*`) and creates the `refresh_errors` and `captchas` tables. Run `python3 main.py run-once` once to populate the new fields for existing games.

---

## 7. Open Port `8080` in Oracle Cloud & OS Firewall

To reach the website at `http://<YOUR_PUBLIC_IP>:8080`:

### A. Oracle Cloud Console (VCN Security List / Ingress Rule)
1. Go to **Networking** → **Virtual Cloud Networks** → click your VCN → **Subnets** → click your public subnet → **Default Security List**.
2. Click **Add Ingress Rules**:
   - **Source CIDR:** `0.0.0.0/0` *(or your own IP `/32` for tighter security)*
   - **IP Protocol:** `TCP`
   - **Destination Port Range:** `8080`
   - **Description:** `LibraryTracker Web UI`
3. Save the rule.

### B. Linux OS Firewall on the VM

**Ubuntu (iptables / ufw):**

```bash
# If using ufw:
sudo ufw allow 8080/tcp

# Oracle Ubuntu images often ship with strict default iptables rules:
sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 8080 -j ACCEPT
sudo netfilter-persistent save
```

**Oracle Linux (firewalld):**

```bash
sudo firewall-cmd --permanent --add-port=8080/tcp
sudo firewall-cmd --reload
```

---

## 8. Start Both Services with `systemd` (Recommended)

### A. Data Aggregation Daemon (refreshes at 4 AM and 4 PM)

```bash
sudo cp /opt/nintendo_store_tracker/deploy/nintendo-tracker.service /etc/systemd/system/nintendo-tracker.service
# On Oracle Linux, replace 'ubuntu' with 'opc':
# sudo sed -i 's/ubuntu/opc/g' /etc/systemd/system/nintendo-tracker.service

sudo systemctl daemon-reload
sudo systemctl enable --now nintendo-tracker
sudo systemctl status nintendo-tracker
```

### B. Web Application (Gunicorn WSGI server on port 8080)

```bash
sudo cp /opt/nintendo_store_tracker/deploy/nintendo-tracker-web.service /etc/systemd/system/nintendo-tracker-web.service
# On Oracle Linux, replace 'ubuntu' with 'opc':
# sudo sed -i 's/ubuntu/opc/g' /etc/systemd/system/nintendo-tracker-web.service

sudo systemctl daemon-reload
sudo systemctl enable --now nintendo-tracker-web
sudo systemctl status nintendo-tracker-web
```

Open `http://<YOUR_PUBLIC_IP>:8080` in your browser (desktop or mobile!) and sign in with the credentials from `config.yaml` and the captcha code.

### Quick Test Without `systemd`

```bash
cd /opt/nintendo_store_tracker
source .venv/bin/activate
python3 main.py web --host 0.0.0.0 --port 8080
```

*(For 24/7 production use, prefer `nintendo-tracker-web.service` with `gunicorn` above.)*

### Optional: HTTPS with a Custom Domain (Caddy)

If you point a domain (e.g. `games.example.com`) to your VM's IP and open ports `80` and `443`:

```bash
sudo apt-get install -y caddy
```

Add to `/etc/caddy/Caddyfile`:

```caddy
games.example.com {
    reverse_proxy 127.0.0.1:8080
}
```

Then set `web.secure_cookie: true` in `config.yaml`, bind gunicorn to `127.0.0.1:8080`, and run:

```bash
sudo systemctl reload caddy
sudo systemctl restart nintendo-tracker-web
```

---

## 9. Viewing Logs, Updating, and Backups

```bash
# Live logs
sudo journalctl -u nintendo-tracker -f
sudo journalctl -u nintendo-tracker-web -f

# Apply config.yaml changes
sudo systemctl restart nintendo-tracker nintendo-tracker-web

# Safe live SQLite backup (works even while services run)
sqlite3 /opt/nintendo_store_tracker/data/nintendo_games.db ".backup '/home/ubuntu/nintendo_games_backup.db'"

# Update from GitHub
cd /opt/nintendo_store_tracker
git pull
.venv/bin/pip install -r requirements.txt
sudo systemctl restart nintendo-tracker nintendo-tracker-web
```

### Alternative: Using `cron` instead of `nintendo-tracker.service`

```bash
mkdir -p /opt/nintendo_store_tracker/logs
crontab -e
# Paste the lines from /opt/nintendo_store_tracker/deploy/crontab.example
```

---

## 10. Troubleshooting

- **Can't reach `http://<IP>:8080`**: Verify both the OCI VCN Ingress Rule *and* the VM firewall (`iptables`/`ufw`/`firewalld`), then confirm `curl http://127.0.0.1:8080/health` returns `{"status":"ok",...}` on the VM.
- **Captcha keeps failing behind multiple workers**: Captchas are persisted in SQLite (`captchas` table), so multiple gunicorn workers share them cleanly; make sure the VM system clock is synced (`timedatectl status`).
- **Config edits didn't take effect**: Restart the service(s) with `sudo systemctl restart nintendo-tracker nintendo-tracker-web`.
- **Missing new fields on old games**: Run `python3 main.py run-once` once after upgrading to backfill categories, descriptions, PEGI values, co-op, and per-mode player counts.

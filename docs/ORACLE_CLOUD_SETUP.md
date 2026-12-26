# Oracle Cloud Linux Setup Guide

This guide walks you through running **Nintendo Store Tracker** 24/7 on an **Oracle Cloud Infrastructure (OCI)** Always Free Linux VM. The app uses pure Python and SQLite, so it works identically on both **Ubuntu (22.04 / 24.04)** and **Oracle Linux (8 / 9)**, as well as **ARM64 (Ampere A1)** and **x86_64 (E2.1.Micro)**.

---

## 1. Create an Oracle Cloud Always Free VM

1. Sign in to the Oracle Cloud Console.
2. Go to **Compute** → **Instances** → **Create instance**.
3. Choose an image:
   - Recommended: **Canonical Ubuntu 24.04** (default SSH user: `ubuntu`)
   - Alternative: **Oracle Linux 9** (default SSH user: `opc`)
4. Choose an Always Free eligible shape:
   - **VM.Standard.E2.1.Micro** (1 OCPU, 1 GB RAM) — plenty for this app, or
   - **VM.Standard.A1.Flex** (ARM64 Ampere, up to 4 OCPUs / 24 GB RAM Always Free)
5. Download your **SSH private key** when prompted.
6. Ensure the VM has a **public IPv4 address** and outbound internet access (enabled by default in a standard VCN). No inbound firewall ports need to be opened because this app only makes outbound HTTPS calls.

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

## 3. Deploy the Application

Create the target directory `/opt/nintendo_store_tracker` owned by your user:

```bash
sudo mkdir -p /opt/nintendo_store_tracker
sudo chown "$USER:$USER" /opt/nintendo_store_tracker
```

Copy the project files to the VM (run this **from your local computer**):

```bash
scp -i /path/to/your-key.key -r ./nintendo_store_tracker/* ubuntu@<YOUR_PUBLIC_IP>:/opt/nintendo_store_tracker/
```

*(Alternatively, push the folder to a private/public Git repo and `git clone` it into `/opt/nintendo_store_tracker` on the VM.)*

---

## 4. Create the Virtual Environment & Install Dependencies

Back on the Oracle Cloud VM:

```bash
cd /opt/nintendo_store_tracker
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```

Run the test suite to confirm everything works on the VM:

```bash
python3 -m unittest discover -s tests -v
```

---

## 5. Configure Recurrence Times & Region

Edit `config.yaml`:

```bash
nano /opt/nintendo_store_tracker/config.yaml
```

Key settings:

```yaml
schedule:
  # Use your preferred IANA timezone (e.g. "UTC", "Europe/Bucharest", "Europe/Berlin")
  timezone: "UTC"
  refresh_times:
    - name: "Refresh 1"
      time: "04:00"   # 4 AM
    - name: "Refresh 2"
      time: "16:00"   # 4 PM
  run_on_startup_if_empty: true

api:
  page_size: 200
  price_country: "DE" # Germany returns prices in EUR
  price_lang: "en"
  price_batch_size: 50
  request_delay_seconds: 0.2
```

To add a third refresh at noon, just append:

```yaml
    - name: "Refresh 3"
      time: "12:00"
```

---

## 6. Run a Smoke Test & Initial Sync

First run a tiny smoke test to verify connectivity to both Nintendo APIs from your Oracle Cloud region:

```bash
cd /opt/nintendo_store_tracker
source .venv/bin/activate
python3 main.py run-once --max-games 50
python3 main.py status
python3 main.py list --on-sale --limit 10
```

A full refresh fetches ~24,000+ games and queries EUR prices in batches of 50 (taking roughly 2–5 minutes depending on API latency and `request_delay_seconds`). You can either run it manually now or let the `systemd` daemon trigger it automatically on startup when the DB is empty (`run_on_startup_if_empty: true`).

---

## 7. Run 24/7 as a `systemd` Service (Recommended)

The repository includes a ready-made unit file at `deploy/nintendo-tracker.service`.

1. Install the service file:

   ```bash
   sudo cp /opt/nintendo_store_tracker/deploy/nintendo-tracker.service /etc/systemd/system/nintendo-tracker.service
   ```

2. If you use **Oracle Linux** (`opc` user) instead of Ubuntu (`ubuntu` user), update `User=` and `Group=`:

   ```bash
   sudo sed -i 's/ubuntu/opc/g' /etc/systemd/system/nintendo-tracker.service
   ```

3. Enable and start the service:

   ```bash
   sudo systemctl daemon-reload
   sudo systemctl enable --now nintendo-tracker
   ```

4. Check status and live logs:

   ```bash
   sudo systemctl status nintendo-tracker
   sudo journalctl -u nintendo-tracker -f
   ```

5. Whenever you edit `config.yaml` (e.g., to change the refresh times), restart the service:

   ```bash
   sudo systemctl restart nintendo-tracker
   ```

### Alternative: Using `cron` instead of `systemd`

If you prefer not to keep a long-running Python daemon, use `deploy/crontab.example`:

```bash
mkdir -p /opt/nintendo_store_tracker/logs
crontab -e
# Paste the entries from /opt/nintendo_store_tracker/deploy/crontab.example
```

Note: `cron` uses the VM's OS timezone (`timedatectl`). On Ubuntu/Oracle Linux you can set it with `sudo timedatectl set-timezone UTC` (or `Europe/Bucharest`, etc.).

---

## 8. Managing Your Library & Actions

From `/opt/nintendo_store_tracker`:

```bash
# View summary, last refresh timestamp, and upcoming scheduled runs
.venv/bin/python main.py status

# View recent refresh run history
.venv/bin/python main.py history --limit 10

# Search games and show active discounts
.venv/bin/python main.py list --search "Zelda"
.venv/bin/python main.py list --on-sale --order-by discount --limit 25

# View full JSON details for one game (by fs_id or NSUID)
.venv/bin/python main.py show 1316162

# Assign a personal action (Liked, Disliked, Neutral, Bought, or clear)
.venv/bin/python main.py set-action 1316162 Liked
.venv/bin/python main.py list --action Liked
```

---

## 9. Backups & Maintenance

- **Safe live backup** of SQLite (works even while a refresh runs):

  ```bash
  sqlite3 /opt/nintendo_store_tracker/data/nintendo_games.db ".backup '/home/ubuntu/nintendo_games_backup.db'"
  ```

- **Check database size**:

  ```bash
  ls -lh /opt/nintendo_store_tracker/data/
  ```

- **Troubleshooting**:
  - `Another refresh is currently running`: A refresh already holds `data/nintendo_games.db.lock`. Wait for it to finish or check `journalctl -u nintendo-tracker`.
  - `HTTP 429` or timeouts: Increase `api.request_delay_seconds` (e.g. `0.5`) or `api.request_timeout_seconds` (e.g. `60`) in `config.yaml` and restart the service.
  - Clock/schedule mismatch: Check `schedule.timezone` in `config.yaml` and run `python3 main.py status` to inspect the exact computed upcoming timestamps.

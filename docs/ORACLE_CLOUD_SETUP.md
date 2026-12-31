# Oracle Cloud Linux Setup Guide

This guide walks you through running the **LibraryTracker refresh daemon** and web app 24/7 on an **Oracle Cloud Infrastructure (OCI)** Always Free Linux VM. Everything uses pure Python + SQLite (no Node.js build step, no external database), so it works identically on **Ubuntu (22.04 / 24.04)** and **Oracle Linux (8 / 9)**, on **ARM64 (Ampere A1)** and **x86_64 (E2.1.Micro)**.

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
sudo mkdir -p /opt/library_tracker
sudo chown "$USER:$USER" /opt/library_tracker
git clone https://github.com/StefanCsoregi/LibraryTracker.git /opt/library_tracker
cd /opt/library_tracker
```

*(To pull future updates later: `cd /opt/library_tracker && git pull`, reinstall requirements if needed, and restart the services.)*

### Upgrading an existing `/opt/nintendo_store_tracker` installation

The package and service names are now generic. Stop the old services, update the checkout, and move it to the new path before installing the renamed units:

```bash
sudo systemctl disable --now nintendo-tracker nintendo-tracker-web
cd /opt/nintendo_store_tracker
git pull
cd /opt
sudo mv nintendo_store_tracker library_tracker
# Before copying the web unit, restore its secret OCID using the new LIBRARY_TRACKER_ variable name.
sudo cp /opt/library_tracker/deploy/library-tracker.service /etc/systemd/system/library-tracker.service
sudo cp /opt/library_tracker/deploy/library-tracker-web.service /etc/systemd/system/library-tracker-web.service
sudo systemctl daemon-reload
sudo systemctl enable --now library-tracker library-tracker-web
```

The database filename remains `data/nintendo_games.db` to preserve existing catalog data. If using cron, replace the old paths in your crontab with those in `deploy/crontab.example`. Update custom service environment variables from the old `NINTENDO_*` names to their `LIBRARY_TRACKER_*` equivalents.

---

## 4. Create the Virtual Environment & Install Dependencies

```bash
cd /opt/library_tracker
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

## 5. Create the OCI Vault user secret

The web app reads its users from OCI Vault at startup using the VM's instance-principal identity. No usernames or passwords belong in `config.yaml` or the service file. The refresh scheduler does not need access to this secret.

1. In the OCI Console, open **Identity & Security** → **Vault** and create/select a vault and encryption key in the VM's region.
2. Open **Secrets** → **Create secret**. Give it a name such as `librarytracker-web-users`, select the vault and key, and enter the following JSON as the secret contents (replace the example values with unique usernames and strong passwords):

   ```json
   {
     "users": [
       {
         "username": "owner",
         "password": "replace-with-a-unique-strong-password",
         "is_admin": true,
         "areas": []
       },
       {
         "username": "reader",
         "password": "replace-with-another-unique-strong-password",
         "is_admin": false,
         "areas": ["library"]
       }
     ]
   }
   ```

   Supported areas are `library` and `errors`. Admin users can access both areas regardless of their `areas` list. Non-admin users need each area they should visit listed explicitly.

3. Copy the secret's **OCID** from its details page.
4. Create an OCI **dynamic group** for the VM. For example, name it `LibraryTrackerInstances` and use a matching rule for this instance:

   ```text
   instance.id = '<YOUR_INSTANCE_OCID>'
   ```

5. Add an IAM policy in the compartment containing the secret:

   ```text
   Allow dynamic-group LibraryTrackerInstances to read secret-bundles in compartment <SECRET_COMPARTMENT>
   ```

   If the VM and secret are in different compartments, create the policy in the secret's compartment and keep the dynamic group name exact.

6. Configure the web service to use the secret OCID. Before copying the service unit in step 8, add this line to `/opt/library_tracker/deploy/library-tracker-web.service` in its `[Service]` section (do not put the secret JSON or password in this environment variable):

   ```ini
   Environment=LIBRARY_TRACKER_WEB_USERS_SECRET_OCID=<YOUR_SECRET_OCID>
   ```

   The same OCID can instead be set as `web.auth.users_secret_ocid` in `config.yaml`. Protect the config file and service file from untrusted local users.

   `config.yaml` contains only ordinary app settings and the optional Vault secret OCID:

   ```yaml
   schedule:
     timezone: "UTC"
     refresh_times:
       - name: "Refresh 1"
         time: "04:00"
       - name: "Refresh 2"
         time: "16:00"
   web:
     host: "0.0.0.0"
     port: 8080
     page_size: 25
     auth:
       users_secret_ocid: null
   ```

   Set the schedule timezone independently if the scheduled refresh times should also use Romania's timezone; the web header always displays timestamps in `Europe/Bucharest`.

When adding, removing, or changing users, create a new secret version in the OCI Console and restart the web service to load it:

```bash
sudo systemctl daemon-reload
sudo systemctl restart library-tracker-web
sudo journalctl -u library-tracker-web -n 50 --no-pager
```

The `oci` Python SDK is installed from `requirements.txt`; the SDK uses instance principals, so do not configure OCI API keys on the VM.

---

### 5B. Create the Watchmode API secret

The refresh daemon also reads the Watchmode API key from OCI Vault using
the VM's instance-principal identity. The key is never stored in the repository
or in plain text in `config.yaml`.

1. In the Watchmode Developers Platform, create an API key.
2. In OCI Vault, create a secret such as `librarytracker-watchmode-api-key`. Store
   its contents as JSON:

   ```json
   {
     "api_key": "YOUR_WATCHMODE_API_KEY"
   }
   ```

3. Copy the secret OCID. Add it to the `watchmode.api_key_secret_ocid`
   setting in `config.yaml`, or set this environment variable in
   `/opt/library_tracker/deploy/library-tracker.service`:

   ```ini
   Environment=LIBRARY_TRACKER_WATCHMODE_API_SECRET_OCID=<YOUR_SECRET_OCID>
   ```

4. Ensure the VM's dynamic group policy from section 5 also grants
   `read secret-bundles` access to this secret's compartment. If the Movie of
   the Night secret is in another compartment, add the corresponding policy
   there as well.

The default configuration refreshes Romania (`ro`) and searches these providers:
`netflix`, `prime`, `hbo`, `disney`, and `rakutentv`. Edit the
`watchmode.countries` and `watchmode.providers` lists to
change them. The Watchmode source IDs are resolved dynamically for Romania from its `/sources/` endpoint. The first successful complete Watchmode snapshot clears the old Movie of the Night titles and their saved show actions before importing the new catalogue. Keep this secret OCID if convenient, but replace its stored value with the Watchmode API key.

Watchmode is used only for Romanian catalogue discovery through its provider directory and paginated List Titles endpoint. LibraryTracker does not call Watchmode's per-title Details or Sources endpoints. This keeps Watchmode usage to approximately one credit per 250-title list page plus one provider-directory lookup per refresh.

The streaming catalogue refresh runs first, followed by the Nintendo catalogue
and pricing refresh, within the same `library-tracker` daemon process. Movies
and series are imported as individual show records; seasons and episodes are
not separate library entries. If a country refresh fails or pagination is
incomplete, the previous availability state for that country is preserved.

### 5C. Configure TMDB metadata and streaming availability

TMDB can supply the selected title metadata and country-specific provider availability without consuming Watchmode credits. LibraryTracker uses the TMDB API Read Access Token (not the v3 API key) and stores the returned fields in the existing SQLite database.

1. Create an API Read Access Token in your TMDB account settings.
2. In OCI Vault, create a secret such as `librarytracker-tmdb-api-token`. Store either the raw token or this JSON:

   ```json
   {
     "access_token": "YOUR_TMDB_API_READ_ACCESS_TOKEN"
   }
   ```

3. Copy the secret OCID and set `tmdb.access_token_secret_ocid` in `config.yaml`, or add this environment variable to `deploy/library-tracker.service`:

   ```ini
   Environment=LIBRARY_TRACKER_TMDB_API_READ_ACCESS_TOKEN_SECRET_OCID=<YOUR_SECRET_OCID>
   ```

4. Set `tmdb.enabled: true` in `config.yaml`. The VM instance principal must be allowed to read this secret. If the secret is in another compartment, add the corresponding `read secret-bundles` policy there.

When a title is first added to the local library, LibraryTracker fetches and stores its detailed metadata from TMDB. On subsequent daily refreshes, existing titles are not queried for metadata again; only their Romanian streaming-provider availability is refreshed. There are no time-based metadata or availability caches. If a TMDB request fails, previously stored values are preserved and the Watchmode catalogue refresh can still complete.

TMDB provider availability is supplied in partnership with JustWatch. Keep the required TMDB and JustWatch attribution when displaying or redistributing this data, and review TMDB's current API terms and licensing requirements before public/commercial use.

## 6. Run a Smoke Test & Initial Sync

```bash
cd /opt/library_tracker
source .venv/bin/activate
python3 main.py run-once --max-games 50
python3 main.py status
```

A full refresh fetches the configured store catalog (currently including Nintendo Switch 2 and Nintendo Switch products, categories, PEGI ratings, co-op, player counts, and demos) and queries EUR prices in batches of 50 (roughly 2–5 minutes). Running it manually once or letting the daemon start it on an empty DB populates your library right away.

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
sudo cp /opt/library_tracker/deploy/library-tracker.service /etc/systemd/system/library-tracker.service
# On Oracle Linux, replace 'ubuntu' with 'opc':
# sudo sed -i 's/ubuntu/opc/g' /etc/systemd/system/library-tracker.service

sudo systemctl daemon-reload
sudo systemctl enable --now library-tracker
sudo systemctl status library-tracker
```

### B. Web Application (Gunicorn WSGI server on port 8080)

```bash
sudo cp /opt/library_tracker/deploy/library-tracker-web.service /etc/systemd/system/library-tracker-web.service
# On Oracle Linux, replace 'ubuntu' with 'opc':
# sudo sed -i 's/ubuntu/opc/g' /etc/systemd/system/library-tracker-web.service

sudo systemctl daemon-reload
sudo systemctl enable --now library-tracker-web
sudo systemctl status library-tracker-web
```

Open `http://<YOUR_PUBLIC_IP>:8080` in your browser (desktop or mobile!) and sign in with one of the users stored in the Vault secret and the captcha code.

### Quick Test Without `systemd`

```bash
cd /opt/library_tracker
source .venv/bin/activate
python3 main.py web --host 0.0.0.0 --port 8080
```

*(For 24/7 production use, prefer `library-tracker-web.service` with `gunicorn` above.)*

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
sudo systemctl restart library-tracker-web
```

---

## 9. Viewing Logs, Updating, and Backups

Before each refresh, the service creates a consistent SQLite backup in
`data/backups/library/`. It keeps the 20 most recent backups and removes older
ones automatically. Keep enough disk space available for the database and its
backups.

```bash
# Live logs
sudo journalctl -u library-tracker -f
sudo journalctl -u library-tracker-web -f

# Apply config.yaml changes
sudo systemctl restart library-tracker library-tracker-web

# Safe live SQLite backup (works even while services run)
sqlite3 /opt/library_tracker/data/nintendo_games.db ".backup '/home/ubuntu/library_backup.db'"

# Update from GitHub
cd /opt/library_tracker
git pull
.venv/bin/pip install -r requirements.txt
sudo systemctl restart library-tracker library-tracker-web
```

### Alternative: Using `cron` instead of `library-tracker.service`

```bash
mkdir -p /opt/library_tracker/logs
crontab -e
# Paste the lines from /opt/library_tracker/deploy/crontab.example
```

---

### 9A. Enable Admin server controls and log viewing

The Admin page can pull the latest code from the GitHub `main` branch, restart
the two LibraryTracker systemd services, and view their recent journal logs.
These endpoints are restricted to authenticated admin users and require CSRF
validation. The restart buttons also require an explicit browser confirmation.

The code pull runs as the `ubuntu` service account in
`/opt/library_tracker` and uses `git pull --ff-only origin main`. Make sure the
repository remote is configured with working GitHub authentication for that
account and that the working tree is clean.

To allow only the two requested service restarts, install the repository's
restricted sudoers file:

```bash
sudo install -o root -g root -m 0440 \
  /opt/library_tracker/deploy/library-tracker-admin.sudoers \
  /etc/sudoers.d/library-tracker-admin
sudo visudo -cf /etc/sudoers.d/library-tracker-admin
```

The included sudoers file assumes the Ubuntu deployment account is named
`ubuntu`. If you use Oracle Linux with account `opc`, replace `ubuntu` with
`opc` before installing it. It grants no general shell or systemctl access;
it permits only the listed service restart commands and the fixed delayed
restart command needed to restart the web service without cutting off its own
HTTP response.

To let the web service read the system journal without granting sudo access
to journalctl, add its service account to the `systemd-journal` group:

```bash
sudo usermod -aG systemd-journal ubuntu
sudo systemctl restart library-tracker-web
```

If the deployment account is `opc`, use that account instead. The Admin log
viewer allows selecting either service, requests 1–2000 lines (default 150),
and filters the returned recent journal entries by case-insensitive text.

After installing these permissions, open **Admin → Server management**. Use
**Pull code from GitHub** first, then restart whichever service needs to load
the updated code. The pull action does not automatically restart either
service.

---

## 10. Troubleshooting

- **Can't reach `http://<IP>:8080`**: Verify both the OCI VCN Ingress Rule *and* the VM firewall (`iptables`/`ufw`/`firewalld`), then confirm `curl http://127.0.0.1:8080/health` returns `{"status":"ok",...}` on the VM.
- **Captcha keeps failing behind multiple workers**: Captchas are persisted in SQLite (`captchas` table), so multiple gunicorn workers share them cleanly; make sure the VM system clock is synced (`timedatectl status`).
- **Config edits didn't take effect**: Restart the service(s) with `sudo systemctl restart library-tracker library-tracker-web`.
- **Missing new fields on old games**: Run `python3 main.py run-once` once after upgrading to backfill categories, descriptions, PEGI values, co-op, and per-mode player counts.

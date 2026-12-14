# Launch guide

Phase 12 is **done when the pilot companies have worked for 2 weeks with no blocking problem and
the restore drill succeeded** (docs/PROJECT_PLAN.md). Root → **Pilot** tracks both: it lists the
pilot companies, their clean days, and a launch checklist that turns green item by item.

1. [Set up the server](#1-set-up-the-server) (once)
2. [Deploy a new version](#2-deploy-a-new-version)
3. [Backups and restoring](#3-backups-and-restoring)
4. [Monitoring and alerts](#4-monitoring-and-alerts)
5. [Load test on the test server](#5-load-test-on-the-test-server)
6. [The pilot](#6-the-pilot)
7. [Launch day](#7-launch-day)

---

## 1. Set up the server

**A server that already runs other sites:** `sudo bash deploy/install_server.sh <domain>` (from a
clone of the repository) does all of this section beside them: its own user, Redis (port 6380),
database, app port (8100) and one nginx site for that domain, checked with `nginx -t` first. Run it
again to finish the certificate once the domain points to the server; later, `sudo crm-update`
deploys a new version.

One Ubuntu 24.04 server to start (docs/PROJECT_PLAN.md §17). The load test (loadtest/README.md)
showed about 55 ms of CPU per incoming message: for the full target (50 messages a second) plan
**8 vCPU / 16 GB**, or 4 vCPU with PostgreSQL on its own server, and confirm with §5.

```bash
# Packages
sudo apt install nginx postgresql-16 postgresql-client-16 redis-server python3.12-venv \
    certbot python3-certbot-nginx rclone
# (optional, for PDF reports) sudo apt install libpango-1.0-0 libpangoft2-1.0-0

# A user and folders: code is read-only to the services, data and logs are not
sudo useradd --system --home /srv/crm --shell /usr/sbin/nologin crm
sudo mkdir -p /srv/crm/app /srv/crm/data/{media,private_media,backups} /var/log/crm /etc/crm
sudo chown -R crm:crm /srv/crm/data /var/log/crm
sudo chmod 750 /srv/crm/data/backups
# nginx sends private files itself (X-Accel-Redirect), so its group may read them
sudo chgrp www-data /srv/crm/data/private_media && sudo chmod 2750 /srv/crm/data/private_media

# PostgreSQL: CREATEDB is needed for the monthly restore drill (it restores into a scratch database)
sudo -u postgres psql -c "CREATE ROLE crm LOGIN CREATEDB PASSWORD '<password>';"
sudo -u postgres psql -c "CREATE DATABASE omnichannel_crm OWNER crm;"
```

**Redis** (`/etc/redis/redis.conf`): `bind 127.0.0.1`, and `maxmemory-policy noeviction`. Redis
holds the Celery queues: a policy that evicts keys would silently drop queued messages.

**The code** (as a deploy user who owns /srv/crm/app):

```bash
cd /srv/crm/app && git clone <repository> .
python3.12 -m venv .venv && .venv/bin/pip install -r requirements/prod.txt
sudo cp deploy/crm.env.example /etc/crm/crm.env     # fill in every <...>
sudo chown root:crm /etc/crm/crm.env && sudo chmod 640 /etc/crm/crm.env
set -a && . /etc/crm/crm.env && set +a
.venv/bin/python manage.py backup --new-key         # put it in crm.env AND in your password manager
.venv/bin/python manage.py migrate
.venv/bin/python manage.py collectstatic --noinput
.venv/bin/python manage.py check --deploy
.venv/bin/python manage.py create_root_user --email <you@company> --name "<Your Name>"   # asks for the password
```

**Nginx and TLS:** copy `deploy/nginx/crm.conf` to `/etc/nginx/sites-available/`, change
`crm.example.com`, get the certificate (`certbot certonly --webroot -w /var/www/letsencrypt -d
crm.example.com`), link it into `sites-enabled`, `nginx -t && systemctl reload nginx`.

**Services:**

```bash
sudo cp deploy/systemd/*.service deploy/systemd/crm.target /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now crm.target          # web, live worker, bulk worker, beat
sudo systemctl enable --now crm-flower          # optional: Celery monitor on 127.0.0.1:5555
```

**Off-site copies:** `rclone config` (as root, then copy the config to `~crm/.config/rclone/`,
readable by `crm` only) for a remote called `offsite`; `BACKUP_UPLOAD_COMMAND` in crm.env uses it.

Check: `https://crm.example.com/health/` answers `{"status": "ok", ..., "workers": "ok"}`, and
Root → **System** shows every check green.

## 2. Deploy a new version

```bash
cd /srv/crm/app && git pull
.venv/bin/pip install -r requirements/prod.txt
set -a && . /etc/crm/crm.env && set +a
.venv/bin/python manage.py migrate
.venv/bin/python manage.py collectstatic --noinput
sudo systemctl restart crm.target
```

Browsers reconnect by themselves after the restart and fetch what they missed. Restart in a quiet
hour: tasks that were running go back to the queue (they are acknowledged late) and run again.

## 3. Backups and restoring

**Every night at 01:40** the bulk worker writes one encrypted file to `BACKUP_DIR`: the database
(`pg_dump`, one consistent snapshot), uploaded files and private files, and a manifest with the
row count of every table. It then runs `BACKUP_UPLOAD_COMMAND` (off the server) and removes local
copies older than `BACKUP_KEEP_DAYS` (and `BACKUP_PRUNE_COMMAND` off the server).

**On the 2nd of every month at 04:20** a restore drill restores the newest backup into a scratch
database, compares every table's rows and the files with the manifest, and drops the scratch
database. Root → System shows both, with **Back up now** and **Run a restore drill** buttons.

If a backup is more than `ALERT_BACKUP_HOURS` old, the last one was not uploaded, or the last
drill is more than `ALERT_DRILL_DAYS` old or failed, root users get an alert.

> The backup key is the only way to read the backups. Keep a copy **off the server**. Without it,
> a lost server means lost data.

### Full restore (the server is gone)

```bash
# On the new server: steps of §1 up to "The code", with the SAME BACKUP_ENCRYPTION_KEY and
# FIELD_ENCRYPTION_KEY (without the field key, channel tokens and SMTP passwords cannot be read).
sudo systemctl stop crm.target
rclone copy offsite:crm-backups/crm-YYYYMMDD-HHMMSS.tar.enc /srv/crm/data/backups/
.venv/bin/python manage.py backup_decrypt /srv/crm/data/backups/crm-YYYYMMDD-HHMMSS.tar.enc /tmp/restore.tar
mkdir /tmp/restore && tar -xf /tmp/restore.tar -C /tmp/restore
#   -> database.dump  media/  private_media/  manifest.json

sudo -u postgres dropdb omnichannel_crm && sudo -u postgres createdb -O crm omnichannel_crm
pg_restore --no-owner --no-privileges --exit-on-error -h 127.0.0.1 -U crm -d omnichannel_crm /tmp/restore/database.dump
sudo rsync -a /tmp/restore/media/ /srv/crm/data/media/
sudo rsync -a /tmp/restore/private_media/ /srv/crm/data/private_media/
sudo chown -R crm:crm /srv/crm/data && sudo chgrp -R www-data /srv/crm/data/private_media

.venv/bin/python manage.py migrate                  # only if the code is newer than the backup
sudo systemctl start crm.target
shred -u /tmp/restore.tar && rm -rf /tmp/restore    # plain copies of customer data
```

Then log in as root, open System, run **Back up now** and a **restore drill**, and check a few
companies' inboxes. Messages that arrived after the backup are not in it; providers retry their
webhooks for a while, so some come in again by themselves.

## 4. Monitoring and alerts

| What | Where |
|---|---|
| Everything in one place | Root → **System**: database, cache, each worker's heartbeat, queue lengths, disk, memory, backups, drills, open alerts, CSP reports |
| Alerts | the watch job checks every 5 minutes; a problem opens an alert, a fix closes it. Root users with *View system health* get a bell notification; **critical** alerts are also emailed (warnings too with `ALERT_EMAIL_WARNINGS=True`) |
| Errors | Sentry, when `SENTRY_DSN` is set (no personal data is sent) |
| Celery | Flower: `ssh -L 5555:127.0.0.1:5555 <server>`, then open http://127.0.0.1:5555 |
| Uptime | an outside monitor (UptimeRobot, Better Stack, …) on `https://crm.example.com/health/` every minute: alert when the status is not 200 **or** the body does not contain `"workers": "ok"` (`stale` = a worker stopped; `unknown` for the first minute after a start) |
| Logs | `journalctl -u crm-web -u crm-worker -u crm-worker-bulk -u crm-beat`, `/var/log/crm/app.log`, Nginx logs |

Limits for the alerts are in crm.env (`ALERT_*`): free disk below 15 % (critical below half of
that), free memory below 10 %, queues longer than their limit.

## 5. Load test on the test server

Before launch, on a test server built exactly like production: loadtest/README.md. The target is
200 agents, 50 incoming messages a second and a 10,000-recipient campaign at once. Pass: no errors,
"message reached an agent" p95 under 3 s and not growing, the `inbound` queue near 0, the campaign
done in about 10 minutes. If it does not pass, raise `WORKER_LIVE_CONCURRENCY` / CPU and run again.
Write the result into loadtest/README.md.

## 6. The pilot

Two or three real companies use the CRM for their daily work for **two weeks**.

1. Pick companies that will really use it (ideally one that lives in live chat, one that sends
   campaigns). Create them as usual (Root → Companies → New) and give them their guides: the
   in-app **Help** (agent and admin guides, English and Bangla).
2. Root → **Pilot** → add each company with a contact person. From then on the page counts its
   days without a blocking problem.
3. Everyone in a pilot company has **Report a problem** in the top bar: what happened, how bad
   ("I cannot do my work" = blocking), and the page it happened on. Blocking reports alert root at
   once (bell and email).
4. Root → **Fix list**: answer every report, set it to *Being fixed*, *Fixed* or *Closed, no
   change*. The reporter sees the answer live in **My reports**.
5. A blocking problem **stops the pilot clock**; once it is fixed, the two weeks start again from
   that day. "Closed, no change" does not restart anything.
6. Every day: read the fix list, the System page and Sentry. Once a week: a short call with each
   pilot company.

## 7. Launch day

Root → Pilot shows the launch checklist; all five must be green:

- [ ] at least two pilot companies passed (14 clean days, and they really sent messages)
- [ ] no open blocking problem
- [ ] a restore drill passed in the last `ALERT_DRILL_DAYS`
- [ ] the last backup was copied off the server
- [ ] no critical alert open

And outside the app:

- [ ] the load test passed on the test server (§5)
- [ ] CI green on the commit being deployed (tests, `check --deploy`, `pip-audit`, translations)
- [ ] docs/SECURITY.md reviewed; `SECURE_HSTS_SECONDS` raised to a year once HTTPS is final
- [ ] the backup key and the field key are stored off the server
- [ ] the uptime monitor and Sentry alerts reach a person who will act on them
- [ ] the pilot companies are told they are now customers (Root → Pilot → **End pilot**)

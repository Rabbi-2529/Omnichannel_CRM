#!/usr/bin/env bash
# Install or update the CRM on an Ubuntu 24.04 server, beside any sites that already run there.
#
#   sudo bash deploy/install_server.sh <domain>        e.g.  sudo bash deploy/install_server.sh crm.example.com
#
# It adds only its own things and changes nothing that belongs to the other sites:
#   user "crm"     code /srv/crm/app (from GitHub), data /srv/crm/data, logs /var/log/crm
#   settings       /etc/crm/crm.env, written once with new secrets (never shown on screen)
#   Redis          its own, on 127.0.0.1:6380 (crm-redis.service); the server's Redis is not touched
#   PostgreSQL     a role "crm" and a database "omnichannel_crm" in the server's PostgreSQL
#   the app        on 127.0.0.1:8100: crm-web, crm-worker, crm-worker-bulk, crm-beat (crm.target)
#   nginx          one site file for <domain> only, tested with "nginx -t" before every reload
#   HTTPS          a Let's Encrypt certificate for <domain>, as soon as the domain points here
#
# Run it again at any time: it updates the code from GitHub, skips what is done, and gets the
# certificate once the domain points to this server. Later updates: sudo crm-update
#
# First run only, if you need other values: CRM_PORT=8100 CRM_REDIS_PORT=6380 CRM_BRANCH=main
# CRM_REPO=<git url> (put them before "bash": sudo CRM_PORT=8200 bash deploy/install_server.sh ...).

set -Eeuo pipefail
cd /

DOMAIN=${1:-}
APP_PORT=${CRM_PORT:-8100}
REDIS_PORT=${CRM_REDIS_PORT:-6380}
REPO=${CRM_REPO:-https://github.com/Rabbi-2529/Omnichannel_CRM.git}
BRANCH=${CRM_BRANCH:-main}

APP=/srv/crm/app
DATA=/srv/crm/data
ENV_FILE=/etc/crm/crm.env
WEBROOT=/var/www/letsencrypt
UNITS="crm-web.service crm-worker.service crm-worker-bulk.service crm-beat.service crm.target"

step() { printf '\n\033[1;34m== %s\033[0m\n' "$*"; }
ok() { printf '   \033[32mok\033[0m   %s\n' "$*"; }
note() { printf '   \033[33mnote\033[0m %s\n' "$*"; }
die() {
    printf '\n\033[1;31mSTOPPED:\033[0m %s\n' "$*" >&2
    exit 1
}
trap 'die "line $LINENO failed: $BASH_COMMAND
         Nothing after it ran. Fix the cause and run the script again."' ERR

# As the crm user, with a clean environment (root's HOME and settings do not leak in).
as_crm() { runuser -u crm -- env -i HOME=/srv/crm PATH=/usr/local/bin:/usr/bin:/bin LANG=C.UTF-8 "$@"; }
manage() {
    as_crm bash -c 'set -a; . /etc/crm/crm.env; set +a; cd /srv/crm/app && exec .venv/bin/python manage.py "$@"' \
        manage "$@"
}
pg() { runuser -u postgres -- psql -X -q -v ON_ERROR_STOP=1 -tA "$@"; }
port_taken() { [[ -n $(ss -ltnH "sport = :$1") ]]; }

# ------------------------------------------------------------------------------------------------
step "Checks (nothing is changed yet)"

[[ $EUID -eq 0 ]] || die "run it with sudo:  sudo bash $0 <domain>"
[[ $DOMAIN =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$ ]] ||
    die "give the site's domain, for example:  sudo bash $0 crm.example.com"
SITE=/etc/nginx/sites-available/crm-$DOMAIN.conf
SITE_LINK=/etc/nginx/sites-enabled/crm-$DOMAIN.conf
CERT=/etc/letsencrypt/live/$DOMAIN/fullchain.pem

. /etc/os-release
[[ ${VERSION_ID:-} == 24.04 ]] || note "made for Ubuntu 24.04; this is ${PRETTY_NAME:-another system}"

# Missing programs: apt lists what it would install and asks before it does anything.
need=()
for pair in nginx:nginx psql:postgresql-16 pg_dump:postgresql-client-16 redis-server:redis-server \
    redis-cli:redis-tools certbot:certbot git:git python3.12:python3.12 curl:curl; do
    command -v "${pair%%:*}" >/dev/null || need+=("${pair#*:}")
done
venv_test=$(mktemp -d)
python3.12 -m venv "$venv_test/v" >/dev/null 2>&1 || need+=(python3.12-venv)
rm -rf "$venv_test"
if ((${#need[@]})); then
    note "to install: ${need[*]} (apt asks before it changes anything; on a server with other"
    note "Python apps it may also update python3.12 itself, a normal security update)"
    apt-get update -q
    apt-get install --no-install-recommends "${need[@]}"
fi

# Ports and names from the first run stay the same on every later run.
if [[ -f $ENV_FILE ]]; then
    APP_PORT=$(sed -n 's/^WEB_BIND=127\.0\.0\.1:\([0-9]*\).*/\1/p' "$ENV_FILE")
    REDIS_PORT=$(sed -n 's|^REDIS_URL=redis://127\.0\.0\.1:\([0-9]*\)/.*|\1|p' "$ENV_FILE")
    [[ -n $APP_PORT && -n $REDIS_PORT ]] || die "$ENV_FILE has no WEB_BIND or REDIS_URL on 127.0.0.1"
else
    port_taken "$APP_PORT" && die "port $APP_PORT is already used; run again with CRM_PORT=<a free port>"
    port_taken "$REDIS_PORT" && die "port $REDIS_PORT is already used; run again with CRM_REDIS_PORT=<a free port>"
    [[ -n $(pg -c "SELECT 1 FROM pg_roles WHERE rolname = 'crm'") ]] &&
        die "PostgreSQL already has a role named crm that this script did not make"
    [[ -n $(pg -c "SELECT 1 FROM pg_database WHERE datname = 'omnichannel_crm'") ]] &&
        die "PostgreSQL already has a database named omnichannel_crm that this script did not make"
fi

NGINX_ALL=$(nginx -T 2>/dev/null) || die "nginx -t already fails before any change; fix nginx first"
grep -q 'include /etc/nginx/sites-enabled/\*' <<<"$NGINX_ALL" ||
    die "nginx does not read /etc/nginx/sites-enabled/; add the CRM's site by hand (deploy/nginx/crm.conf)"
if [[ ! -f $SITE ]] && grep -Eq "server_name[^;]*[[:space:]]${DOMAIN//./\\.}([[:space:];]|$)" <<<"$NGINX_ALL"; then
    die "nginx already has a site for $DOMAIN"
fi
NGINX_USER=$(awk '$1 == "user" { sub(/;$/, "", $2); print $2; exit }' <<<"$NGINX_ALL")
NGINX_GROUP=$(id -gn "${NGINX_USER:-www-data}")
ok "app port $APP_PORT, Redis port $REDIS_PORT, nginx runs as ${NGINX_USER:-www-data}"

# ------------------------------------------------------------------------------------------------
step "User and folders"

id crm >/dev/null 2>&1 || useradd --system --home-dir /srv/crm --no-create-home --shell /usr/sbin/nologin crm
install -d -o crm -g crm -m 755 /srv/crm "$DATA" "$DATA/media"
# nginx sends private files itself (X-Accel-Redirect after the app checks who asks), so its group
# may read them; nobody else can.
install -d -o crm -g "$NGINX_GROUP" -m 2750 "$DATA/private_media"
install -d -o crm -g crm -m 750 "$DATA/backups" /var/log/crm
install -d -o root -g crm -m 750 /etc/crm
install -d -m 755 "$WEBROOT"
ok "user crm, $DATA, /var/log/crm, /etc/crm"

# ------------------------------------------------------------------------------------------------
step "Code from GitHub ($BRANCH)"

if [[ -d $APP/.git ]]; then
    as_crm git -C "$APP" pull --ff-only origin "$BRANCH"
else
    as_crm git clone --branch "$BRANCH" "$REPO" "$APP"
fi
ok "$(as_crm git -C "$APP" log -1 --format='%h %s')"
[[ -x $APP/.venv/bin/python ]] || as_crm python3.12 -m venv "$APP/.venv"
as_crm "$APP/.venv/bin/pip" install --quiet --upgrade pip
as_crm "$APP/.venv/bin/pip" install --quiet -r "$APP/requirements/prod.txt"
ok "Python packages"

# ------------------------------------------------------------------------------------------------
step "Settings ($ENV_FILE)"

if [[ -f $ENV_FILE ]]; then
    ok "kept as they are (written on the first run)"
else
    # Secrets are made here and go straight into the file: never on screen, never on a command line.
    (umask 077 && python3 - "$APP/deploy/crm.env.example" "$ENV_FILE.new" "$DOMAIN" "$APP_PORT" "$REDIS_PORT") <<'PY'
import base64, os, re, secrets, sys

template, target, domain, app_port, redis_port = sys.argv[1:]
key = lambda: base64.urlsafe_b64encode(os.urandom(32)).decode()  # Fernet / backup key format
values = {
    "SECRET_KEY": secrets.token_urlsafe(64),
    "FIELD_ENCRYPTION_KEY": key(),
    "BACKUP_ENCRYPTION_KEY": key(),
    "DATABASE_URL": f"postgres://crm:{secrets.token_hex(24)}@127.0.0.1:5432/omnichannel_crm",
    "REDIS_URL": f"redis://127.0.0.1:{redis_port}/0",
    # A shared PostgreSQL: 4 web workers x 5 + the workers stays near 30 connections.
    "DB_POOL_MAX": "5",
    "WORKER_LIVE_CONCURRENCY": "4",
}
later = {"EMAIL_URL", "BACKUP_UPLOAD_COMMAND", "BACKUP_PRUNE_COMMAND"}  # off until you set them
lines = []
for line in open(template, encoding="utf-8").read().replace("crm.example.com", domain).splitlines():
    name = line.split("=", 1)[0]
    if name in values:
        line = f"{name}={values.pop(name)}"
    elif name in later:
        line = "# " + line
    lines.append(line)
if values:
    sys.exit(f"deploy/crm.env.example has no line for {', '.join(values)}")
lines += [
    "",
    "# --- This server (deploy/install_server.sh) -------------------------------------------------",
    "# The app's own port. Only nginx on this machine talks to it.",
    f"WEB_BIND=127.0.0.1:{app_port}",
]
left = [line for line in lines if re.match(r"[A-Z_]+=.*<[^@>]*>", line)]
if left:
    sys.exit("still to fill in: " + ", ".join(line.split("=")[0] for line in left))
with open(target, "w", encoding="utf-8") as f:
    f.write("\n".join(lines) + "\n")
PY
    chown root:crm "$ENV_FILE.new"
    chmod 640 "$ENV_FILE.new"
    mv "$ENV_FILE.new" "$ENV_FILE"
    ok "written with new secrets; email and off-site backup copies stay off until you set them"
fi

# ------------------------------------------------------------------------------------------------
step "Redis for the CRM (127.0.0.1:$REDIS_PORT)"

if [[ ! -f /etc/crm/redis.conf ]]; then
    install -o root -g crm -m 640 /dev/null /etc/crm/redis.conf
    cat >/etc/crm/redis.conf <<EOF
# The CRM's own Redis: cache, Celery queues, the WebSocket layer. The server's other Redis is separate.
bind 127.0.0.1 -::1
port $REDIS_PORT
protected-mode yes
supervised systemd
daemonize no
logfile ""
dir /var/lib/crm-redis
appendonly yes
save 900 1 300 10 60 10000
# It holds the Celery queues: never evict keys, that would silently drop queued messages.
maxmemory 4gb
maxmemory-policy noeviction
EOF
fi
cat >/etc/systemd/system/crm-redis.service <<'EOF'
[Unit]
Description=CRM Redis (its own instance; config /etc/crm/redis.conf)
After=network.target

[Service]
Type=notify
User=crm
Group=crm
ExecStart=/usr/bin/redis-server /etc/crm/redis.conf
Restart=always
StateDirectory=crm-redis
StateDirectoryMode=0750
LimitNOFILE=65535
TimeoutStopSec=60
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable --now --quiet crm-redis.service
for _ in $(seq 30); do
    [[ $(redis-cli -p "$REDIS_PORT" ping 2>/dev/null) == PONG ]] && break
    sleep 0.5
done
[[ $(redis-cli -p "$REDIS_PORT" ping 2>/dev/null) == PONG ]] ||
    die "the CRM's Redis did not start; see:  journalctl -u crm-redis -n 50"
ok "crm-redis.service"

# ------------------------------------------------------------------------------------------------
step "Database (role crm, database omnichannel_crm)"

DB_PASS=$(sed -n 's|^DATABASE_URL=postgres://crm:\([^@]*\)@127\.0\.0\.1:5432/omnichannel_crm$|\1|p' "$ENV_FILE")
[[ -n $DB_PASS ]] || die "DATABASE_URL in $ENV_FILE is not postgres://crm:...@127.0.0.1:5432/omnichannel_crm"
if [[ -z $(pg -c "SELECT 1 FROM pg_roles WHERE rolname = 'crm'") ]]; then
    # CREATEDB: the monthly restore drill restores into a scratch database and drops it again.
    pg <<<"CREATE ROLE crm LOGIN CREATEDB PASSWORD '$DB_PASS';"
fi
[[ -n $(pg -c "SELECT 1 FROM pg_database WHERE datname = 'omnichannel_crm'") ]] ||
    runuser -u postgres -- createdb -O crm omnichannel_crm
PGPASSWORD=$DB_PASS psql -X -h 127.0.0.1 -U crm -d omnichannel_crm -tAc "SELECT 1" >/dev/null ||
    die "cannot log in to PostgreSQL as crm on 127.0.0.1 (pg_hba.conf needs a host line with scram-sha-256)"
ok "PostgreSQL connections in use now: $(pg -c "SELECT count(*) FROM pg_stat_activity") of $(pg -c "SHOW max_connections") (the CRM adds about 30)"

# ------------------------------------------------------------------------------------------------
step "Django: database tables, static files, deploy check"

manage migrate --noinput
manage collectstatic --noinput -v 0
manage check --deploy
ok "ready"

# ------------------------------------------------------------------------------------------------
step "Services (crm.target)"

for unit in $UNITS; do
    sed 's/redis-server\.service/crm-redis.service/g' "$APP/deploy/systemd/$unit" >"/etc/systemd/system/$unit"
done
systemctl daemon-reload
systemctl enable --quiet crm.target
if systemctl is-active --quiet crm-web.service; then
    systemctl restart crm.target
else
    systemctl start crm.target
fi
health=
for _ in $(seq 75); do # the first heartbeat of the workers comes within a minute or so
    health=$(curl -s -m 3 -H "Host: $DOMAIN" -H "X-Forwarded-Proto: https" "http://127.0.0.1:$APP_PORT/health/" || true)
    [[ $health == *'"workers": "ok"'* ]] && break
    sleep 2
done
printf '   /health/ answers: %s\n' "${health:-nothing}"
[[ $health == *'"status": "ok"'* ]] || die "the app does not answer; see:  journalctl -u crm-web -u crm-worker -n 80"
# Do they all stay up? systemd restarts a service that stops, and counts it. Only new restarts matter: a
# service that kept stopping before this update still has its old count.
restarts() { systemctl show -p NRestarts --value "$1.service"; }
declare -A before
for unit in crm-web crm-worker crm-worker-bulk crm-beat; do before[$unit]=$(restarts "$unit"); done
sleep 15
for unit in crm-web crm-worker crm-worker-bulk crm-beat; do
    state=$(systemctl is-active "$unit.service" || true)
    [[ $state == active && $(restarts "$unit") == "${before[$unit]}" ]] ||
        die "$unit does not stay up (now: $state); see:  journalctl -u $unit -n 50"
done
[[ $health == *'"workers": "ok"'* ]] ||
    die "the workers run but do not report in; see:  journalctl -u crm-beat -u crm-worker -n 80"
ok "crm-web, crm-worker, crm-worker-bulk, crm-beat: running, and the workers report in"

# ------------------------------------------------------------------------------------------------
step "nginx and HTTPS for $DOMAIN"

# Put the CRM's site file in place, or take it back out if nginx does not accept it: the other
# sites keep running on the configuration they had.
put_site() {
    local before
    before=$(mktemp)
    if [[ -f $SITE ]]; then cp "$SITE" "$before"; else rm -f "$before"; fi
    printf '%s\n' "$1" >"$SITE"
    ln -sf "$SITE" "$SITE_LINK"
    local test_output
    if ! test_output=$(nginx -t 2>&1); then
        if [[ -f $before ]]; then mv "$before" "$SITE"; else rm -f "$SITE" "$SITE_LINK"; fi
        printf '%s\n' "$test_output" >&2
        die "nginx did not accept the CRM's site, so it was taken back out; the other sites were not changed"
    fi
    rm -f "$before"
    systemctl reload nginx
}

if [[ ! -f $CERT ]]; then
    put_site "# The CRM at $DOMAIN until its certificate exists (deploy/install_server.sh): only the
# Let's Encrypt check is answered. The script replaces this file once the certificate is there.
server {
    listen 80;
    server_name $DOMAIN;
    location /.well-known/acme-challenge/ { root $WEBROOT; }
    location / { return 503; }
}"
    # Does the domain reach this nginx? The same test Let's Encrypt makes, done first.
    probe=crm-probe-$(python3 -c 'import secrets; print(secrets.token_hex(8))')
    install -d -m 755 "$WEBROOT/.well-known/acme-challenge"
    echo "$probe" >"$WEBROOT/.well-known/acme-challenge/$probe"
    seen=$(curl -s -m 10 "http://$DOMAIN/.well-known/acme-challenge/$probe" || true)
    rm -f "$WEBROOT/.well-known/acme-challenge/$probe"
    if [[ $seen == "$probe" ]]; then
        certbot certonly --webroot -w "$WEBROOT" -d "$DOMAIN" --non-interactive --keep-until-expiring \
            --deploy-hook "systemctl reload nginx"
    else
        points_to=$(getent ahostsv4 "$DOMAIN" | awk 'NR == 1 { print $1 }' || true)
        note "$DOMAIN does not reach this server yet (it points to ${points_to:-nowhere})."
        note "Point its DNS A record to this server, wait a few minutes, and run the script again."
    fi
fi

if [[ -f $CERT ]]; then
    # The ready-made site, for this server: this domain and port, no IPv6 or HTTP/2 switched on for
    # the other sites (both are set per address, so they would change those too), and a variable
    # name that cannot meet one of theirs.
    put_site "$(sed -e "s/crm\.example\.com/$DOMAIN/g" \
        -e "s/127\.0\.0\.1:8000/127.0.0.1:$APP_PORT/" \
        -e '/listen \[::\]/d' -e 's/ ssl http2;/ ssl;/' \
        -e 's/\$connection_upgrade/$crm_connection_upgrade/g' \
        "$APP/deploy/nginx/crm.conf")"
    # The whole way in (certificate, nginx, the app), asked on this machine so old DNS cannot mislead.
    # nginx needs a moment to switch to the new file, so ask more than once.
    https=
    for _ in $(seq 10); do
        https=$(curl -s -o /dev/null -w '%{http_code}' -m 10 --resolve "$DOMAIN:443:127.0.0.1" \
            "https://$DOMAIN/health/" || true)
        [[ $https == 200 ]] && break
        sleep 1
    done
    [[ $https == 200 ]] ||
        die "https://$DOMAIN/health/ answers $https through nginx instead of 200; see:  tail /var/log/nginx/error.log"
    ok "https://$DOMAIN answers through nginx with its certificate"
    if [[ $(curl -s -o /dev/null -w '%{http_code}' -m 10 "https://$DOMAIN/health/" || true) != 200 ]]; then
        points_to=$(getent ahostsv4 "$DOMAIN" | awk 'NR == 1 { print $1 }' || true)
        note "but not yet by its DNS name: this server still finds $DOMAIN at ${points_to:-no address}"
    fi
fi

# ------------------------------------------------------------------------------------------------
step "Helper commands"

cat >/usr/local/sbin/crm-manage <<'EOF'
#!/usr/bin/env bash
# A CRM management command, run as the crm user with /etc/crm/crm.env:  sudo crm-manage <command> ...
set -euo pipefail
[[ $EUID -eq 0 ]] || exec sudo "$0" "$@"
cd /
exec runuser -u crm -- env -i HOME=/srv/crm PATH=/usr/local/bin:/usr/bin:/bin LANG=C.UTF-8 \
    bash -c 'set -a; . /etc/crm/crm.env; set +a; cd /srv/crm/app && exec .venv/bin/python manage.py "$@"' \
    crm-manage "$@"
EOF
cat >/usr/local/sbin/crm-update <<EOF
#!/usr/bin/env bash
# Update the CRM from GitHub, migrate and restart it:  sudo crm-update
set -euo pipefail
[[ \$EUID -eq 0 ]] || exec sudo "\$0" "\$@"
cd /
runuser -u crm -- env -i HOME=/srv/crm PATH=/usr/bin:/bin git -C $APP pull --ff-only origin $BRANCH
exec bash $APP/deploy/install_server.sh $DOMAIN
EOF
chmod 755 /usr/local/sbin/crm-manage /usr/local/sbin/crm-update
ok "sudo crm-manage <command>    sudo crm-update"

# ------------------------------------------------------------------------------------------------
step "Done"

cat <<EOF
   Site       https://$DOMAIN
   Inside     app 127.0.0.1:$APP_PORT, Redis 127.0.0.1:$REDIS_PORT, database omnichannel_crm
   Status     systemctl status crm.target         Logs   journalctl -u crm-web -u crm-worker -f
EOF
cat <<EOF

   If not done yet:
   1. Make your root user (it asks for the password):
        sudo crm-manage create_root_user --email you@company.com --name "Your Name"
   2. Copy the two encryption keys to a password manager, away from this server. Without them
      the saved channel tokens and every backup are lost. Never paste them into a chat or email:
        sudo grep -E '^(FIELD|BACKUP)_ENCRYPTION_KEY=' $ENV_FILE
   3. The CRM sends no email until you set EMAIL_URL in $ENV_FILE
      (then: sudo systemctl restart crm.target).
EOF

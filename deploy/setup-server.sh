#!/usr/bin/env bash
# One-time setup of Crochet PDF Studio on a fresh Ubuntu server (Oracle Cloud
# "Always Free" Ampere A1, Ubuntu 22.04 or 24.04).
#
#   1. copy the app folder to the server as  ~/crochet-app
#   2. run:   bash ~/crochet-app/deploy/setup-server.sh
#
# Afterwards the website runs at  https://<server-ip-with-dashes>.sslip.io
# (free https address, no domain needed) or at your own domain if you pass it:
#   DOMAIN=patterns.example.com bash ~/crochet-app/deploy/setup-server.sh
set -euo pipefail

APP="$HOME/crochet-app"
DATA="$HOME/crochet-data"
PORT=8080
cd "$APP"

echo "== 1/7  System packages"
sudo apt-get update -y
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y python3-venv python3-dev build-essential \
  debian-keyring debian-archive-keyring apt-transport-https curl gnupg iptables-persistent

echo "== 2/7  Caddy (gives the website a free https certificate)"
if ! command -v caddy >/dev/null; then
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | sudo gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' | sudo tee /etc/apt/sources.list.d/caddy-stable.list >/dev/null
  sudo apt-get update -y && sudo apt-get install -y caddy
fi

echo "== 3/7  Python packages (this takes 5-10 minutes)"
python3 -m venv venv
venv/bin/pip install -q --upgrade pip wheel
venv/bin/pip install -q torch --index-url https://download.pytorch.org/whl/cpu || true
venv/bin/pip install -q -r requirements.txt

echo "== 4/7  Free translation language packs (about 1 GB)"
mkdir -p "$DATA"
CROCHET_DATA="$DATA" venv/bin/python server.py install-free-langs

echo "== 5/7  Password"
NEWPW=""
if ! CROCHET_DATA="$DATA" venv/bin/python server.py has-password; then
  # a first password is made up here; change it later in Settings
  NEWPW="${CROCHET_NEW_PASSWORD:-$(venv/bin/python -c 'import secrets;print(secrets.token_urlsafe(9))')}"
  CROCHET_DATA="$DATA" CROCHET_NEW_PASSWORD="$NEWPW" venv/bin/python server.py set-password
fi

echo "== 6/7  Start the website and keep it running (also after a restart)"
sudo tee /etc/systemd/system/crochet.service >/dev/null <<UNIT
[Unit]
Description=Crochet PDF Studio
After=network-online.target

[Service]
User=$USER
WorkingDirectory=$APP
Environment=CROCHET_DATA=$DATA
Environment=CROCHET_HTTPS=1
ExecStart=$APP/venv/bin/python server.py run --host 127.0.0.1 --port $PORT
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT
sudo systemctl daemon-reload
sudo systemctl enable --now crochet
sudo systemctl restart crochet

echo "== 7/7  https address + firewall"
if [ -z "${DOMAIN:-}" ]; then
  IP=$(curl -4 -s https://ifconfig.me || curl -4 -s https://api.ipify.org)
  DOMAIN="${IP//./-}.sslip.io"
fi
sudo tee /etc/caddy/Caddyfile >/dev/null <<CADDY
$DOMAIN {
	encode gzip
	request_body {
		max_size 300MB
	}
	reverse_proxy 127.0.0.1:$PORT {
		transport http {
			read_timeout 10m
		}
	}
}
CADDY
# Oracle's Ubuntu images block everything except ssh inside the server too
for p in 80 443; do
  sudo iptables -C INPUT -p tcp --dport $p -j ACCEPT 2>/dev/null || sudo iptables -I INPUT 1 -p tcp --dport $p -j ACCEPT
done
sudo netfilter-persistent save || true
sudo systemctl restart caddy

echo
echo "================================================================"
echo " Done.  Open:  https://$DOMAIN"
[ -n "$NEWPW" ] && echo " First password:  $NEWPW   (change it in Translator > Settings)"
echo " (If it does not open: in the Oracle website, add ingress rules for"
echo "  TCP ports 80 and 443 in the subnet's Security List.)"
echo "================================================================"

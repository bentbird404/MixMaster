#!/bin/sh
# One-time setup, run from DEPLOY_DIR (the folder with compose.yaml and .env):
#   sh src/deploy/install.sh
# - creates ./control with the right owner
# - creates control/vpn.env if missing (asks for provider + WireGuard key)
# - installs the systemd units that let the Settings page restart the containers
set -eu
DIR=$(pwd)
[ -f compose.yaml ] && [ -f .env ] || { echo "Run this from the folder with compose.yaml and .env"; exit 1; }
. ./.env
USER_NAME=$(id -un)
mkdir -p control
chown "${PUID:-1000}:${PGID:-1000}" control 2>/dev/null || sudo chown "${PUID:-1000}:${PGID:-1000}" control
chmod 770 control

if [ ! -f control/vpn.env ]; then
  printf "VPN provider as gluetun names it (e.g. nordvpn, mullvad, protonvpn) [nordvpn]: "; read -r PROV; PROV=${PROV:-nordvpn}
  printf "WireGuard private key (leave empty to fill in later from the Settings page): "; stty -echo 2>/dev/null || true; read -r KEY; stty echo 2>/dev/null || true; echo
  umask 077
  { echo "VPN_SERVICE_PROVIDER=$PROV"; echo "VPN_TYPE=wireguard"; echo "WIREGUARD_PRIVATE_KEY=$KEY"; echo "SERVER_COUNTRIES=United Kingdom"; } > control/vpn.env
  chown "${PUID:-1000}:${PGID:-1000}" control/vpn.env 2>/dev/null || sudo chown "${PUID:-1000}:${PGID:-1000}" control/vpn.env
  echo "Wrote control/vpn.env"
fi

for u in mixmaster-apply.path mixmaster-apply.service; do
  sed -e "s|__DEPLOY_DIR__|$DIR|g" -e "s|__USER__|$USER_NAME|g" "src/deploy/$u" | sudo tee "/etc/systemd/system/$u" >/dev/null
done
sudo systemctl daemon-reload
sudo systemctl enable --now mixmaster-apply.path
touch control/.helper-installed
echo "Done. $USER_NAME must be in the docker group (check with: id)."
echo "Start or update with: docker compose up -d --build"

# Mixmaster

Turn a BBC Sounds mix into a tagged album: the whole mix (untouched audio, art, cue sheet)
and/or one tagged file per track.

- Give it a BBC Sounds episode link or a saved episode page.
- Check and edit the album tags and the tracklist (add, reorder, fix times), with a
  preview player to hear where each track starts.
- Download the audio from BBC (320k AAC, no re-encode) or upload your own.
- Output: **Raw** (m4a + cover.jpg + .cue), **Split** (mp3 320k or m4a per track), or **Both**.

BBC Sounds streams are UK only, so the app runs inside a [gluetun](https://github.com/qdm12/gluetun)
VPN container's network with a UK exit.

## Requirements
- Linux server with Docker and the Compose plugin (v2.24+)
- A VPN account gluetun supports (WireGuard is easiest)
- Your user in the `docker` group, and sudo for the one-time install

## Install
```sh
mkdir -p ~/mixmaster && cd ~/mixmaster
git clone https://github.com/<you>/MixMaster.git src
cp src/compose.yaml .
cp src/.env.example .env && chmod 600 .env
nano .env                      # HOST_IP, LAN_SUBNET, MIXES_DIR, PUID/PGID, TZ, GLUETUN_API_KEY
sh src/deploy/install.sh       # control folder, VPN key, restart helper (systemd)
docker compose up -d --build
```
Open `http://<HOST_IP>:<WEB_PORT>` (default port 8095).

## Update
```sh
cd ~/mixmaster && git -C src pull && docker compose up -d --build
```
Compare `src/compose.yaml` and `src/.env.example` with your copies when they change.

## How the pieces fit
- `compose.yaml`: gluetun publishes the web UI on `HOST_IP` only (never `0.0.0.0`; Docker
  ports bypass UFW). `FIREWALL_OUTBOUND_SUBNETS=LAN_SUBNET` lets replies reach your LAN.
- The app runs as `PUID:PGID`, read-only, with no capabilities. It writes only to
  `MIXES_DIR` (mounted at `/data/mixes`) and `./control`.
- **VPN settings from the UI:** Settings writes `control/vpn.env` (provider, key, countries)
  and creates `control/restart`. The `mixmaster-apply.path` systemd unit sees that file and
  runs `docker compose up -d --force-recreate`, logging to `control/apply.log`. The app never
  gets the Docker socket.
- Settings also shows VPN status and can switch servers through gluetun's control API
  (`GLUETUN_API_KEY`).
- Jobs (edits, downloaded audio) persist in `MIXES_DIR/.work/<id>/`; app settings in
  `MIXES_DIR/.mixmaster/settings.json`.

## Security
The app has no login. Keep it on your LAN; anyone who can open it can change the VPN key and
restart the containers. If you expose it, put authentication in a reverse proxy in front.
`.env` and `control/` hold secrets: keep them out of git (see `.gitignore`).

## Development
`pip install -r requirements.txt`, then `MIXMASTER_DATA=./data MIXMASTER_CONTROL=./control python app.py`.
Needs ffmpeg. Built with Flask, ffmpeg and mutagen.

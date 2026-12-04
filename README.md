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
nano .env                      # HOST_IP, LAN_SUBNET, MIXES_DIR, PUID/PGID, TZ, GLUETUN_API_KEY, admin login, email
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

## Logins
- **Admin** (`MIXMASTER_ADMIN_USER` / `MIXMASTER_ADMIN_PASSWORD` in `.env`) can do everything.
  The first login sets up an authenticator app (scan a QR code); every login after that asks
  for a 6-digit code. Change the password on the **Account** page (click your name); forgot it?
  Change `MIXMASTER_ADMIN_PASSWORD` in `.env` and restart, and that one takes over. Lost the phone? Delete `MIXES_DIR/.mixmaster/admin_totp.json` and log in
  again to set it up afresh.
- **Users** can only list finished mixes, listen to them, download their zip, and request
  episodes. They sign up at `/signup`, confirm their email, and then the admin approves them
  on the **Users** page (the admin gets an email). The admin can also add users directly, turn
  them off, reset passwords and remove them. Users change their own password on the Account page. `MIXMASTER_SIGNUP=off` hides signup.
- **Requests:** users pick an episode from the latest list (or paste a link). The admin is
  emailed, approves or declines on the home page, and approved episodes are queued and split.
  The user gets an email with a link when it's ready.
- **Auto-download** (Settings): choose shows; every day at 05:00 (or the time you set, in `TZ`)
  new episodes of those shows are queued and split, and the admin gets an email.
- Login attempts are limited to 5 per 15 minutes per IP and per account. Passwords are stored
  hashed (`MIXES_DIR/.mixmaster/users.json`). Every change needs a CSRF token.

## Email
Set the `SMTP_*` values and `MIXMASTER_ADMIN_EMAIL` in `.env`. The app's traffic goes out
through the VPN, so use port 587 or 465 (many VPNs block port 25). iCloud Mail and Gmail both
work with an app-specific password; see the comments in `.env.example`. Without email, signups
can't be confirmed; the admin can still add users on the Users page.

## Internet access (reverse proxy)
Put an HTTPS reverse proxy on the server in front of the app, e.g. Caddy, with the router
forwarding 443 to the server and a DNS record for your subdomain (Cloudflare-proxied works):
```
mixes.example.com {
    reverse_proxy HOST_IP:WEB_PORT
}
```
Use `HOST_IP` (the app listens on the LAN IP, not `localhost`), then `sudo systemctl reload caddy`.
In `.env` set `MIXMASTER_PUBLIC_URL=https://mixes.example.com`, `MIXMASTER_TRUST_PROXY=1`,
a strong `MIXMASTER_ADMIN_PASSWORD` and the email settings, then `docker compose up -d`.
Open the https address and log in as admin to set up the authenticator.

`MIXMASTER_SECURE_COOKIES=1` keeps the login cookie to https only; then also use the https
address at home instead of `http://HOST_IP:WEB_PORT`.

## Security
Keep `.env` and `control/` out of git (see `.gitignore`); they hold secrets. Only the admin
can see Settings, the VPN key and the Users page. `MIXMASTER_AUTH=off` turns logins off: use
it for local development only, never on a server people can reach.

## Development
`pip install -r requirements.txt`, then `MIXMASTER_AUTH=off MIXMASTER_DATA=./data MIXMASTER_CONTROL=./control python app.py`.
Needs ffmpeg. Built with Flask, ffmpeg and mutagen.

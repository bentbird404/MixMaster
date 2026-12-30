# Mixmaster

A small self-hosted web app that turns BBC Sounds mixes into tagged albums, and shares them
with friends.

For each episode it reads the BBC Sounds page and builds a cue sheet from the tracklist and
timestamps. It downloads the album art and the 320k AAC audio, then splits the mix into one
tagged file per track with the art embedded. You can check and fix everything before it's
split. Friends can log in to listen, download finished mixes and ask for episodes.

BBC Sounds streams only play in the UK, so the app runs inside a
[gluetun](https://github.com/qdm12/gluetun) VPN container with a UK exit.

## What it does

**Home page (admin)**
- **Episodes**: one list of everything, newest first: mixes in the library and the latest
  episodes on BBC Sounds (default category: Dance & Electronica). Each row says where it is:
  *Split*, *Stream* (on BBC, not downloaded), *Requested*, *Queued*/*Downloading*, *Hidden*,
  with expiry badges. Episodes BBC no longer offers drop off the list unless they're here.
  - Tabs **All · Split · Stream · Requested**, plus **★ Favs** (your favourite shows, marked ★
    after the name) and **👀 Liked** (mixes anyone liked). Search, sort (newest, recently split,
    expiring soonest) and a show dropdown.
  - On a wide screen, tick rows (or **Select all N shown**) and **Approve**, **Decline**,
    **Hide**/**Unhide** (users can't see or request hidden ones) or **Queue** them. So: pick
    *Requested*, select all, Approve; or pick a show, select all, Queue. With *Auto process* on,
    they're downloaded and split without stopping.
  - On a phone the list is simpler: **All · Liked · Favs**, a show dropdown and search, with
    one-tap buttons on each row (queue, approve). Checkboxes for hiding and queueing are on the
    show pages.
  - **▶ on a Stream row plays it straight from BBC**: the server fetches BBC's stream over the
    VPN and passes it on as it plays (stream.py). Nothing is saved; seeking restarts the stream
    at that point. At most 6 play at once; a paused stream lets go after 30 seconds.
- **Show picker**: shows listed in Settings → Show picker are in the Episodes show dropdown
  (for you and for users). Picking one lists all of that show's available episodes, which
  helps with shows that put out several at once. A show's page is only read from BBC when
  someone picks it (or it's one of your favourites), then cached for an hour.
- A banner shows when users are waiting for approval.

**Maintenance page (admin)**: a count on its tab says how many downloads failed or old mixes couldn't be added.
- **Queue**: downloads run one at a time, even with the page closed. **Start queue**
  retries anything that failed and restarts the queue if it ever stops.
- **Add unlisted**: paste a BBC Sounds episode link, or upload a saved episode page, for
  episodes that aren't in the list.
- **Old mixes**: what's in the drop folder, and imported mixes that need finishing (see below).

**Editing an episode**
- Album tags (artist, album, year, genre, comment) and the tracklist: add, remove,
  reorder and retime tracks, with a preview player to hear where each track starts.
- Tracks BBC gives no start time (or the same time as the track before) are spaced evenly up to
  the next known start, or the end of the mix. They're marked **est.** in Advanced mode.
- Audio: downloaded from BBC (320k AAC, no re-encode), or upload your own mp3/m4a.
- Output: **Raw** (m4a + cover.jpg + .cue), **Split** (mp3 320k or m4a per track), or **Both**.
- Naming: album `Show (YYYY-MM-DD)`, album artist = the guest, plus an Intro track at 00:00.

**Listen page**: a player with the tracklist that follows playback, jump to any track, and
a download button. On a phone the player stays put while the tracks scroll.

**Standard users** see only finished mixes and can:
- listen to and download split mixes in **Episodes**, stream episodes that aren't
  downloaded yet, and filter by favourite shows or liked mixes. The listen page shows
  *Original* (as broadcast) or *Modified* (edited by the admin).
- request episodes with the ⊕ button on a *Stream* row, or by pasting a BBC Sounds link.
  They're emailed when it's ready. Requests nobody acts on drop off after 30 days, or
  sooner if BBC stops offering the episode.

**Auto-download** (Settings): choose shows (from the show picker, the latest list, or by
name) and how often to check: once a day, or every 2 to 12 hours from a start time (in
`TZ`). New episodes of those shows are queued and split, 2 minutes apart, and the admin gets
an email.

**Adding old mixes** (importer.py): copy mixes you already have into `MIXES_DIR/import`. Each
folder, or loose audio file with its sidecar files under the same name, is one mix. It's added a
minute after its files stop changing.
- `import/<Show>/<mix>`: a folder of mixes is a show or series, and its mixes are the episodes.
  Mixes outside a show folder go to a show named in the file or folder name, else to *Mix CDs*.
- Dated mixes are named `Show (YYYY-MM-DD)` like BBC ones; undated ones keep their title.
- With a `.cue`, or a text tracklist (`.txt`, `.nfo`, `.rtf`) with a time on every track: split
  straight away. Without times, or if something's unclear, it waits under **Old mixes** on the
  Maintenance page: press ⏱ on each track as it starts and the untimed ones around it even out, then Go.
- Already split: the tracks are joined for playback, and the split files are used as they are.
- mp3 and AAC aren't re-encoded; other formats become 320k mp3. The cover is an image in the
  folder, or the one embedded in the audio.
- Originals are moved to `import/imported`, unchanged. Delete them when you're happy.
- Imported mixes aren't posted to Telegram.
- **Essential Mixes with no tracklist or no times** are looked up on
  [CueNation](https://cuenation.com/?page=cues&folder=essentialmix) by date and artist (cuenation.py):
  its list once a week, and one page per mix. Times you already have never change. They stay under
  *To finish* so you can check they line up, with a button to split all of them at once.
- **Mixes with no artwork** get some (artwork.py): mix CDs their cover, from MusicBrainz's Cover Art
  Archive or iTunes, and episodes with a date, such as Essential Mixes, a photo of the artist from
  Deezer. Files already split are updated. If it's the wrong picture, remove it on the mix's
  page, or copy a better one from the web and paste it there.
- **Your own covers** for dated mixes go in `import/Covers`, named after the date and artist, such as
  `2016-12-03 DJ Zinc.jpg`. They stay there, are used for mixes you add later too, and replace a picture
  found online, but not one that came with the mix or that you chose.
- **Paste tracklist** in the track editor takes text copied from any page, such as
  1001Tracklists. That site isn't read automatically: it has no public API.

## Requirements
- A Linux server with Docker and the Compose plugin (v2.24+)
- A VPN account gluetun supports, with UK servers (WireGuard is easiest)
- Your user in the `docker` group, and sudo for the one-time install
- An SMTP account for email (optional, but needed for signups)

## Install
```sh
mkdir -p ~/mixmaster && cd ~/mixmaster
git clone https://github.com/<you>/MixMaster.git src
cp src/compose.yaml .
cp src/.env.example .env && chmod 600 .env
nano .env                      # see .env.example: network, folders, admin login, email
sh src/deploy/install.sh       # control folder, VPN key, restart helper (systemd)
docker compose up -d --build
```
Open `http://<HOST_IP>:<WEB_PORT>` (default port 8095) and log in as the admin. The first
login shows a QR code for your authenticator app.

## Update
```sh
cd ~/mixmaster && git -C src pull && docker compose build
docker compose up -d           # restarts the app
```
A restart stops any download or split that's running, so run `up -d` when the queue is
empty (the build can run any time). Compare `src/compose.yaml` and `src/.env.example` with
your copies when they change.

The running commit shows at the foot of every admin page, and Settings → Version says
whether GitHub has newer commits on the branch `src/` is following (checked hourly).

## Logins
- **Admin** (`MIXMASTER_ADMIN_USER` / `MIXMASTER_ADMIN_PASSWORD` in `.env`) can do
  everything, and logs in with a password plus a 6-digit authenticator code. Each code works
  once. Change the password on the **Account** page (click your name).
  - Forgot the password? Change `MIXMASTER_ADMIN_PASSWORD` in `.env` and restart. The new
    one takes over.
  - Lost the phone? Delete `MIXES_DIR/.mixmaster/admin_totp.json` and log in again to set up
    a new authenticator. Remove the old entry from the app.
- **Users** sign up at `/signup` and confirm their email. On the **Users** page:
  - **Approve new users** on: new users wait for you to approve them.
  - **Approve new users** off: confirming their email is enough. Turning it off also lets in
    anyone already waiting.

  New users are **listeners**: their episode requests wait for your approval. Make someone a
  **host** on the Users page and their requests are queued straight away. **Approve
  requests** in Settings turns approval off for everyone.

  Either way you're emailed about each signup. You can also add users yourself, turn them
  off, reset passwords and remove them. Users change their own password on the Account page.
  `MIXMASTER_SIGNUP=off` hides signup.
- Login attempts are limited to 5 per 15 minutes per IP and per account. Passwords are stored
  hashed. Every change needs a CSRF token.

## Email
Set the `SMTP_*` values and `MIXMASTER_ADMIN_EMAIL` in `.env`, then `docker compose up -d`.
- `SMTP_FROM` can be `Name <address>`. With iCloud Mail it must be your iCloud address or an
  address on a custom domain set up in iCloud. Gmail needs an app password.
- The app's traffic goes out through the VPN, so use port 587 or 465 (VPNs often block 25).
- If you send from your own domain, add your mail provider's SPF and DKIM DNS records, or
  Gmail may drop the mail.
- Without email, signups can't be confirmed, but the admin can still add users.

Send a test email (it prints any error):
```sh
docker compose exec mixmaster python -c "import mailer; mailer._send('you@example.com','Mixmaster test','hello')"
```
Every send is logged: see **Settings → Logs** (search "email"), or `docker compose logs mixmaster | grep -i email`.

## Logs
**Settings → Logs** shows what the app has been doing. The user menu narrows it to **All user
activity** or to one person: signing in and out, playing, streaming, downloading, podcast
downloads and requests. Likes and favourites are private, so they are never logged.

## Telegram
Mixmaster can post each newly finished mix (cover, show, presenter, length, tracklist and a
Listen button) to a Telegram group or channel. Create a bot with @BotFather (`/newbot`), add it
to your group (for a channel, as an admin that can post), send a message there, then in
**Settings → Telegram** paste the token, press **Find chats**, pick the chat and **Send test**.
Each episode is posted once; mixes already in the library when you set it up are skipped.
`TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` in `.env` work too. The Listen button needs
`MIXMASTER_PUBLIC_URL` (https).

## Shows and podcast feeds

**Shows** (in the menu) lists every show, and each show has a page with its ready mixes, its other
episodes on BBC Sounds to request, a favourite button, and (for hosts and the admin only) a podcast feed. Subscribe to a show in
Apple Podcasts or Overcast (and so listen in CarPlay): **Open in Apple Podcasts** copies the link and opens
the app's Follow a Show by URL box (via `podcast://`, which fills in http, so paste the copied https link
if it doesn't take); **Overcast** opens Overcast's Add URL. Your listener page has a feed
with every mix, and **Reset my feed links**. Subscribing on a show's page also makes the show one of
your favourites and adds it to auto-download (Settings shows who subscribed), so its new episodes are
downloaded and split as BBC puts them out.

Podcast apps can't log in, so each user's feed links carry a private token
(`DATA/.mixmaster/feeds.json`); they stop working if the user is turned off. Feeds need
`MIXMASTER_PUBLIC_URL` (https) so the links work away from home. Episodes have a chapter per track: the
first time a feed lists a mix, Mixmaster makes a chaptered copy of its audio (`podcast.m4a` in its work
folder, a remux without re-encoding, about the size of the mix) and serves the plain audio until then.

## Internet access (reverse proxy)
Put an HTTPS reverse proxy in front of the app, e.g. Caddy. Your router forwards 443 to the
server, and a DNS record points your subdomain at it (Cloudflare-proxied works):
```
mixes.example.com {
    reverse_proxy HOST_IP:WEB_PORT
}
```
Use `HOST_IP`, because the app listens on the LAN IP, not `localhost`. Then run
`sudo systemctl reload caddy`. In `.env` set:
- `MIXMASTER_PUBLIC_URL=https://mixes.example.com`
- `MIXMASTER_TRUST_PROXY=1`
- a strong `MIXMASTER_ADMIN_PASSWORD`
- the email settings

Then run `docker compose up -d`.

`MIXMASTER_SECURE_COOKIES=1` keeps the login cookie to https only. If you set it, also use
the https address at home.

## How the pieces fit
- `compose.yaml`: gluetun publishes the web UI on `HOST_IP` only. It never uses `0.0.0.0`,
  because Docker ports bypass UFW. `FIREWALL_OUTBOUND_SUBNETS=LAN_SUBNET` lets replies reach
  your LAN.
- The app runs as `PUID:PGID`, read-only, with no capabilities. It writes only to
  `MIXES_DIR` (mounted at `/data/mixes`) and `./control`.
- **VPN settings from the UI:** Settings writes `control/vpn.env` and creates
  `control/restart`. The `mixmaster-apply.path` systemd unit sees that file, runs
  `docker compose up -d --force-recreate` and logs to `control/apply.log`. The app never gets
  the Docker socket. Settings also shows VPN status and can switch servers through gluetun's
  control API (`GLUETUN_API_KEY`).
- Pasted links are checked strictly. Only `bbc.co.uk` / `bbc.com` `/sounds/play/<pid>` links
  or a bare episode id are accepted, and the app only fetches URLs it builds itself from that
  id.
- State lives in `MIXES_DIR`:
  - `.work/<id>/` holds each episode's edits and audio.
  - `.mixmaster/` holds settings, users, requests, the queue, auto-download rules and the
    latest-list cache.

## Troubleshooting
- **"BBC no longer offers this episode"**: it has expired on BBC Sounds. BBC answers with a
  403, the same code it uses for a blocked VPN.
- **"BBC thinks this server is outside the UK"**: check the VPN is connected to a UK
  server: `docker compose exec gluetun wget -qO- https://ipinfo.io/json`.
- **"That code didn't match"** at login: check the authenticator entry matches this server,
  and that the server clock is synced (`timedatectl`).
- **Queue stuck on waiting**: press **Start queue**, and check
  `docker compose logs --tail 60 mixmaster`.

## Security
Keep `.env` and `control/` out of git (see `.gitignore`), because they hold secrets. Only
the admin can see Settings, the VPN key and the Users page. `MIXMASTER_AUTH=off` turns
logins off. Use it for local development only, never on a server people can reach.

## Development
```sh
pip install -r requirements.txt
MIXMASTER_AUTH=off MIXMASTER_DATA=./data MIXMASTER_CONTROL=./control python app.py
```
Needs ffmpeg. Built with Flask, ffmpeg and mutagen.

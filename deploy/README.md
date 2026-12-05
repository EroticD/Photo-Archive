# Operations

Ready-made files for running Photo Archive as a service behind a reverse proxy.

```
deploy/
├── photo-archive.service   systemd unit (uvicorn on 127.0.0.1:8080)
├── Caddyfile           reverse proxy for photos.example.com, automatic TLS
└── nginx.conf          the same for nginx
```

The files are set up the way they run on a small VPS: the project in
`/srv/photo-archive`, the service as the system user `photo-archive`, the domain
`photos.example.com`. If you run it somewhere else, change the paths in
`photo-archive.service` (and the domain in `Caddyfile`/`nginx.conf`).

The unit file keeps its historical name in the repo; it is installed as
`photo-archive.service`, which is the name used by the commands below.

## One-time setup

```bash
# 1. Files in place in /srv/photo-archive, owned by the service user
sudo useradd --system --create-home --home-dir /srv/photo-archive --shell /usr/sbin/nologin photo-archive
sudo -u photo-archive rsync -a --delete --exclude .venv --exclude .cache --exclude uploads \
     --exclude users.json --exclude .env \
     ~/Work/photo-archive/ /srv/photo-archive/

# 2. Python environment (Pillow can come from the system: apt install python3-pil)
sudo -u photo-archive python3 -m venv /srv/photo-archive/.venv
sudo -u photo-archive /srv/photo-archive/.venv/bin/pip install -r /srv/photo-archive/server/requirements.txt

# 3. Session key
sudo -u photo-archive sh -c 'printf "PHOTO_ARCHIVE_SECRET=%s\n" "$(python3 -c "import secrets;print(secrets.token_hex(32))")" > /srv/photo-archive/.env'
sudo chmod 600 /srv/photo-archive/.env

# 4. Users (asks for the password twice)
cd /srv/photo-archive && sudo -u photo-archive .venv/bin/python -m server.users add you@example.com --name "Your Name" --role owner

# 5. Service (installed under the name photo-archive.service)
sudo cp deploy/photo-archive.service /etc/systemd/system/photo-archive.service
sudo systemctl daemon-reload
sudo systemctl enable --now photo-archive
```

Check that it is alive:

```bash
systemctl status photo-archive
curl -s http://127.0.0.1:8080/api/health
journalctl -u photo-archive -f
```

## Proxy

The app only listens on `127.0.0.1:8080`. Pick one:

```bash
# Caddy (recommended – fetches TLS automatically)
sudo cp deploy/Caddyfile /etc/caddy/Caddyfile
sudo caddy validate --config /etc/caddy/Caddyfile
sudo systemctl reload caddy

# nginx
sudo cp deploy/nginx.conf /etc/nginx/sites-available/photo-archive
sudo ln -s /etc/nginx/sites-available/photo-archive /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
```

Both set `X-Forwarded-Proto`, so the app knows the traffic is https and can set
`Secure` on the session cookie. Neither of them should set cache headers: the
app does that itself, and an `expires` rule in the proxy would override it.

The Caddyfile serves the static files itself: `/assets/dist/*` (hashed
filenames) and `/media/*` get `immutable` for a year, while HTML,
`library.json` and `sw.js` are revalidated with ETag. Only `/api/*` goes to the
app.

The domain must point at the server (A record) and port 80/443 must be open
before Caddy can get a certificate. Without a domain you can use `:80` in the
Caddyfile instead.

## After a code change

```bash
sudo -u photo-archive rsync -a --exclude .venv --exclude .cache --exclude uploads \
     --exclude users.json --exclude .env \
     ~/Work/photo-archive/ /srv/photo-archive/
sudo systemctl restart photo-archive
```

Uploaded files and the build live in the project folder, so a restart costs
nothing. `.env` is read at startup — if you change the session key, the service
must be restarted. New users need no restart (`users.json` is read at login).

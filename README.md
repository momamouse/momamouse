<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="site/public/images/logo-dark.svg">
    <img src="site/public/images/logo.svg" alt="Momamouse" width="420">
  </picture>
</p>

<p align="center">
  A self-hosted companion for <a href="https://www.myanonamouse.net">MyAnonamouse</a>.<br>
  Search MAM, send torrents straight to your download client, keep your seedbox IP up to date and keep an eye on your stats, all from one place.
</p>

<p align="center">
  <a href="https://momamouse.mom"><b>Website</b></a> ·
  <a href="https://momamouse.mom/start/install/"><b>Install</b></a> ·
  <a href="https://momamouse.mom/reference/api/"><b>API docs</b></a>
</p>

<p align="center">
  <a href="https://github.com/momamouse/momamouse/releases/latest"><img src="https://img.shields.io/github/v/release/momamouse/momamouse?color=03543F&label=release" alt="Latest release"></a>
  <a href="https://github.com/momamouse/momamouse/actions/workflows/docker.yml"><img src="https://github.com/momamouse/momamouse/actions/workflows/docker.yml/badge.svg" alt="Docker image"></a>
  <a href="https://github.com/momamouse/momamouse/pkgs/container/momamouse"><img src="https://img.shields.io/badge/ghcr.io-momamouse%2Fmomamouse-03543F?logo=docker&logoColor=white" alt="ghcr.io/momamouse/momamouse"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-AGPL--3.0-03543F" alt="License: AGPL-3.0"></a>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="site/public/images/overview-dark.webp">
    <img src="site/public/images/overview-light.webp" alt="Momamouse home page with account stats, the seedbox IP pinger and connection history" width="900">
  </picture>
</p>

## Features

- **Search** MAM with the basic or advanced search, filtered to the formats and languages you actually want
- **One-click downloads** to qBittorrent, Transmission, Deluge or rTorrent, with category, tags & save path
- **Dynamic seedbox IP** pinger that keeps MAM up to date when your IP changes (works through a VPN like Gluetun), with a setup & troubleshooting guide built in
- **Stats** for upload, download, ratio & bonus points, with charts and CSV export
- **Bonus store automation** to keep VIP topped up and spend surplus points on upload credit, with a reserve and a daily cap
- **Library Import** copies finished books into your library app's import folder, or pushes them over HTTP
- **REST API** with per-user API keys, so other apps can search and request books through Momamouse
- **Telegram alerts** when something needs your attention
- Light & dark themes, multiple users with admin & user roles, installable as a PWA
- Compliant with MAM's newest rules, at no point during this project's creation was MAM site data provided to AI/LLMs & every line of it has been carefully reviewed by humans to ensure that the service is as gentle to MAM as possible ❤️

### Search & download

Results show format, language, freeleech & VIP at a glance. Hit Download and the torrent goes straight to your client.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="site/public/images/search-dark.webp">
  <img src="site/public/images/search-light.webp" alt="Search results with format, language and freeleech tags and a download button per torrent">
</picture>

### Stats

Your seeding health, unsatisfied count and everything you've downloaded through Momamouse.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="site/public/images/stats-dark.webp">
  <img src="site/public/images/stats-light.webp" alt="Statistics page with ratio, seed bonus, a seeding status chart and recent downloads">
</picture>

### Bonus store

Buy VIP and upload credit by hand, or let Momamouse do it for you. It never dips below your reserve and never spends more than your daily cap.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="site/public/images/bonus-store-dark.webp">
  <img src="site/public/images/bonus-store-light.webp" alt="Bonus store with bonus points, VIP time left, upload credit and purchase history">
</picture>

### Settings

Everything is set from the web UI, no config files to edit.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="site/public/images/settings-dark.webp">
  <img src="site/public/images/settings-light.webp" alt="Settings page open on the Library Import tab">
</picture>

## Install

Momamouse runs in Docker. Images are published to the GitHub container registry for `amd64` and `arm64`.

| Tag | What you get |
| --- | --- |
| `latest` | The latest release. Use this one. |
| `1.2.3`, `1.2` | A specific release, if you want to pin a version |
| `dev` | Built from the newest change on `main`. May break. |

Grab the [`docker-compose.yml`](docker-compose.yml), set your volumes and start it:

```yaml
services:
  momamouse:
    image: ghcr.io/momamouse/momamouse:latest
    container_name: momamouse
    ports:
      - 5000:5000
    environment:
      - TZ=Europe/London
    volumes:
      - ./config:/config
      # Only needed for Library Import:
      # - /path/to/your/downloads:/torrents:ro
      # - /path/to/your/library/import:/data/import
    restart: unless-stopped
```

```sh
docker compose up -d
```

Then open `http://<your-server>:5000`.

Log in with `admin` / `admin123`. You'll be asked to change the password and paste in your MAM session ID (`mam_id`) before you can do anything else. Create the session under Preferences → Security on MAM. The built-in tutorial page explains which session type to pick.

### Volumes

| Path | What it's for |
| --- | --- |
| `/config` | Databases, settings & logs. Keep this one. |
| `/torrents` | Your download client's save folder, read-only. Only needed for Library Import. |
| `/data/import` | The folder your library app watches for new books. Only needed for Library Import in folder mode. |

### Environment

| Variable | Default | |
| --- | --- | --- |
| `TZ` | `UTC` | Your timezone, used for schedules & dates |
| `WEB_UI_PORT` | `5000` | Port the web UI listens on inside the container |

Everything else is set on the Settings page.

## Library Import

When a book requested through Momamouse finishes downloading, the transfer monitor picks the book file out of the torrent and hands it to your library app. There are two ways to do this:

- **folder**: copy it into `/data/import`. API requests also get a small JSON manifest next to the book (the suffix is configurable) so the library app can match it back to the request.
- **http**: upload it to your library app's Deliver URL. Uploads are signed with HMAC-SHA256 using the shared secret, so nothing needs to share a folder.

Library apps can search, request and follow downloads through the versioned [Library API](https://momamouse.mom/reference/library-api/) at `/api/library/v1`. Anything requested with a `client_ref` also gets signed status events posted to the app's Events URL as it downloads, so it can show progress.

## API

Generate an API key on your profile page and send it in the `X-API-Key` header. The full endpoint list with examples is on the API Docs page inside the app (`/api/docs`).

```sh
curl -H "X-API-Key: <your key>" http://localhost:5000/api/health
```

## Website

The website and docs at [momamouse.mom](https://momamouse.mom) live in [`site/`](site/), built with Astro & Starlight. `cd site && npm install && npm run dev` to work on them.

## Development

```sh
pip install -r requirements.txt
npm install
npm run dev      # rebuilds the CSS & reloads the browser on changes
python app.py
```

The built CSS is committed, so you only need `npm` if you're changing styles.

Tests run with `pytest`. They never talk to MAM: network access is blocked in the test setup.

To build the image yourself instead of pulling it: `docker build -t momamouse .`

## Be nice to MAM

Momamouse caches searches & stats and spaces out its requests so it doesn't hammer the site. Please keep it that way if you change anything. Follow MAM's rules on automation, and use it on your own account only.

Momamouse isn't affiliated with or endorsed by MyAnonamouse.

## Contributing & security

Bug reports and pull requests are welcome, see [CONTRIBUTING.md](CONTRIBUTING.md). Please report security problems privately as described in [SECURITY.md](SECURITY.md).

## Licence

Momamouse is free software under the [GNU Affero General Public License v3.0](LICENSE). You can use, change and share it. If you run a modified version for other people, including as a web service, you have to make your changes available under the same licence.

<sub>The screenshots use made-up demo data.</sub>

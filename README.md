# UCF Crimes

UCF Crimes gathers data from the UCFPD daily crime log and posts information to Instagram, Facebook, Threads and Telegram. Incidents are made public according to the Clery Act, a federal law that requires all U.S. colleges and universities (including foreign campuses of U.S. institutions), both public and private, participating in federal student aid programs to maintain and disclose certain crime statistics and campus security/fire information. All information republished by UCF Crimes is gathered directly from the UCFPD daily crime log, and no erronous or false information is injected into the posts.

The UCF Crimes Discord has ability to query over dates and locations. More options will be available in the future.

View our work here: [UCF NSM Article](https://www.nicholsonstudentmedia.com/news/ucf-students-create-crime-tracking-social-media/article_af24e17a-79d4-11ee-8c27-e3a2cc49333f.html)

## Run the social publisher

Use Python 3.11 or newer. For Cairo map rendering, install Cairo and `pkg-config` through your system package manager if your platform builds Pycairo from source.

```sh
uv sync
cp config.example.ini config.ini
```

Dependencies are declared in `pyproject.toml` and pinned in `uv.lock` ([uv](https://docs.astral.sh/uv/)). `uv add <package>` adds one; Dependabot keeps the lock updated.

Tests: `uv run pytest`. On a server, `uv sync --frozen --no-dev` installs without the test tools.

Fill in the PostgreSQL settings for the shared `crimes` table and enable the desired publisher sections in `config.ini`. The publisher uses the `title`, `place`, and coordinates written by the current loader. Existing monorepo publisher credentials can be used with the same section and key names. Set the CARTO key in `[CARTO]` or through `CARTO_API_KEY`. Meta calls use Graph API v27.0 unless you set `graph_api_version`.

```sh
uv run src --config config.ini
```

The integrations for Meta, Threads, Telegram, and X live in `src/platforms/`; the API clients they use live in `src/clients/`.

### Tokens

Meta and Threads tokens last 60 days. Each run refreshes any token with under 50 days left before posting, writes the new token and its `token_expires` back to `config.ini` (atomically, keeping the file's permissions), and logs a warning when a token can't be refreshed or has under 14 days left. Within 3 days of expiry, or once a token is invalid, it logs an error and exits with status 1 so the problem shows up in `journalctl -p warning` well before posts start failing.

- **Facebook and Instagram** post with a Page token derived from an expiring System User token (Business settings → System users). Refreshing it needs the app's ID and secret.
- **Threads** posts as the account whose long-lived token is set (generate it in the app's Threads use case → Settings → User Token Generator; the account must be a Threads Tester). Threads fetches images from a URL, so it hosts each map as an unpublished photo on the Facebook Page and deletes it once posted; `[META]` must be configured.

```sh
uv run src credentials status            # is each token working, and when does it expire
uv run src credentials set meta          # paste a System User token (hidden prompt)
uv run src credentials set meta-secret   # paste the app secret
uv run src credentials set threads       # paste a Threads token
uv run src credentials refresh           # refresh everything now
```

Each command checks the value with the API before saving it and never prints a token. On a server, run them as the service user, e.g. `sudo -u social uv run src credentials status`.

Each invocation processes the previous day's reports. It logs to stderr at INFO (`LOG_LEVEL=DEBUG` adds the captions); under systemd each line carries its journal priority, so `journalctl -u <unit> -p warning` shows only problems. It exits with status 1 when any report wasn't posted to every enabled platform. Schedule it to run once a day after the loader. Running it again for the same day can repost those reports.

## Notes

- UCF Crimes is not affiliated with UCFPD
- UCF Crimes is not created with malicioius intent
- UCF Crimes does not encourage malicious behavior of any kind

## Connect

- IG: [@UCFcrimes](https://www.instagram.com/ucfcrimes/)
- Facebook: [@UCFcrimes](https://www.facebook.com/ucfcrimes)
- Discord: [UCF Crimes](https://discord.gg/NEEbsbu8Np)

# New release feed

Each Friday this finds albums and EPs released in the past fortnight by:

- **your artists**: your top 700 on Last.fm (mikeharris123), by all-time and last-12-months plays
- **similar artists**: up to 400 artists Last.fm rates as similar to your top 150, of which the best 25 a week are kept

Release dates come from MusicBrainz. Compilations, DJ mixes, remix albums and demos are left out.
Live albums and soundtracks are kept.

## Output (`docs/`)

| File | What it is |
|---|---|
| `feed.xml` | RSS 2.0: one item per release, kept for 12 weeks. Each item has the MusicBrainz release-group ID (the `guid`) and artist ID. |
| `lidarr-artists.json` | Lidarr **Custom List**: the artists of the last 4 weeks' picks |
| `lidarr-my-artists.json` | The same, but only artists already in your Last.fm history |

### Lidarr

Lidarr can't import RSS. Its **Custom List** import (Settings › Import Lists › + › Custom List) reads a
JSON list of artist MusicBrainz IDs, which is what the two `lidarr-*.json` files are. Lidarr adds the
*artist*, not one album, so set the list's **Monitor** option to **None** or **New Albums** to stop it
fetching whole back catalogues. Then use `feed.xml` (in any RSS reader) to see which album each artist
was added for.

## Running

```bash
python3 new_release_feed.py            # this week (scans the last 14 days)
python3 new_release_feed.py --date 2026-12-05
```

A run takes about 20 minutes: MusicBrainz allows one request a second, and each artist is one request.

Needs the Last.fm API key in the `LASTFM_API_KEY` environment variable (used by GitHub Actions via repository secrets) or in `~/.config/lastfm/api_key` when run locally. ListenBrainz isn't used: its API answers scripts
with a browser check.

`.github/workflows/weekly-feed.yml` runs automatically on GitHub Actions every Friday at 20:00 UTC (and can also be triggered manually via **Actions › Weekly New Release Feed › Run workflow**), committing updated `docs/` and `state/` files back to `main`. `run_weekly.sh` and `com.mikeharris.new-release-feed.plist` remain available for optional local runs.

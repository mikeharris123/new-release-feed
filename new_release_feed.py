#!/usr/bin/env python3
"""Weekly feed of recommended new album releases.

Finds albums and EPs released in the past week (MusicBrainz), keeps the ones
by artists you play on Last.fm or artists Last.fm rates as similar, and writes:

  docs/feed.xml                 RSS 2.0, one item per recommended release
  docs/lidarr-artists.json      Lidarr "Custom List": artists of recent picks
  docs/lidarr-my-artists.json   the same, only artists already in your history

Standard library only. Run weekly (Friday); see README.md.
"""

import argparse
import datetime as dt
import html
import http.client
import json
import math
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from email.utils import format_datetime
from pathlib import Path

LASTFM_USER = "mikeharris123"
LASTFM_KEY_FILE = Path.home() / ".config" / "lastfm" / "api_key"
USER_AGENT = "new-release-feed/1.1 ( https://github.com/mikeharris123/new-release-feed )"
MB_BATCH_SIZE = 25

ROOT = Path(__file__).resolve().parent
DOCS = ROOT / "docs"
STATE = ROOT / "state"

FEED_TITLE = "New releases for mikeharris123"
FEED_LINK = "https://musicbrainz.org/"
KEEP_WEEKS = 12          # how long an item stays in the feed
LIDARR_WEEKS = 4         # artists from this many recent weeks go in the Lidarr lists
SIMILAR_SEEDS = 150      # how many of your top artists to fetch similar artists for
SIMILAR_PER_SEED = 25
SIMILAR_CACHE_DAYS = 30
MAX_SIMILAR_PICKS = 25   # per week, on top of every release by your own artists
MY_ARTISTS = 700         # your top artists whose releases are checked each week
SIMILAR_ARTISTS = 400    # similar artists checked each week
SKIP_SECONDARY = {"compilation", "dj-mix", "mixtape/street", "demo", "remix",
                  "spokenword", "audiobook", "audio drama", "interview", "field recording"}


# ---------- HTTP ----------

_last_mb_call = 0.0


def http_json(url, data=None):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT,
                                                          "Accept": "application/json"})
    for attempt in range(8):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            # MusicBrainz answers 503 when it is busy or we are too quick: back off and retry.
            if e.code in (429, 500, 502, 503, 504) and attempt < 7:
                time.sleep(min(30, 3 * (attempt + 1)))
                continue
            raise
        except (urllib.error.URLError, TimeoutError, http.client.HTTPException, OSError):
            if attempt < 7:
                time.sleep(min(30, 3 * (attempt + 1)))
                continue
            raise


def musicbrainz(path, **params):
    global _last_mb_call
    wait = 1.1 - (time.monotonic() - _last_mb_call)  # MusicBrainz asks for 1 request a second
    if wait > 0:
        time.sleep(wait)
    _last_mb_call = time.monotonic()
    params["fmt"] = "json"
    return http_json(f"https://musicbrainz.org/ws/2/{path}?{urllib.parse.urlencode(params)}")


def lastfm(method, **params):
    api_key = os.environ.get("LASTFM_API_KEY") or LASTFM_KEY_FILE.read_text().strip()
    params.update(method=method, api_key=api_key, format="json")
    # Key goes in the POST body, not the URL.
    return http_json("https://ws.audioscrobbler.com/2.0/", urllib.parse.urlencode(params).encode())


# ---------- helpers ----------

def norm(name):
    name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().casefold()
    name = name.replace("&", " and ")
    name = re.sub(r"^the\s+", "", name)
    return re.sub(r"[^a-z0-9]+", "", name)


def load_json(path, default):
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=1, ensure_ascii=False))


# ---------- your taste (Last.fm) ----------

def my_artists():
    """{norm name: {name, mbid, plays, recent}} from overall and 12-month charts."""
    artists = {}
    for period, pages in (("overall", 5), ("12month", 3)):
        for page in range(1, pages + 1):
            rows = lastfm("user.gettopartists", user=LASTFM_USER, period=period,
                          limit=200, page=page)["topartists"]["artist"]
            for a in rows:
                key = norm(a["name"])
                if not key:
                    continue
                entry = artists.setdefault(key, {"name": a["name"], "mbid": a.get("mbid") or "",
                                                 "plays": 0, "recent": 0})
                plays = int(a["playcount"])
                if period == "overall":
                    entry["plays"] = max(entry["plays"], plays)
                else:
                    entry["recent"] = max(entry["recent"], plays)
                if not entry["mbid"] and a.get("mbid"):
                    entry["mbid"] = a["mbid"]
            if len(rows) < 200:
                break
    for a in artists.values():  # an artist only in the 12-month chart has no all-time count
        a["plays"] = max(a["plays"], a["recent"])
    return artists


def similar_artists(mine, cache):
    """{norm name: {name, mbid, score, because}} for artists similar to your favourites."""
    today = dt.date.today().isoformat()
    seeds = sorted(mine.values(), key=lambda a: a["recent"] * 3 + a["plays"], reverse=True)[:SIMILAR_SEEDS]
    top = max((s["recent"] * 3 + s["plays"]) for s in seeds) or 1
    result = {}
    for seed in seeds:
        hit = cache.get(seed["name"])
        fresh = hit and (dt.date.fromisoformat(today) - dt.date.fromisoformat(hit["date"])).days < SIMILAR_CACHE_DAYS
        if not fresh:
            try:
                rows = lastfm("artist.getsimilar", artist=seed["name"], limit=SIMILAR_PER_SEED,
                              autocorrect=1)["similarartists"]["artist"]
            except Exception as e:  # one failing artist shouldn't stop the run
                print(f"  similar: skipped {seed['name']}: {e}", file=sys.stderr)
                continue
            hit = {"date": today, "rows": [{"name": r["name"], "mbid": r.get("mbid") or "",
                                             "match": float(r.get("match") or 0)} for r in rows]}
            cache[seed["name"]] = hit
            time.sleep(0.25)
        weight = 0.5 + 0.5 * (seed["recent"] * 3 + seed["plays"]) / top
        for r in hit["rows"]:
            key = norm(r["name"])
            if not key or key in mine:
                continue
            score = r["match"] * weight
            if score > result.get(key, {}).get("score", 0):
                result[key] = {"name": r["name"], "mbid": r["mbid"], "score": score,
                               "because": seed["name"]}
    return result


# ---------- this week's releases (MusicBrainz) ----------
# MusicBrainz search can't isolate a single release day (it also matches every
# release dated only by year, and stops at 500 results), so each candidate
# artist's release groups are read directly and filtered by date here.

def candidates(mine, similar, mbid_cache):
    """[(artist mbid, kind, score, reason)], your artists first."""
    out = []
    ranked_mine = sorted(mine.values(), key=lambda a: a["recent"] * 3 + a["plays"], reverse=True)[:MY_ARTISTS]
    for a in ranked_mine:
        out.append((a, "yours", 10 + math.log10(a["plays"] + a["recent"] * 3 + 1),
                    f"You've played {a['name']} {a['plays']:,} times"
                    + (f" ({a['recent']:,} in the last 12 months)" if a["recent"] else "")))
    for s in sorted(similar.values(), key=lambda s: -s["score"])[:SIMILAR_ARTISTS]:
        out.append((s, "similar", s["score"], f"Similar to {s['because']}, which you play a lot"))
    resolved, seen = [], set()
    for i, (a, kind, score, reason) in enumerate(out, 1):
        try:
            mbid = a["mbid"] or artist_mbid(a["name"], mbid_cache)
        except Exception as e:  # leave it for next week rather than stop the run
            print(f"  artist lookup: skipped {a['name']}: {e}", file=sys.stderr)
            continue
        if i % 100 == 0:
            save_json(STATE / "mbid_cache.json", mbid_cache)
        if mbid and mbid not in seen:
            seen.add(mbid)
            resolved.append((mbid, kind, score, reason))
    return resolved


def artist_mbid(name, cache):
    if name in cache:
        return cache[name]
    rows = musicbrainz("artist", query=f'artist:"{name}"', limit=3).get("artists", [])
    hit = next((r["id"] for r in rows if int(r.get("score", 0)) == 100 and norm(r["name"]) == norm(name)), "")
    cache[name] = hit
    return hit


def releases_for_batch(mbids, start, end):
    """Query MusicBrainz release-group search for a batch of artist MBIDs in [start, end]."""
    arid_clause = " OR ".join(f"arid:{m}" for m in mbids)
    query = (
        f"({arid_clause}) AND firstreleasedate:[{start.isoformat()} TO {end.isoformat()}] "
        f"AND (primarytype:album OR primarytype:ep)"
    )
    groups, offset = [], 0
    while True:
        page = musicbrainz("release-group", query=query, limit=100, offset=offset)
        rows = page.get("release-groups", [])
        groups.extend(rows)
        offset += len(rows)
        if not rows or offset >= page.get("count", 0):
            return groups


def pick(cands, start, end):
    cand_by_mbid = {mbid: (mbid, kind, score, reason) for mbid, kind, score, reason in cands}
    batches = [cands[i:i + MB_BATCH_SIZE] for i in range(0, len(cands), MB_BATCH_SIZE)]
    picks, seen = [], set()
    for b_idx, batch in enumerate(batches, 1):
        if b_idx % 10 == 0 or b_idx == len(batches):
            checked = min(b_idx * MB_BATCH_SIZE, len(cands))
            print(f"  …{checked}/{len(cands)} artists checked ({b_idx}/{len(batches)} batches)")
        mbids = [c[0] for c in batch]
        try:
            groups = releases_for_batch(mbids, start, end)
        except Exception as e:  # one failing batch shouldn't stop the run
            print(f"  releases: skipped batch {b_idx}/{len(batches)}: {e}", file=sys.stderr)
            continue
        for g in groups:
            date = g.get("first-release-date", "")
            if len(date) != 10 or not (start.isoformat() <= date <= end.isoformat()):
                continue
            if {s.lower() for s in g.get("secondary-types", [])} & SKIP_SECONDARY or g["id"] in seen:
                continue
            credits = [c for c in g.get("artist-credit", []) if isinstance(c, dict)]
            matched = [
                cand_by_mbid[c["artist"]["id"]]
                for c in credits
                if isinstance(c.get("artist"), dict) and c["artist"].get("id") in cand_by_mbid
            ]
            if not matched:
                continue
            # Prefer "yours" over "similar", then highest score
            mbid, kind, score, reason = max(matched, key=lambda c: (c[1] == "yours", c[2]))
            seen.add(g["id"])
            picks.append({
                "guid": g["id"], "kind": kind, "score": round(score, 4), "reason": reason,
                "artist": "".join(c.get("name", "") + c.get("joinphrase", "") for c in credits),
                "artist_mbid": mbid, "title": g["title"],
                "type": " + ".join([g.get("primary-type") or "Album"] + g.get("secondary-types", [])),
                "date": date,
            })
    yours = [p for p in picks if p["kind"] == "yours"]
    others = sorted((p for p in picks if p["kind"] == "similar"), key=lambda p: -p["score"])
    return yours + others[:MAX_SIMILAR_PICKS]


# ---------- output ----------

def rss(items, built):
    def item_xml(p):
        link = f"https://musicbrainz.org/release-group/{p['guid']}"
        when = dt.datetime.fromisoformat((p["date"] + "-01-01")[:10]).replace(tzinfo=dt.timezone.utc)
        desc = (f"<p><b>{html.escape(p['artist'])} – {html.escape(p['title'])}</b> "
                f"({html.escape(p['type'])}, released {html.escape(p['date'])})</p>"
                f"<p>{html.escape(p['reason'])}.</p>"
                f"<p>MusicBrainz release group: {p['guid']}<br>"
                f"MusicBrainz artist: {p['artist_mbid']}</p>")
        return (
            "  <item>\n"
            f"   <title>{html.escape(p['artist'])} – {html.escape(p['title'])}</title>\n"
            f"   <link>{link}</link>\n"
            f"   <guid isPermaLink=\"false\">{p['guid']}</guid>\n"
            f"   <pubDate>{format_datetime(when)}</pubDate>\n"
            f"   <category>{'Your artist' if p['kind'] == 'yours' else 'Similar artist'}</category>\n"
            f"   <category>{html.escape(p['type'])}</category>\n"
            f"   <description><![CDATA[{desc}]]></description>\n"
            f"   <mb:releaseGroupId>{p['guid']}</mb:releaseGroupId>\n"
            f"   <mb:artistId>{p['artist_mbid']}</mb:artistId>\n"
            "  </item>"
        )
    return ("<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
            "<rss version=\"2.0\" xmlns:mb=\"https://musicbrainz.org/doc/MusicBrainz_Identifier\">\n"
            " <channel>\n"
            f"  <title>{FEED_TITLE}</title>\n"
            f"  <link>{FEED_LINK}</link>\n"
            "  <description>Albums and EPs released each week by artists you play on Last.fm, "
            "or artists similar to them.</description>\n"
            "  <language>en-gb</language>\n"
            f"  <lastBuildDate>{format_datetime(built)}</lastBuildDate>\n"
            + "\n".join(item_xml(p) for p in items) + "\n"
            " </channel>\n</rss>\n")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--date", help="last day of the week to scan (default: today)")
    ap.add_argument("--days", type=int, default=14,
                    help="days to scan back (default 14, so late MusicBrainz entries are caught)")
    args = ap.parse_args()

    end = dt.date.fromisoformat(args.date) if args.date else dt.date.today()
    start = end - dt.timedelta(days=args.days - 1)
    now = dt.datetime.now(dt.timezone.utc)

    print("Reading your Last.fm artists…")
    mine = my_artists()
    cache = load_json(STATE / "similar_cache.json", {})
    print(f"  {len(mine)} artists. Finding similar artists…")
    similar = similar_artists(mine, cache)
    save_json(STATE / "similar_cache.json", cache)
    print(f"  {len(similar)} similar artists. Matching artists to MusicBrainz…")
    mbid_cache = load_json(STATE / "mbid_cache.json", {})
    cands = candidates(mine, similar, mbid_cache)
    save_json(STATE / "mbid_cache.json", mbid_cache)
    print(f"  Checking {len(cands)} artists for releases {start} to {end} in batches of {MB_BATCH_SIZE}…")
    picks = pick(cands, start, end)
    print(f"  {len(picks)} recommended.")

    items = {p["guid"]: p for p in load_json(STATE / "items.json", [])}
    for p in picks:
        items.setdefault(p["guid"], {**p, "added": now.isoformat()})
    cutoff = (now - dt.timedelta(weeks=KEEP_WEEKS)).isoformat()
    kept = [p for p in items.values() if p["added"] >= cutoff]
    kept.sort(key=lambda p: (p["date"], p["kind"] == "yours", p["score"]), reverse=True)
    save_json(STATE / "items.json", kept)

    DOCS.mkdir(exist_ok=True)
    (DOCS / "feed.xml").write_text(rss(kept, now))
    recent = (now - dt.timedelta(weeks=LIDARR_WEEKS)).isoformat()
    for name, only_mine in (("lidarr-artists.json", False), ("lidarr-my-artists.json", True)):
        ids = []
        for p in kept:
            if p["added"] >= recent and p["artist_mbid"] and (p["kind"] == "yours" or not only_mine):
                if p["artist_mbid"] not in ids:
                    ids.append(p["artist_mbid"])
        save_json(DOCS / name, [{"MusicBrainzId": i} for i in ids])
    print(f"Feed: {len(kept)} items written to {DOCS / 'feed.xml'}")


if __name__ == "__main__":
    main()

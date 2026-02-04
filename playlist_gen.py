import os
import json
import random
import time
import re
from dataclasses import dataclass
from collections import defaultdict, Counter
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Tuple, Optional, Set

import yaml
import argparse
from pathlib import Path

import requests
import spotipy
from spotipy.oauth2 import SpotifyOAuth

import xml.etree.ElementTree as ET
import os
if not os.getenv("SPOTIPY_CLIENT_ID"):
    raise RuntimeError("SPOTIPY_CLIENT_ID not set")


DEFAULT_STATE_FILE = "state.json"
DEFAULT_CONFIG_FILE = "config.yml"



# --------------------------------------------------------------------------------------
# Logging / utils
# --------------------------------------------------------------------------------------
def hr(title: str) -> None:
    print("\n" + "=" * 80)
    print(title)
    print("=" * 80)


def log(msg: str) -> None:
    print(msg, flush=True)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def dt_to_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def iso_to_dt(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def load_yaml(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def load_state(path: str) -> dict:
    if not os.path.exists(path):
        return {}
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_state(path: str, state: dict) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, sort_keys=True)
    os.replace(tmp, path)


def chunks(lst: List[str], n: int):
    for i in range(0, len(lst), n):
        yield lst[i:i + n]


def stable_hash(items: List[str]) -> str:
    # good-enough stable hash without extra deps
    import hashlib
    h = hashlib.sha256()
    for s in items:
        h.update(s.encode("utf-8", errors="ignore"))
        h.update(b"\n")
    return h.hexdigest()

def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Plex -> Spotify playlist evolver")
    p.add_argument(
        "-c", "--config",
        default=DEFAULT_CONFIG_FILE,
        help="Path to YAML config (e.g. configs/folk.yml)",
    )
    p.add_argument(
        "-s", "--state",
        default=None,
        help="Path to state JSON (defaults to <config_basename>.state.json next to config)",
    )
    return p.parse_args()


# --------------------------------------------------------------------------------------
# Spotify
# --------------------------------------------------------------------------------------
def spotify_client() -> spotipy.Spotify:
    scope = (
        "playlist-read-private playlist-read-collaborative "
        "playlist-modify-private playlist-modify-public "
        "user-library-read user-read-recently-played"
    )
    auth = SpotifyOAuth(scope=scope, open_browser=True)
    return spotipy.Spotify(auth_manager=auth)


def spotify_fetch_playlist_track_ids(sp: spotipy.Spotify, playlist_id: str) -> List[str]:
    track_ids: List[str] = []
    offset = 0
    while True:
        page = sp.playlist_items(
            playlist_id,
            offset=offset,
            fields="items(track(id,is_local,type)),next",
            additional_types=["track"],
            limit=100,
        )
        items = page.get("items", [])
        for it in items:
            tr = (it or {}).get("track") or {}
            if tr.get("type") != "track":
                continue
            tid = tr.get("id")
            if tid and not tr.get("is_local"):
                track_ids.append(tid)

        if not page.get("next"):
            break
        offset += 100
    return track_ids


def spotify_fetch_tracks(sp: spotipy.Spotify, track_ids: List[str]) -> Dict[str, dict]:
    out: Dict[str, dict] = {}
    for batch in chunks(track_ids, 50):
        data = sp.tracks(batch).get("tracks", [])
        for tr in data:
            if tr and tr.get("id"):
                out[tr["id"]] = tr
    return out


def spotify_replace_playlist_tracks(sp: spotipy.Spotify, playlist_id: str, track_ids: List[str]) -> None:
    uris = [f"spotify:track:{tid}" for tid in track_ids]
    first = True
    for batch in chunks(uris, 100):
        if first:
            sp.playlist_replace_items(playlist_id, batch)
            first = False
        else:
            sp.playlist_add_items(playlist_id, batch)


def spotify_search_artist_id(sp: spotipy.Spotify, name: str, market: str) -> Optional[str]:
    try:
        res = sp.search(q=f'artist:"{name}"', type="artist", limit=1, market=market)
        items = res.get("artists", {}).get("items", [])
        if items:
            return items[0].get("id")
    except Exception:
        return None
    return None


def spotify_artist_top_tracks(sp: spotipy.Spotify, artist_id: str, market: str) -> List[dict]:
    tracks = sp.artist_top_tracks(artist_id, country=market).get("tracks", []) or []
    return [t for t in tracks if t.get("id")]


def spotify_search_tracks_by_artist(sp: spotipy.Spotify, artist_name: str, limit: int, market: str) -> List[dict]:
    q = f'artist:"{artist_name}"'
    res = sp.search(q=q, type="track", limit=min(limit, 50), market=market)
    items = res.get("tracks", {}).get("items", []) or []
    return [t for t in items if t.get("id") and not t.get("is_local")]


# --------------------------------------------------------------------------------------
# Plex (XML)
# --------------------------------------------------------------------------------------
@dataclass
class PlexTrack:
    track_key: str
    title: str
    artist_key: str
    artist_name: str
    album_year: Optional[int]


@dataclass
class PlexArtistSimilar:
    artist_key: str
    artist_name: str


def plex_session(base_url: str, token: str, verify_ssl: bool, timeout: int) -> requests.Session:
    s = requests.Session()
    s.headers.update({"Accept": "application/xml"})
    s.verify = verify_ssl
    s.timeout = timeout  # not used directly by requests; we pass timeout on calls
    # store token for convenience
    s._plex_token = token  # type: ignore[attr-defined]
    s._plex_base_url = base_url.rstrip("/")  # type: ignore[attr-defined]
    s._plex_timeout = timeout  # type: ignore[attr-defined]
    return s


def plex_get_xml(sess: requests.Session, path: str, params: Optional[dict] = None, retries: int = 3, backoff_s: float = 0.7) -> ET.Element:
    base_url = sess._plex_base_url  # type: ignore[attr-defined]
    token = sess._plex_token  # type: ignore[attr-defined]
    timeout = sess._plex_timeout  # type: ignore[attr-defined]

    url = f"{base_url}{path}"
    p = dict(params or {})
    # Plex commonly uses X-Plex-Token
    p["X-Plex-Token"] = token

    last_err = None
    for attempt in range(1, retries + 1):
        try:
            r = sess.get(url, params=p, timeout=timeout)
            r.raise_for_status()
            return ET.fromstring(r.text)
        except Exception as e:
            last_err = e
            if attempt < retries:
                time.sleep(backoff_s * attempt)
            else:
                raise

    raise last_err  # pragma: no cover


def plex_fetch_playlist_items(sess: requests.Session, plex_playlist_id: str) -> List[PlexTrack]:
    # /playlists/<id>/items
    root = plex_get_xml(sess, f"/playlists/{plex_playlist_id}/items")
    tracks: List[PlexTrack] = []

    for tr in root.findall(".//Track"):
        track_key = tr.attrib.get("ratingKey") or ""
        title = tr.attrib.get("title") or ""
        artist_key = tr.attrib.get("grandparentRatingKey") or ""
        artist_name = tr.attrib.get("grandparentTitle") or ""
        year_raw = tr.attrib.get("parentYear") or ""
        album_year = None
        if year_raw.isdigit():
            album_year = int(year_raw)

        if track_key and artist_key and artist_name:
            tracks.append(PlexTrack(
                track_key=track_key,
                title=title,
                artist_key=artist_key,
                artist_name=artist_name,
                album_year=album_year,
            ))

    return tracks


def plex_fetch_artist_similars(sess: requests.Session, artist_key: str) -> List[PlexArtistSimilar]:
    # /library/metadata/<artistKey>
    root = plex_get_xml(sess, f"/library/metadata/{artist_key}")
    out: List[PlexArtistSimilar] = []

    # In your sample: <Directory ...> then many <Similar ...>
    for sim in root.findall(".//Similar"):
        sid = sim.attrib.get("id") or ""
        tag = sim.attrib.get("tag") or ""
        if sid and tag:
            out.append(PlexArtistSimilar(artist_key=sid, artist_name=tag))

    return out


# --------------------------------------------------------------------------------------
# Filtering / scoring
# --------------------------------------------------------------------------------------
BAD_TITLE_RE = re.compile(
    r"\b(remix|rework|mix|edit|extended|radio edit|live|remaster|demo|karaoke|instrumental)\b",
    flags=re.IGNORECASE,
)

def looks_like_junk_version(title: str) -> bool:
    # You may want to allow "Remaster" sometimes; keep it strict at first.
    return bool(BAD_TITLE_RE.search(title or ""))


def median_decade(years: List[int]) -> Optional[int]:
    ys = sorted([y for y in years if isinstance(y, int) and 1800 <= y <= 2100])
    if not ys:
        return None
    mid = ys[len(ys) // 2]
    return (mid // 10) * 10


# --------------------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------------------
def main() -> None:
    args = parse_args()

    config_path = Path(args.config)
    if not config_path.exists():
        raise SystemExit(f"Config not found: {config_path}")

    # default state file per config, so stations don’t collide
    state_path = Path(args.state) if args.state else config_path.with_suffix(".state.json")

    cfg = load_yaml(str(config_path))
    state = load_state(str(state_path))


    # --- Plex config
    plex_cfg = cfg.get("plex") or {}
    plex_base_url = (plex_cfg.get("base_url") or "").rstrip("/")
    plex_token = plex_cfg.get("token") or ""
    plex_playlist_id = str(plex_cfg.get("playlist_id") or "")
    plex_verify_ssl = bool(plex_cfg.get("verify_ssl", False))  # your LAN + self-signed -> False
    plex_timeout = int(plex_cfg.get("timeout", 30))
    plex_throttle_ms = int(plex_cfg.get("throttle_ms", 80))
    per_seed_similar_limit = int(plex_cfg.get("per_seed_similar_limit", 30))

    if not plex_base_url or not plex_token or not plex_playlist_id:
        raise SystemExit("Missing plex.base_url / plex.token / plex.playlist_id in config.yml")

    # --- Spotify config
    spotify_cfg = cfg.get("spotify") or {}
    out_playlist_id = spotify_cfg.get("output_playlist_id") or ""
    market = spotify_cfg.get("market", "GB")
    if not out_playlist_id:
        raise SystemExit("Missing spotify.output_playlist_id in config.yml")

    # --- Station / evolution knobs
    playlist_size = int(cfg.get("playlist_size", 50))
    replace_count = int(cfg.get("replace_count", 8))
    popularity_floor = int(cfg.get("popularity_floor", 40))
    per_artist_track_cap = int(cfg.get("per_artist_track_cap", 2))
    use_search_tracks = bool(cfg.get("use_search_tracks", True))
    search_tracks_per_artist = int(cfg.get("search_tracks_per_artist", 6))
    top_tracks_per_artist = int(cfg.get("top_tracks_per_artist", 2))

    min_appearances = int(cfg.get("min_appearances", 2))
    candidate_artist_top_k = int(cfg.get("candidate_artist_top_k", 60))

    repeat_window_days = int(cfg.get("repeat_window_days", 60))

    # Optional “keep seed feel” in addition to evolution memory
    seed_bias_ratio = float(cfg.get("seed_bias_ratio", 0.70))  # target fraction of output dominated by seed artists
    # (seed artists defined by Plex playlist)

    # --- State: recently used
    used_map = state.get("track_last_used", {})
    cutoff = utc_now() - timedelta(days=repeat_window_days)

    def recently_used(tid: str) -> bool:
        ts = used_map.get(tid)
        if not ts:
            return False
        try:
            return iso_to_dt(ts) >= cutoff
        except Exception:
            return False

    # --- Sessions
    hr("Init clients")
    plex = plex_session(plex_base_url, plex_token, verify_ssl=plex_verify_ssl, timeout=plex_timeout)
    sp = spotify_client()
    log("Clients ready.")

    # ----------------------------------------------------------------------------------
    # 1) Read Plex playlist anchor
    # ----------------------------------------------------------------------------------
    hr("Plex: Read anchor playlist")
    anchor_tracks = plex_fetch_playlist_items(plex, plex_playlist_id)
    if not anchor_tracks:
        raise SystemExit("Plex playlist returned no tracks.")

    seed_artist_freq: Counter = Counter()
    seed_artist_key_to_name: Dict[str, str] = {}
    years: List[int] = []

    for t in anchor_tracks:
        seed_artist_freq[t.artist_key] += 1
        seed_artist_key_to_name[t.artist_key] = t.artist_name
        if t.album_year:
            years.append(t.album_year)

    seed_artist_keys = list(seed_artist_freq.keys())
    seed_artist_names = {seed_artist_key_to_name[k] for k in seed_artist_keys}

    log(f"Anchor tracks: {len(anchor_tracks)}")
    log(f"Seed artists (unique): {len(seed_artist_keys)}")
    if years:
        md = median_decade(years)
        if md is not None:
            log(f"Anchor median decade (album year): ~{md}s (from {len(years)} items with year)")

    log("\nTop seed artists by frequency (in Plex playlist):")
    for k, c in seed_artist_freq.most_common(15):
        log(f"  {c:>3}  {seed_artist_key_to_name.get(k,k)}  (key={k})")

    # hash playlist content so we can rebuild graph only when changed
    anchor_hash = stable_hash([t.track_key for t in anchor_tracks])
    prev_anchor_hash = state.get("plex_anchor_hash")
    log(f"\nAnchor hash: {anchor_hash[:12]} (prev={str(prev_anchor_hash)[:12]})")

    # ----------------------------------------------------------------------------------
    # 2) Build / reuse Plex similar graph
    # ----------------------------------------------------------------------------------
    hr("Plex: Build similar-artist graph (cached)")
    graph_cache = state.setdefault("plex_graph_cache", {})
    # cache per seed artist key: list of similars
    seed_sim_cache = graph_cache.setdefault("seed_similars", {})
    # aggregated graph (derived)
    agg_cache = graph_cache.setdefault("aggregated", {})

    rebuild_graph = (prev_anchor_hash != anchor_hash) or not agg_cache
    if rebuild_graph:
        log("Rebuilding graph (anchor changed or cache missing).")

        candidate_appearances: Dict[str, int] = defaultdict(int)
        candidate_weight: Dict[str, int] = defaultdict(int)
        candidate_name: Dict[str, str] = {}
        candidate_sources: Dict[str, List[str]] = defaultdict(list)

        for i, seed_key in enumerate(seed_artist_keys, start=1):
            seed_name = seed_artist_key_to_name.get(seed_key, seed_key)
            log(f"[{i:2d}/{len(seed_artist_keys)}] Seed artist: {seed_name} -> fetch similars...")

            if seed_key in seed_sim_cache:
                similars = seed_sim_cache[seed_key]
            else:
                # throttle a touch
                time.sleep(max(plex_throttle_ms, 0) / 1000.0)
                sims = plex_fetch_artist_similars(plex, seed_key)
                similars = [{"artist_key": s.artist_key, "artist_name": s.artist_name} for s in sims]
                seed_sim_cache[seed_key] = similars

            # limit per seed to avoid huge expansions
            similars = similars[:per_seed_similar_limit]

            seed_w = int(seed_artist_freq.get(seed_key, 1))

            for s in similars:
                ck = str(s.get("artist_key") or "")
                cn = str(s.get("artist_name") or "")
                if not ck or not cn:
                    continue
                if ck in seed_artist_freq:
                    # skip seeds themselves as candidates (they’ll still stay via evolution)
                    continue

                candidate_appearances[ck] += 1
                candidate_weight[ck] += seed_w
                if ck not in candidate_name:
                    candidate_name[ck] = cn

                # store some sources for debugging
                if len(candidate_sources[ck]) < 5:
                    candidate_sources[ck].append(seed_name)

        agg_cache = {
            "candidate_appearances": dict(candidate_appearances),
            "candidate_weight": dict(candidate_weight),
            "candidate_name": dict(candidate_name),
            "candidate_sources": dict(candidate_sources),
            "built_at": dt_to_iso(utc_now()),
            "per_seed_similar_limit": per_seed_similar_limit,
        }
        graph_cache["aggregated"] = agg_cache
        state["plex_graph_cache"] = graph_cache
        state["plex_anchor_hash"] = anchor_hash

        log(f"\nGraph built: candidates={len(candidate_name)}")
    else:
        log("Reusing cached graph (anchor unchanged).")

    cand_app = agg_cache.get("candidate_appearances", {}) or {}
    cand_wt = agg_cache.get("candidate_weight", {}) or {}
    cand_name = agg_cache.get("candidate_name", {}) or {}
    cand_src = agg_cache.get("candidate_sources", {}) or {}

    # rank candidate artists
    def artist_score(k: str) -> int:
        # simple: weight dominates, appearances still matter
        return int(cand_wt.get(k, 0)) + int(cand_app.get(k, 0)) * 10

    ranked_artist_keys = sorted(list(cand_name.keys()), key=artist_score, reverse=True)

    # filter by appearances
    filtered_artist_keys = [k for k in ranked_artist_keys if int(cand_app.get(k, 0)) >= min_appearances]
    filtered_artist_keys = filtered_artist_keys[:candidate_artist_top_k]

    log(f"\nCandidate artists:")
    log(f"  total={len(cand_name)}  passing app>={min_appearances}: {len([k for k in ranked_artist_keys if int(cand_app.get(k,0))>=min_appearances])}")
    log(f"  taking top_k={candidate_artist_top_k} -> {len(filtered_artist_keys)}")

    log("\nTop candidate artists (debug):")
    for k in filtered_artist_keys[:25]:
        log(
            f"  score={artist_score(k):>4}  app={int(cand_app.get(k,0)):>2}  wt={int(cand_wt.get(k,0)):>3}  "
            f"{cand_name.get(k,k)}  <- {', '.join(cand_src.get(k,[])[:3])}"
        )

    # ----------------------------------------------------------------------------------
    # 3) Map candidate artists to Spotify artist IDs (cached)
    # ----------------------------------------------------------------------------------
    hr("Spotify: map candidate artists -> artist IDs (cached)")
    sp_artist_cache = state.setdefault("spotify_artist_cache", {})  # name -> spotify artist id (or None)
    mapped_artists: List[Tuple[str, str]] = []  # (name, spotify_id)

    for k in filtered_artist_keys:
        name = cand_name.get(k, "").strip()
        if not name:
            continue

        if name in sp_artist_cache:
            spid = sp_artist_cache[name]
        else:
            spid = spotify_search_artist_id(sp, name, market=market)
            sp_artist_cache[name] = spid

        if spid:
            mapped_artists.append((name, spid))

    log(f"Mapped artists: {len(mapped_artists)}/{len(filtered_artist_keys)}")
    if mapped_artists[:10]:
        for name, spid in mapped_artists[:10]:
            log(f"  {name} -> {spid}")

    # ----------------------------------------------------------------------------------
    # 4) Build NEW track candidates from mapped artists (Spotify)
    # ----------------------------------------------------------------------------------
    hr("Spotify: build NEW track candidates from candidate artists")
    # track_id -> vote-ish score
    track_votes: Dict[str, int] = defaultdict(int)
    track_meta_cache = state.setdefault("spotify_track_cache", {})  # track_id -> {popularity, name, artist_name}
    # We’ll fetch actual track objects in batches later; but keep minimal cache for speed.

    for i, (name, spid) in enumerate(mapped_artists, start=1):
        log(f"[{i:2d}/{len(mapped_artists)}] {name}: top tracks + optional search")
        # top tracks are usually “played songs”, good baseline
        try:
            tops = spotify_artist_top_tracks(sp, spid, market=market)[:top_tracks_per_artist]
            for t in tops:
                tid = t.get("id")
                if not tid:
                    continue
                track_votes[tid] += 5

        except Exception:
            pass

        if use_search_tracks and search_tracks_per_artist > 0:
            try:
                hits = spotify_search_tracks_by_artist(sp, name, limit=search_tracks_per_artist, market=market)
                for t in hits:
                    tid = t.get("id")
                    if not tid:
                        continue
                    track_votes[tid] += 1
            except Exception:
                pass

    all_new_track_ids = list(track_votes.keys())
    log(f"\nNEW track candidates (pre-filter): {len(all_new_track_ids)}")

    # fetch track objects to apply popularity/junk filters
    track_objs = spotify_fetch_tracks(sp, all_new_track_ids)
    candidates_ranked: List[Tuple[int, str]] = []  # (score, track_id)

    for tid, tr in track_objs.items():
        pop = int(tr.get("popularity") or 0)
        title = tr.get("name") or ""
        if pop < popularity_floor:
            continue
        if looks_like_junk_version(title):
            # still allow if VERY popular (so we don’t nuke everything)
            if pop < (popularity_floor + 20):
                continue

        candidates_ranked.append((pop * 10 + int(track_votes.get(tid, 0)) * 100, tid))

        # cache minimal
        if tid not in track_meta_cache:
            arts = tr.get("artists") or []
            a0 = arts[0].get("name") if arts else ""
            track_meta_cache[tid] = {"popularity": pop, "name": title, "artist": a0}

    candidates_ranked.sort(reverse=True)
    new_ranked_track_ids = [tid for _, tid in candidates_ranked if not recently_used(tid)]

    log(f"NEW track candidates (post popularity/junk + repeat-window): {len(new_ranked_track_ids)}")
    log("\nTop NEW tracks (debug):")
    for tid in new_ranked_track_ids[:20]:
        m = track_meta_cache.get(tid, {})
        log(f"  pop={m.get('popularity', '?'):>3}  votes={track_votes.get(tid,0):>2}  {m.get('artist','')} — {m.get('name','')}")

    # ----------------------------------------------------------------------------------
    # 5) Evolve output playlist (keep most, replace a few)
    # ----------------------------------------------------------------------------------
    hr("Evolve Spotify output playlist (keep most, replace few)")
    current_ids = spotify_fetch_playlist_track_ids(sp, out_playlist_id)
    log(f"Current output playlist tracks: {len(current_ids)}")

    # classify current tracks by whether primary artist is a seed artist (Plex anchor)
    # (we’ll fetch artists for current tracks in batches)
    current_track_objs = spotify_fetch_tracks(sp, current_ids)
    is_seed_track: Dict[str, bool] = {}
    for tid, tr in current_track_objs.items():
        arts = tr.get("artists") or []
        a0 = arts[0].get("name") if arts else ""
        is_seed_track[tid] = bool(a0 and (a0 in seed_artist_names))

    # We want a “seed feel” AND “station memory”.
    target_seed_keep = int(round(playlist_size * seed_bias_ratio))
    target_seed_keep = max(0, min(target_seed_keep, playlist_size))

    # Keep as much as possible from current, but aim for target_seed_keep seed tracks.
    seed_current = [t for t in current_ids if is_seed_track.get(t, False)]
    nonseed_current = [t for t in current_ids if not is_seed_track.get(t, False)]

    random.shuffle(seed_current)
    random.shuffle(nonseed_current)

    keep_count = max(0, playlist_size - replace_count)
    keep_seed = seed_current[:min(target_seed_keep, keep_count)]
    keep_rest_needed = keep_count - len(keep_seed)
    keep_rest = (seed_current[len(keep_seed):] + nonseed_current)[:keep_rest_needed]

    kept = list(dict.fromkeys(keep_seed + keep_rest))  # preserve order, de-dupe
    if len(kept) > keep_count:
        kept = kept[:keep_count]

    log(f"Keep_count={keep_count}, replace_count={replace_count}")
    log(f"Kept tracks: {len(kept)} (seed-kept={len([t for t in kept if is_seed_track.get(t,False)])}, seed-target={target_seed_keep})")

    # pick replacements from NEW candidates
    existing_set = set(kept)
    replacements: List[str] = []
    per_artist_used: Dict[str, int] = defaultdict(int)

    # cap per artist in replacements to avoid flooding
    for tid in new_ranked_track_ids:
        if len(replacements) >= replace_count:
            break
        if tid in existing_set:
            continue

        tr = track_objs.get(tid) or current_track_objs.get(tid)
        if not tr:
            continue

        arts = tr.get("artists") or []
        a0id = arts[0].get("id") if arts else None
        if not a0id:
            continue

        if per_artist_used[a0id] >= per_artist_track_cap:
            continue

        replacements.append(tid)
        per_artist_used[a0id] += 1

    log(f"Selected replacements: {len(replacements)}/{replace_count}")

    # if insufficient replacements, just keep more from current
    combined = kept + replacements
    if len(combined) < playlist_size:
        needed = playlist_size - len(combined)
        log(f"Not enough replacements; topping up with existing tracks: need {needed}")
        leftovers = [t for t in current_ids if t not in set(combined)]
        random.shuffle(leftovers)
        combined.extend(leftovers[:needed])

    # final trim and shuffle (you wanted randomised positions each run)
    combined = list(dict.fromkeys(combined))[:playlist_size]
    random.shuffle(combined)

    # ----------------------------------------------------------------------------------
    # 6) Write playlist and persist state
    # ----------------------------------------------------------------------------------
    hr("Write playlist + persist state")
    log(f"Writing {len(combined)} tracks to output playlist...")
    spotify_replace_playlist_tracks(sp, out_playlist_id, combined)

    now_iso = dt_to_iso(utc_now())
    for tid in combined:
        used_map[tid] = now_iso

    state["track_last_used"] = used_map
    state["spotify_artist_cache"] = sp_artist_cache
    state["spotify_track_cache"] = track_meta_cache
    save_state(str(state_path), state)


    log(f"DONE: wrote {len(combined)} tracks at {now_iso}")


if __name__ == "__main__":
    main()

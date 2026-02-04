### Plex-Anchored Spotify Playlist Generator

This tool generates and **evolves Spotify playlists over time**, anchored to a Plex music playlist.

Instead of rebuilding a playlist from scratch on every run, it:
- Treats a Plex playlist as the *ground truth* for taste
- Uses Plex’s **curated “Similar Artists” graph** to discover new artists
- Selects high-quality tracks from Spotify
- Gradually replaces a small number of tracks per run
- Preserves identity while allowing slow, controlled discovery

The result feels like a living radio station rather than an algorithmic reset.

---

## High-level pipeline

1. **Read anchor playlist from Plex**
   - Fetch all tracks in a Plex playlist
   - Extract unique artist IDs (`grandparentRatingKey`)
   - Compute anchor metadata (artist frequency, median decade, hash)

2. **Build a similar-artist graph (Plex)**
   - For each seed artist, fetch Plex “Similar” artists
   - Count:
     - how often a candidate appears (`appearances`)
     - how strongly they’re connected (weighted score)
   - Cache aggressively (local JSON) to avoid repeated API calls

3. **Select candidate artists**
   - Rank by:
     - appearance count (shared taste)
     - weighted connections (strength)
   - Filter by `min_appearances`
   - Take top-K candidates

4. **Fetch tracks from Spotify**
   - Map candidate artists → Spotify IDs
   - Pull:
     - top tracks
     - optional search tracks
   - Apply quality and repeat-window filters

5. **Evolve the Spotify playlist**
   - Keep most existing tracks
   - Replace a small number with new candidates
   - Bias retention toward seed-artist tracks
   - Randomise order each run

---

## Design philosophy

- **Anchored, not generative**  
  Plex defines the musical neighbourhood. Spotify supplies tracks.

- **Artist-first, not track-first**  
  Artists are chosen based on shared context before tracks are selected.

- **Slow change beats novelty**  
  The playlist evolves gently, avoiding sudden tonal shifts.

- **Explainable knobs**  
  Every parameter has a clear musical effect.

---

This tool **evolves Spotify playlists over time** by anchoring them to Plex and using Plex’s curated *Similar Artist* metadata to discover new tracks.

It is designed to behave like a **slowly-evolving radio station**, not a daily hard refresh.

The workflow intentionally uses **Plex as the source of truth for artist similarity**, and **Spotify only for track selection and playlist writing**.

---

## Prerequisites

Before using this project, you must have:

- A working **Spotify developer account**
- A working **Plex server** with a music library
- Plex music metadata correctly matched (artist matching matters)
- A Spotify playlist you want to evolve
- Python 3.10+ installed

---

## Required External Tool

This project assumes you are already syncing Spotify → Plex using:

- **Spotify to Plex**  
  https://github.com/jjdenhertog/spotify-to-plex

This script **does not replace that tool** — it builds on top of it.

---

## Set up

1. You create or curate a **Spotify playlist** manually
2. `spotify-to-plex` syncs that playlist into Plex
3. This tool:
   - Reads the Plex playlist
   - Extracts seed artists
   - Uses Plex’s *Similar Artist* graph to find candidates
   - Scores candidates by frequency and weight
   - Fetches popular tracks from Spotify
   - Replaces a small number of tracks in the Spotify playlist
4. `spotify-to-plex` syncs the updated playlist back into Plex
5. Repeat on a schedule

---

## Installation

### 1. Clone the repository

```bash
git clone https://github.com/Soopx/plex-spotify-plex
cd plex-spotify-plex
```

2. Create a Python virtual environment
```bash
python -m venv .venv
```

Activate it:

Windows (PowerShell):
```bash
.venv\Scripts\Activate.ps1
```

Linux / macOS:
```bash
source .venv/bin/activate
```

3. Install dependencies
```bash
pip install -r requirements.txt
```

Configuration
Playlist configuration (config/*.yml)

Each playlist you want to evolve gets its own YAML file in the config/ directory.

These files define:

- Plex playlist ID
- Spotify playlist ID
- How many tracks to replace
- Popularity thresholds
- Artist caps and weighting rules

This makes the system extensible — just add another YAML file to manage another playlist.

# Batch file (run.bat)

The .bat file is responsible for:

- Activating the virtual environment
- Running the script
- Passing the correct config file(s)

You will need to edit:

- Python path (if needed)
- Project directory
- Plex Token
- Spotify API key
- Spotify ID
  
Example pattern:

call .venv\Scripts\activate
python playlist_gen.py

# Scheduling

This tool is intended to run periodically, not constantly.

Recommended:

Once per day

# On Windows:

Use Task Scheduler

Schedule the .bat file

Optionally run spotify-to-plex before this job

---

## Configuration parameters

Below are the core tuning knobs, what they *actually do*, and when to change them.

---

### Playlist evolution

```yaml
playlist_size: 50
replace_count: 8
repeat_window_days: 60
seed_bias_ratio: 0.70
```
```yaml
playlist_size
```
Total size of the Spotify output playlist.

Fixed size; old tracks are replaced, not appended.

Typical: 30–100

```yaml
replace_count
```

How many tracks are replaced per run.

Lower = slower evolution

Higher = more discovery, more risk

Recommended

5–8 for stable “radio”

10–15 for exploratory playlists

```yaml
repeat_window_days
```

Prevents tracks from reappearing too soon.

Protects against Spotify top-track spam

Essential for daily/weekly runs

Recommended

30–60 for mainstream genres

7–14 for niche / fast-cycling playlists

```yaml
seed_bias_ratio
```

How strongly to prefer keeping tracks by seed artists already in the playlist.

0.0 = no bias, pure churn

1.0 = seed artists dominate forever

Recommended

0.6–0.8 for identity preservation

Lower for discovery-focused stations

### Track quality & density
```yaml
popularity_floor: 40
per_artist_track_cap: 2
```
```yaml
popularity_floor
```

Minimum Spotify popularity score for new tracks.

This is genre-sensitive.

Too high → folk/jazz/classical collapse

Too low → demos, deep cuts, filler

Recommended

Mainstream rock/pop: 35–50

Folk / jazz / niche: 5–25

Experimental / ambient: 0–10

If a station produces zero replacements, this is usually the culprit.

```yaml
per_artist_track_cap
```

Maximum number of tracks per artist per run.

Prevents takeover by mega-artists.

Recommended

1–2 for radio-style playlists

3–4 for artist-focused mixes

### Spotify sourcing
```yaml
use_search_tracks: true
search_tracks_per_artist: 6
top_tracks_per_artist: 2
```
```yaml
use_search_tracks
```

Whether to supplement top tracks with Spotify search results.

Helps surface mid-tier and regional tracks

Increases variety

Recommended

true for discovery

false for “greatest hits” stations

```yaml
top_tracks_per_artist
```

How many official “top tracks” to pull per artist.

These dominate popularity rankings

Recommended

1–2 for balance

Higher risks repetition

```yaml
search_tracks_per_artist
```

Additional tracks from search results.

Often lower popularity but musically on-theme

Recommended

4–8 when use_search_tracks=true

Artist selection (Plex graph)
min_appearances: 1
candidate_artist_top_k: 60

```yaml
min_appearances
```

Minimum number of seed artists a candidate must appear under.

This is the tightness knob.

High value = conservative, tight genre

Low value = broader exploration

Recommended

Small or niche anchors: 1

Large mainstream anchors: 2–3

If your candidate list collapses to near-zero, this is too high.

```yaml
candidate_artist_top_k
```

How many candidate artists to consider before Spotify filtering.

Acts as a safety net for later filtering stages

Recommended

40–80 generally

Higher for niche genres with sparse graphs

### Genre-specific tuning advice
Mainstream Rock / Pop
```yaml
popularity_floor: 40
min_appearances: 2
replace_count: 6
```

Folk / Jazz / Traditional
```yaml
popularity_floor: 10
min_appearances: 1
candidate_artist_top_k: 80
```

Experimental / Ambient
```yaml
popularity_floor: 0
per_artist_track_cap: 1
replace_count: 4
```

### Why Plex?

Plex’s “Similar Artists” are:

- Human-curated
- Scene-aware
- Album-contextual
- Far less prone to cross-genre contamination than ListenBrainz

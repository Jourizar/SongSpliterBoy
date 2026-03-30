"""
Spotify track downloader — Python port of SpotiFLAC's download flow.
Resolves Spotify URLs to lossless audio via Tidal/Qobuz proxy APIs.
"""

import os
import re
import json
import random
import base64
import subprocess
import xml.etree.ElementTree as ET
from urllib.parse import quote, urlparse
from concurrent.futures import ThreadPoolExecutor
import requests

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/145.0.0.0 Safari/537.36"
)
HEADERS = {"User-Agent": UA}

# ── Tidal proxy endpoints (rotated) ──────────────────────────────────────────
TIDAL_APIS = [
    "https://hifi-one.spotisaver.net",
    "https://hifi-two.spotisaver.net",
]

# ── Qobuz mirror endpoints (rotated) ─────────────────────────────────────────
QOBUZ_APIS = [
    "https://qbz.afkarxyz.qzz.io/api/track/",
    "https://dabmusic.xyz/api/stream",
    "https://dab.yeet.su/api/stream",
]

MIN_TRACK_DURATION = 60  # seconds — reject previews/clips shorter than this


def _get_duration(filepath):
    """Get audio duration in seconds using ffprobe. Returns None on failure."""
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", filepath],
            capture_output=True, text=True, timeout=15,
        )
        return float(result.stdout.strip())
    except Exception:
        return None
QOBUZ_APP_ID = "798273057"


# ─────────────────────────────────────────────────────────────────────────────
#  Spotify helpers
# ─────────────────────────────────────────────────────────────────────────────

def extract_spotify_id(url_or_id):
    """Pull the track ID from a Spotify URL or return as-is if already an ID."""
    m = re.search(r"track/([A-Za-z0-9]{22})", url_or_id)
    return m.group(1) if m else url_or_id.strip()


def get_spotify_embed_info(track_id):
    """Fetch basic track metadata from Spotify's public embed endpoint."""
    url = f"https://open.spotify.com/embed/track/{track_id}"
    r = requests.get(url, headers=HEADERS, timeout=15)
    r.raise_for_status()
    m = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', r.text)
    if not m:
        return {"id": track_id, "name": track_id, "artist": "", "duration_ms": 0}
    data = json.loads(m.group(1))
    entity = data.get("props", {}).get("pageProps", {}).get("state", {}).get("data", {}).get("entity", {})
    return {
        "id": track_id,
        "name": entity.get("title", track_id),
        "artist": entity.get("subtitle", ""),
        "duration_ms": entity.get("duration", 0),
    }


# ─────────────────────────────────────────────────────────────────────────────
#  SongLink — resolve Spotify → Tidal / Qobuz / ISRC
# ─────────────────────────────────────────────────────────────────────────────

def _songlink_query(url_to_resolve, region="US"):
    """Query song.link for a given URL. Returns (linksByPlatform, isrc) or (None, None)."""
    api = f"https://api.song.link/v1-alpha.1/links?url={quote(url_to_resolve, safe='')}&userCountry={region}"
    try:
        r = requests.get(api, headers=HEADERS, timeout=30)
        if r.status_code != 200:
            return None, None
        data = r.json()
        links = data.get("linksByPlatform", {})
        isrc = None
        for entity in data.get("entitiesByUniqueId", {}).values():
            if entity.get("isrc"):
                isrc = entity["isrc"]
                break
        return links, isrc
    except Exception:
        return None, None


def _isrc_via_deezer_search(track_name, artist=""):
    """Search Deezer by track name to find ISRC and Deezer track ID."""
    query = f"{track_name} {artist}".strip()
    try:
        r = requests.get(
            f"https://api.deezer.com/search?q={quote(query)}&limit=1",
            headers=HEADERS, timeout=15,
        )
        if r.status_code != 200:
            return None, None
        results = r.json().get("data", [])
        if not results:
            return None, None
        deezer_id = results[0]["id"]
        # Fetch full track to get ISRC
        r2 = requests.get(f"https://api.deezer.com/track/{deezer_id}", headers=HEADERS, timeout=15)
        if r2.status_code == 200:
            track = r2.json()
            return track.get("isrc"), deezer_id
        return None, deezer_id
    except Exception:
        return None, None


def _isrc_via_deezer_isrc(isrc):
    """Look up a Deezer track by ISRC. Returns Deezer track ID or None."""
    try:
        r = requests.get(f"https://api.deezer.com/track/isrc:{isrc}", headers=HEADERS, timeout=15)
        if r.status_code == 200:
            data = r.json()
            return data.get("id")
    except Exception:
        pass
    return None


def songlink_resolve(spotify_track_id, region="US"):
    """Resolve Spotify track to Tidal/Qobuz URLs with multi-layer fallbacks.

    Strategy:
    1. Try song.link with Spotify URL directly
    2. If rate-limited: get track name from oEmbed → search Deezer → get ISRC + Deezer ID
    3. Use Deezer URL with song.link (separate rate-limit bucket) to get Tidal URL
    4. If ISRC found via Deezer, use it for Qobuz fallback
    """
    spotify_url = f"https://open.spotify.com/track/{spotify_track_id}"

    tidal_url = None
    qobuz_url = None
    isrc = None

    # ── Attempt 1: song.link with Spotify URL ────────────────────────────────
    links, isrc = _songlink_query(spotify_url, region)
    if links:
        tidal_url = links.get("tidal", {}).get("url")
        qobuz_url = links.get("qobuz", {}).get("url")
        if tidal_url or isrc:
            return {"tidal_url": tidal_url, "qobuz_url": qobuz_url, "isrc": isrc}

    # ── Attempt 2: Deezer search fallback (no rate limits) ───────────────────
    # Get track name from Spotify oEmbed (always works, no auth)
    track_name = ""
    try:
        r = requests.get(
            f"https://open.spotify.com/oembed?url={spotify_url}",
            headers=HEADERS, timeout=15,
        )
        if r.status_code == 200:
            track_name = r.json().get("title", "")
    except Exception:
        pass

    deezer_id = None
    if track_name:
        isrc, deezer_id = _isrc_via_deezer_search(track_name)

    # ── Attempt 3: song.link via Deezer URL (often works when Spotify is rate-limited)
    if deezer_id and not tidal_url:
        deezer_url = f"https://www.deezer.com/track/{deezer_id}"
        links2, isrc2 = _songlink_query(deezer_url, region)
        if links2:
            tidal_url = links2.get("tidal", {}).get("url")
            qobuz_url = qobuz_url or links2.get("qobuz", {}).get("url")
        if isrc2 and not isrc:
            isrc = isrc2

    if not tidal_url and not isrc:
        raise RuntimeError(
            "Could not resolve track on any platform. "
            "song.link rate-limited and Deezer search failed."
        )

    return {"tidal_url": tidal_url, "qobuz_url": qobuz_url, "isrc": isrc}


# ─────────────────────────────────────────────────────────────────────────────
#  Tidal download
# ─────────────────────────────────────────────────────────────────────────────

def _tidal_track_id(tidal_url):
    """Extract numeric track ID from a Tidal URL."""
    m = re.search(r"/track/(\d+)", tidal_url)
    if m:
        return m.group(1)
    return None


def _tidal_get_stream(track_id, quality="HI_RES", apis=None):
    """Try proxy APIs until one returns a stream URL or manifest."""
    apis = list(apis or TIDAL_APIS)
    random.shuffle(apis)
    last_err = None
    for api_base in apis:
        url = f"{api_base}/track/?id={track_id}&quality={quality}"
        try:
            r = requests.get(url, headers=HEADERS, timeout=20)
            if r.status_code != 200:
                last_err = f"{api_base}: HTTP {r.status_code}"
                continue
            data = r.json()

            # V2 response: { "data": { "manifest": "base64...", "manifestMimeType": "..." } }
            v2_data = data.get("data") or data.get("Data")
            if isinstance(v2_data, dict):
                manifest = v2_data.get("manifest") or v2_data.get("Manifest")
                if manifest:
                    mime = v2_data.get("manifestMimeType") or v2_data.get("ManifestMimeType") or ""
                    return {"manifest": manifest, "mime": mime}

            # V1 response: array with OriginalTrackURL
            if isinstance(data, list) and data:
                track_url = data[0].get("OriginalTrackURL") or data[0].get("originalTrackUrl")
                if track_url:
                    return {"url": track_url}

            # Direct URL field
            if isinstance(data, dict):
                for key in ("url", "Url", "URL", "OriginalTrackURL"):
                    if data.get(key):
                        return {"url": data[key]}

            last_err = f"{api_base}: unexpected response format"
        except Exception as e:
            last_err = f"{api_base}: {e}"
    raise RuntimeError(f"All Tidal APIs failed. Last: {last_err}")


def _parse_manifest(manifest_b64, mime_type):
    """Parse a Tidal manifest (BTS/JSON or DASH/XML) into download URLs."""
    raw = base64.b64decode(manifest_b64)

    # BTS (JSON) manifest
    if "vnd.tidal.bts" in mime_type or raw.strip().startswith(b"{"):
        m = json.loads(raw)
        urls = m.get("urls", [])
        if urls:
            return urls
        raise RuntimeError("BTS manifest has no urls")

    # DASH (MPD/XML) manifest
    try:
        text = raw.decode("utf-8")
        root = ET.fromstring(text)
        ns = {"mpd": "urn:mpeg:dash:schema:mpd:2011"}

        seg_tpl = root.find(".//mpd:SegmentTemplate", ns)
        if seg_tpl is None:
            # Try without namespace
            seg_tpl = root.find(".//{urn:mpeg:dash:schema:mpd:2011}SegmentTemplate")
        if seg_tpl is None:
            # Regex fallback
            init_m = re.search(r'initialization="([^"]+)"', text)
            media_m = re.search(r' media="([^"]+)"', text)
            timeline_count = len(re.findall(r'<S ', text))
            if init_m and media_m:
                urls = [init_m.group(1)]
                tpl = media_m.group(1)
                for i in range(1, timeline_count + 1):
                    urls.append(tpl.replace("$Number$", str(i)))
                return urls
            raise RuntimeError("Cannot parse DASH manifest")

        init_url = seg_tpl.get("initialization", "")
        media_tpl = seg_tpl.get("media", "")

        timeline = seg_tpl.find("mpd:SegmentTimeline", ns)
        if timeline is None:
            timeline = seg_tpl.find("{urn:mpeg:dash:schema:mpd:2011}SegmentTimeline")

        seg_count = 0
        if timeline is not None:
            for s_el in timeline:
                seg_count += 1 + int(s_el.get("r", "0"))

        urls = [init_url] if init_url else []
        for i in range(1, seg_count + 1):
            urls.append(media_tpl.replace("$Number$", str(i)))
        return urls

    except ET.ParseError:
        raise RuntimeError("Failed to parse DASH manifest XML")


def _download_segments(urls, output_path, progress_cb=None):
    """Download one or more URLs and concatenate into a single file."""
    total = len(urls)
    with open(output_path, "wb") as f:
        for i, url in enumerate(urls):
            r = requests.get(url, headers=HEADERS, timeout=60, stream=True)
            r.raise_for_status()
            for chunk in r.iter_content(8192):
                f.write(chunk)
            if progress_cb:
                progress_cb(int((i + 1) / total * 100))


def download_tidal(tidal_url, output_dir, job_id, progress_cb=None):
    """Download a track from Tidal. Returns path to the downloaded file."""
    track_id = _tidal_track_id(tidal_url)
    if not track_id:
        raise RuntimeError(f"Cannot extract Tidal track ID from: {tidal_url}")

    # Try HI_RES first, fall back to LOSSLESS
    stream = None
    for quality in ("HI_RES", "LOSSLESS"):
        try:
            stream = _tidal_get_stream(track_id, quality)
            break
        except RuntimeError:
            if quality == "LOSSLESS":
                raise

    if "url" in stream:
        # Direct URL download
        ext = ".flac"
        if ".m4a" in stream["url"] or "mp4" in stream["url"]:
            ext = ".m4a"
        tmp_path = os.path.join(output_dir, f"{job_id}_tidal{ext}")
        if progress_cb:
            progress_cb(5)
        r = requests.get(stream["url"], headers=HEADERS, timeout=300, stream=True)
        r.raise_for_status()
        total_size = int(r.headers.get("content-length", 0))
        downloaded = 0
        with open(tmp_path, "wb") as f:
            for chunk in r.iter_content(8192):
                f.write(chunk)
                downloaded += len(chunk)
                if progress_cb and total_size:
                    progress_cb(5 + int(downloaded / total_size * 90))
    elif "manifest" in stream:
        # Manifest-based download
        urls = _parse_manifest(stream["manifest"], stream.get("mime", ""))
        # Determine extension from manifest content
        ext = ".flac"
        if stream.get("mime") and "mp4" in stream["mime"]:
            ext = ".m4a"
        tmp_path = os.path.join(output_dir, f"{job_id}_tidal{ext}")
        _download_segments(urls, tmp_path, progress_cb)
    else:
        raise RuntimeError("No download URL or manifest in Tidal response")

    # Convert m4a to flac if needed
    if tmp_path.endswith(".m4a"):
        flac_path = os.path.join(output_dir, f"{job_id}_tidal.flac")
        subprocess.run(
            ["ffmpeg", "-y", "-i", tmp_path, "-vn", "-c:a", "flac", flac_path],
            capture_output=True, timeout=120,
        )
        if os.path.exists(flac_path) and os.path.getsize(flac_path) > 0:
            os.remove(tmp_path)
            tmp_path = flac_path

    # Validate duration — reject previews/clips
    duration = _get_duration(tmp_path)
    if duration and duration < MIN_TRACK_DURATION:
        os.remove(tmp_path)
        raise RuntimeError(f"Tidal returned a {duration:.0f}s preview, not the full track")

    if progress_cb:
        progress_cb(100)
    return tmp_path


# ─────────────────────────────────────────────────────────────────────────────
#  Qobuz download (fallback)
# ─────────────────────────────────────────────────────────────────────────────

def _qobuz_search_by_isrc(isrc):
    """Search Qobuz for a track by ISRC, return the Qobuz track ID."""
    url = f"https://www.qobuz.com/api.json/0.2/track/search?query={isrc}&limit=1&app_id={QOBUZ_APP_ID}"
    r = requests.get(url, headers=HEADERS, timeout=15)
    r.raise_for_status()
    data = r.json()
    tracks = data.get("tracks", {}).get("items", [])
    if tracks:
        return str(tracks[0]["id"])
    return None


def _qobuz_get_stream(qobuz_track_id, quality=27):
    """Try Qobuz mirror APIs to get a stream URL."""
    apis = list(QOBUZ_APIS)
    random.shuffle(apis)
    last_err = None
    for api_base in apis:
        try:
            if "qzz.io" in api_base:
                url = f"{api_base}{qobuz_track_id}?quality={quality}"
            else:
                url = f"{api_base}?trackId={qobuz_track_id}&quality={quality}"
            r = requests.get(url, headers=HEADERS, timeout=60)
            if r.status_code != 200:
                last_err = f"{api_base}: HTTP {r.status_code}"
                continue
            try:
                data = r.json()
            except Exception:
                last_err = f"{api_base}: non-JSON response"
                continue
            # Try nested or direct url field
            stream_url = data.get("url") or (data.get("data", {}) or {}).get("url")
            if stream_url:
                return stream_url
            last_err = f"{api_base}: no url in response"
        except Exception as e:
            last_err = f"{api_base}: {e}"

    raise RuntimeError(f"All Qobuz APIs failed. Last: {last_err}")


def download_qobuz(isrc, output_dir, job_id, progress_cb=None):
    """Download a track from Qobuz by ISRC. Returns path to the downloaded file."""
    qobuz_id = _qobuz_search_by_isrc(isrc)
    if not qobuz_id:
        raise RuntimeError(f"Track not found on Qobuz for ISRC: {isrc}")

    if progress_cb:
        progress_cb(10)

    # Try quality levels: 27 (hi-res) → 7 → 6 (lossless)
    stream_url = None
    for q in (27, 7, 6):
        try:
            stream_url = _qobuz_get_stream(qobuz_id, q)
            break
        except RuntimeError:
            if q == 6:
                raise

    if progress_cb:
        progress_cb(20)

    out_path = os.path.join(output_dir, f"{job_id}_qobuz.flac")
    r = requests.get(stream_url, headers=HEADERS, timeout=300, stream=True)
    r.raise_for_status()
    total_size = int(r.headers.get("content-length", 0))
    downloaded = 0
    with open(out_path, "wb") as f:
        for chunk in r.iter_content(8192):
            f.write(chunk)
            downloaded += len(chunk)
            if progress_cb and total_size:
                progress_cb(20 + int(downloaded / total_size * 80))

    # Validate duration — reject previews/clips
    duration = _get_duration(out_path)
    if duration and duration < MIN_TRACK_DURATION:
        os.remove(out_path)
        raise RuntimeError(f"Qobuz returned a {duration:.0f}s preview, not the full track")

    if progress_cb:
        progress_cb(100)
    return out_path


# ─────────────────────────────────────────────────────────────────────────────
#  Main download orchestrator
# ─────────────────────────────────────────────────────────────────────────────

def download_track(spotify_url, output_dir, job_id, progress_cb=None):
    """
    Download a Spotify track as FLAC via Tidal (primary) or Qobuz (fallback).
    Returns (file_path, track_info) on success.
    """
    track_id = extract_spotify_id(spotify_url)

    if progress_cb:
        progress_cb(0, "Fetching track info...")

    try:
        info = get_spotify_embed_info(track_id)
    except Exception:
        info = {"id": track_id, "name": track_id, "artist": "", "duration_ms": 0}

    if progress_cb:
        progress_cb(5, f"Resolving: {info['name']} — {info['artist']}")

    links = songlink_resolve(track_id)
    tidal_url = links.get("tidal_url")
    isrc = links.get("isrc")

    if progress_cb:
        progress_cb(10, "Downloading audio...")

    def dl_progress(pct):
        # Scale download progress to 10-95 range
        if progress_cb:
            progress_cb(10 + int(pct * 0.85), "Downloading audio...")

    errors = []

    # Try Tidal first
    if tidal_url:
        try:
            path = download_tidal(tidal_url, output_dir, job_id, dl_progress)
            if progress_cb:
                progress_cb(95, "Download complete!")
            return path, info
        except Exception as e:
            errors.append(f"Tidal: {e}")

    # Fallback to Qobuz
    if isrc:
        try:
            if progress_cb:
                progress_cb(10, "Tidal failed, trying Qobuz...")
            path = download_qobuz(isrc, output_dir, job_id, dl_progress)
            if progress_cb:
                progress_cb(95, "Download complete!")
            return path, info
        except Exception as e:
            errors.append(f"Qobuz: {e}")

    raise RuntimeError(
        f"Could not download track from any source. "
        f"{'No Tidal/Qobuz links found. ' if not tidal_url and not isrc else ''}"
        f"Errors: {'; '.join(errors)}"
    )


# ─────────────────────────────────────────────────────────────────────────────
#  Search (via Deezer — free, no auth, no rate limits)
# ─────────────────────────────────────────────────────────────────────────────

def search_tracks(query, limit=10):
    """Search for tracks by name. Returns list of results with metadata."""
    r = requests.get(
        f"https://api.deezer.com/search?q={quote(query)}&limit={limit}",
        headers=HEADERS, timeout=15,
    )
    r.raise_for_status()
    items = r.json().get("data", [])

    def fetch_isrc(item):
        try:
            detail = requests.get(
                f"https://api.deezer.com/track/{item['id']}", headers=HEADERS, timeout=10,
            ).json()
            return detail.get("isrc")
        except Exception:
            return None

    # Fetch ISRCs in parallel
    with ThreadPoolExecutor(max_workers=10) as pool:
        isrcs = list(pool.map(fetch_isrc, items))

    results = []
    for item, isrc in zip(items, isrcs):
        results.append({
            "title": item.get("title", ""),
            "artist": item.get("artist", {}).get("name", ""),
            "album": item.get("album", {}).get("title", ""),
            "cover": item.get("album", {}).get("cover_medium", ""),
            "duration": item.get("duration", 0),
            "preview": item.get("preview", ""),
            "deezer_id": item.get("id"),
            "isrc": isrc,
        })
    return results


# ─────────────────────────────────────────────────────────────────────────────
#  Download by ISRC / Deezer ID (for search results — skips Spotify resolution)
# ─────────────────────────────────────────────────────────────────────────────

def download_track_by_isrc(isrc, deezer_id, output_dir, job_id, progress_cb=None):
    """Download a track using ISRC and/or Deezer ID. Returns file path."""
    if progress_cb:
        progress_cb(5, "Resolving download source...")

    tidal_url = None
    errors = []

    # Resolve Tidal URL via Deezer → song.link
    if deezer_id:
        deezer_url = f"https://www.deezer.com/track/{deezer_id}"
        links, found_isrc = _songlink_query(deezer_url)
        if links:
            tidal_url = links.get("tidal", {}).get("url")
        if found_isrc and not isrc:
            isrc = found_isrc

    if progress_cb:
        progress_cb(10, "Downloading audio...")

    def dl_progress(pct):
        if progress_cb:
            progress_cb(10 + int(pct * 0.85), "Downloading audio...")

    # Try Tidal first
    if tidal_url:
        try:
            path = download_tidal(tidal_url, output_dir, job_id, dl_progress)
            if progress_cb:
                progress_cb(95, "Download complete!")
            return path
        except Exception as e:
            errors.append(f"Tidal: {e}")

    # Fallback to Qobuz
    if isrc:
        try:
            if progress_cb:
                progress_cb(10, "Trying Qobuz...")
            path = download_qobuz(isrc, output_dir, job_id, dl_progress)
            if progress_cb:
                progress_cb(95, "Download complete!")
            return path
        except Exception as e:
            errors.append(f"Qobuz: {e}")

    raise RuntimeError(f"Could not download from any source. Errors: {'; '.join(errors)}")

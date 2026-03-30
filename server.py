import os
import sys
import uuid
import subprocess
import threading
import re
import json
import time
from flask import Flask, request, jsonify, send_from_directory, Response
from flask_cors import CORS
from spotify_dl import download_track, download_track_by_isrc, extract_spotify_id, get_spotify_embed_info, search_tracks

app = Flask(__name__)
CORS(app)

UPLOAD_DIR = os.path.join(os.path.dirname(__file__), "uploads")
OUTPUT_DIR = os.path.join(os.path.dirname(__file__), "separated")
os.makedirs(UPLOAD_DIR, exist_ok=True)
os.makedirs(OUTPUT_DIR, exist_ok=True)

NUM_SHIFTS = 1
SEGMENT_SIZE = 7  # seconds per chunk — max for htdemucs_6s is 7.8, reduces peak RAM on CPU
jobs = {}


def find_stems(job_id):
    for model_dir in os.listdir(OUTPUT_DIR):
        model_path = os.path.join(OUTPUT_DIR, model_dir)
        if not os.path.isdir(model_path):
            continue
        for folder in os.listdir(model_path):
            if folder.startswith(job_id) and os.path.isdir(os.path.join(model_path, folder)):
                stems = {}
                for fname in os.listdir(os.path.join(model_path, folder)):
                    if fname.endswith(".wav") or fname.endswith(".mp3"):
                        stem_name = os.path.splitext(fname)[0]
                        stems[stem_name] = f"/api/stems/{job_id}/{fname}"
                return stems
    return None


def _run_demucs_sync(job_id, input_path, progress_offset=0, progress_scale=1.0):
    """Run demucs on input_path. Updates jobs[job_id] with progress.
    progress_offset/scale map demucs 0-100 into a sub-range (e.g. 40-100)."""

    proc = subprocess.Popen(
        [
            sys.executable, "-m", "demucs",
            "-n", "htdemucs_6s",
            "--shifts", str(NUM_SHIFTS),
            "--segment", str(SEGMENT_SIZE),
            "--out", OUTPUT_DIR,
            input_path,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    last_pct = 0
    shift = 0
    buffer = b""
    all_stderr_lines = []

    while True:
        char = proc.stderr.read(1)
        if not char:
            break
        if char in (b"\r", b"\n"):
            line = buffer.decode("utf-8", errors="replace").strip()
            if line:
                all_stderr_lines.append(line)
                match = re.search(r"(\d+)%\|", line)
                if match:
                    pct = int(match.group(1))
                    if pct < last_pct - 50:
                        shift += 1
                    last_pct = pct
                    overall = int((shift * 100 + pct) / NUM_SHIFTS)
                    mapped = int(progress_offset + min(overall, 99) * progress_scale)
                    jobs[job_id]["progress"] = min(mapped, 99)
                    jobs[job_id]["log"] = f"Separating — {pct}%"
                else:
                    jobs[job_id]["log"] = line[:200]
            buffer = b""
        else:
            buffer += char

    if buffer:
        last_line = buffer.decode("utf-8", errors="replace").strip()
        if last_line:
            all_stderr_lines.append(last_line)

    proc.wait()

    if proc.returncode == 0:
        stems = find_stems(job_id)
        if stems:
            jobs[job_id].update({"status": "done", "progress": 100, "stems": stems, "log": "Done!"})
        else:
            jobs[job_id].update({"status": "error", "log": "Could not find separated stems"})
    else:
        error_lines = [l for l in all_stderr_lines if not re.search(r"\d+%\|", l)]
        error_msg = "\n".join(error_lines[-5:]) if error_lines else "Unknown error"
        jobs[job_id].update({"status": "error", "log": f"Separation failed: {error_msg[:500]}"})


def run_demucs(job_id, input_path):
    jobs[job_id] = {"status": "processing", "progress": 0, "log": "Loading model..."}
    _run_demucs_sync(job_id, input_path)


@app.route("/")
def index():
    return jsonify({"status": "ok", "message": "Demucs API running. Use the React frontend at http://localhost:3000"})


@app.route("/api/separate", methods=["POST"])
def separate():
    if "file" not in request.files:
        return jsonify({"error": "No file uploaded"}), 400

    file = request.files["file"]
    if file.filename == "":
        return jsonify({"error": "Empty filename"}), 400

    job_id = str(uuid.uuid4())
    ext = os.path.splitext(file.filename)[1]
    safe_name = f"{job_id}{ext}"
    input_path = os.path.join(UPLOAD_DIR, safe_name)
    file.save(input_path)

    thread = threading.Thread(target=run_demucs, args=(job_id, input_path))
    thread.start()

    return jsonify({"job_id": job_id})


@app.route("/api/progress/<job_id>")
def progress(job_id):
    def generate():
        while True:
            if job_id not in jobs:
                yield f"data: {json.dumps({'status': 'error', 'log': 'Job not found'})}\n\n"
                break
            job = jobs[job_id]
            yield f"data: {json.dumps(job)}\n\n"
            if job["status"] in ("done", "error"):
                break
            time.sleep(0.5)

    return Response(
        generate(),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.route("/api/spotify", methods=["POST"])
def spotify_separate():
    data = request.get_json()
    url = (data or {}).get("url", "").strip()
    if not url:
        return jsonify({"error": "No Spotify URL provided"}), 400

    try:
        track_id = extract_spotify_id(url)
    except Exception:
        return jsonify({"error": "Invalid Spotify URL"}), 400

    job_id = str(uuid.uuid4())

    def run(job_id, track_id):
        def progress_cb(pct, msg=""):
            jobs[job_id]["progress"] = min(pct, 99)
            if msg:
                jobs[job_id]["log"] = msg

        jobs[job_id] = {"status": "processing", "progress": 0, "log": "Resolving Spotify track..."}
        try:
            # Phase 1: Download audio
            file_path, info = download_track(
                track_id, UPLOAD_DIR, job_id,
                progress_cb=lambda pct, msg="Downloading...": progress_cb(
                    int(pct * 0.4), msg  # 0-40% for download
                ),
            )
            # Phase 2: Run demucs on downloaded file
            jobs[job_id]["progress"] = 40
            jobs[job_id]["log"] = f"Separating: {info.get('name', '')}..."
            _run_demucs_sync(job_id, file_path, progress_offset=40, progress_scale=0.6)
        except Exception as e:
            jobs[job_id].update({"status": "error", "log": str(e)[:500]})

    thread = threading.Thread(target=run, args=(job_id, track_id))
    thread.start()
    return jsonify({"job_id": job_id})


@app.route("/api/search")
def search():
    q = request.args.get("q", "").strip()
    if not q:
        return jsonify([])
    try:
        results = search_tracks(q)
        return jsonify(results)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/separate/search", methods=["POST"])
def separate_from_search():
    """Start download + separation from a search result (using ISRC/Deezer ID)."""
    data = request.get_json() or {}
    isrc = data.get("isrc")
    deezer_id = data.get("deezer_id")
    title = data.get("title", "")
    artist = data.get("artist", "")

    if not isrc and not deezer_id:
        return jsonify({"error": "No track identifier provided"}), 400

    job_id = str(uuid.uuid4())

    def run():
        def progress_cb(pct, msg=""):
            jobs[job_id]["progress"] = min(pct, 99)
            if msg:
                jobs[job_id]["log"] = msg

        jobs[job_id] = {"status": "processing", "progress": 0, "log": f"Downloading: {title}..."}
        try:
            file_path = download_track_by_isrc(
                isrc=isrc, deezer_id=deezer_id,
                output_dir=UPLOAD_DIR, job_id=job_id,
                progress_cb=lambda pct, msg="Downloading...": progress_cb(
                    int(pct * 0.4), msg
                ),
            )
            jobs[job_id]["progress"] = 40
            jobs[job_id]["log"] = f"Separating: {title}..."
            _run_demucs_sync(job_id, file_path, progress_offset=40, progress_scale=0.6)
        except Exception as e:
            jobs[job_id].update({"status": "error", "log": str(e)[:500]})

    thread = threading.Thread(target=run)
    thread.start()
    return jsonify({"job_id": job_id})


@app.route("/api/spotify/info", methods=["POST"])
def spotify_info():
    data = request.get_json()
    url = (data or {}).get("url", "").strip()
    if not url:
        return jsonify({"error": "No URL provided"}), 400
    try:
        track_id = extract_spotify_id(url)
        info = get_spotify_embed_info(track_id)
        return jsonify(info)
    except Exception as e:
        return jsonify({"error": str(e)}), 400


@app.route("/api/stems/<job_id>/<filename>")
def get_stem(job_id, filename):
    for root, dirs, files in os.walk(OUTPUT_DIR):
        if filename in files and job_id in root:
            return send_from_directory(root, filename)
    return jsonify({"error": "Stem not found"}), 404


if __name__ == "__main__":
    app.run(debug=True, port=5000, threaded=True)

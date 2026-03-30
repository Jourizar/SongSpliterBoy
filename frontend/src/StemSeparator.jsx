import React, { useState, useRef, useCallback, useEffect } from "react";
import SpectrumAnalyzer from "./SpectrumAnalyzer";

const API_URL = "/api";

function formatDuration(seconds) {
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  return `${m}:${s.toString().padStart(2, "0")}`;
}

const STEM_LABELS = {
  vocals: "Vocals",
  drums: "Drums",
  bass: "Bass",
  guitar: "Guitar",
  piano: "Piano",
  other: "Other",
};

function StemPlayer({ name, url, onRef }) {
  const [audioEl, setAudioEl] = useState(null);

  const refCb = useCallback((el) => {
    setAudioEl(el);
    onRef(el);
  }, [onRef]);

  return (
    <div style={{
      marginBottom: "1rem",
      background: "#111",
      borderRadius: 8,
      padding: "10px 12px",
      border: "1px solid #222",
    }}>
      <div style={{
        fontWeight: 600, fontSize: 13, color: "#ddd",
        marginBottom: 6, textTransform: "capitalize",
      }}>
        {STEM_LABELS[name] || name}
      </div>
      <SpectrumAnalyzer audioEl={audioEl} stemName={name} height={64} />
      <audio
        controls
        src={url}
        ref={refCb}
        crossOrigin="anonymous"
        style={{ width: "100%", marginTop: 6, height: 32 }}
      />
    </div>
  );
}

export default function StemSeparator() {
  const [mode, setMode] = useState("search"); // "file" or "search"
  const [file, setFile] = useState(null);
  const [query, setQuery] = useState("");
  const [results, setResults] = useState([]);
  const [searching, setSearching] = useState(false);
  const [selected, setSelected] = useState(null);
  const [stems, setStems] = useState(null);
  const [loading, setLoading] = useState(false);
  const [progress, setProgress] = useState(0);
  const [log, setLog] = useState("");
  const [error, setError] = useState(null);
  const [allPlaying, setAllPlaying] = useState(false);
  const audioRefs = useRef({});
  const searchTimeout = useRef(null);

  const resetState = () => {
    setStems(null);
    setError(null);
    setAllPlaying(false);
    audioRefs.current = {};
  };

  const handleFileChange = (e) => {
    setFile(e.target.files[0]);
    resetState();
  };

  const registerAudio = useCallback((name, el) => {
    if (el) audioRefs.current[name] = el;
    else delete audioRefs.current[name];
  }, []);

  const handlePlayAll = () => {
    const players = Object.values(audioRefs.current);
    if (allPlaying) {
      players.forEach((el) => el.pause());
      setAllPlaying(false);
    } else {
      const syncTime = players[0]?.currentTime || 0;
      players.forEach((el) => {
        el.currentTime = syncTime;
        el.play();
      });
      setAllPlaying(true);
    }
  };

  // Debounced search
  useEffect(() => {
    if (!query.trim() || query.length < 2) {
      setResults([]);
      return;
    }
    clearTimeout(searchTimeout.current);
    searchTimeout.current = setTimeout(async () => {
      setSearching(true);
      try {
        const res = await fetch(`${API_URL}/search?q=${encodeURIComponent(query)}`);
        const data = await res.json();
        if (Array.isArray(data)) setResults(data);
      } catch {
        // ignore search errors
      }
      setSearching(false);
    }, 400);
    return () => clearTimeout(searchTimeout.current);
  }, [query]);

  const listenForProgress = (jobId) => {
    const eventSource = new EventSource(`${API_URL}/progress/${jobId}`);
    eventSource.onmessage = (event) => {
      const update = JSON.parse(event.data);
      setProgress(update.progress || 0);
      setLog(update.log || "");
      if (update.status === "done") {
        eventSource.close();
        setStems(update.stems);
        setLoading(false);
      } else if (update.status === "error") {
        eventSource.close();
        setError(update.log || "Separation failed");
        setLoading(false);
      }
    };
    eventSource.onerror = () => {
      eventSource.close();
      setError("Lost connection to server");
      setLoading(false);
    };
  };

  const handleFileSubmit = async (e) => {
    e.preventDefault();
    if (!file) return;
    setLoading(true);
    resetState();
    setProgress(0);
    setLog("Uploading...");
    const formData = new FormData();
    formData.append("file", file);
    try {
      const res = await fetch(`${API_URL}/separate`, { method: "POST", body: formData });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "Upload failed");
      listenForProgress(data.job_id);
    } catch (err) {
      setError(err.message);
      setLoading(false);
    }
  };

  const handleSearchSeparate = async (track) => {
    setSelected(track);
    setLoading(true);
    resetState();
    setProgress(0);
    setLog(`Downloading: ${track.title} — ${track.artist}...`);
    try {
      const res = await fetch(`${API_URL}/separate/search`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          isrc: track.isrc,
          deezer_id: track.deezer_id,
          title: track.title,
          artist: track.artist,
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "Failed to start");
      listenForProgress(data.job_id);
    } catch (err) {
      setError(err.message);
      setLoading(false);
    }
  };

  return (
    <div style={{ maxWidth: 600, margin: "2rem auto", fontFamily: "sans-serif" }}>
      <h1>Demucs Stem Separator</h1>

      {/* Mode toggle */}
      <div style={{ display: "flex", gap: 0, marginBottom: "1.5rem" }}>
        <button
          onClick={() => { setMode("search"); resetState(); setSelected(null); }}
          style={{
            flex: 1, padding: "10px 0",
            background: mode === "search" ? "#1DB954" : "#e0e0e0",
            color: mode === "search" ? "#fff" : "#333",
            border: "1px solid #ccc", borderRadius: "6px 0 0 6px",
            cursor: "pointer", fontWeight: mode === "search" ? "bold" : "normal",
          }}
        >
          Search Song
        </button>
        <button
          onClick={() => { setMode("file"); resetState(); setSelected(null); }}
          style={{
            flex: 1, padding: "10px 0",
            background: mode === "file" ? "#333" : "#e0e0e0",
            color: mode === "file" ? "#fff" : "#333",
            border: "1px solid #ccc", borderRadius: "0 6px 6px 0",
            cursor: "pointer", fontWeight: mode === "file" ? "bold" : "normal",
          }}
        >
          Upload File
        </button>
      </div>

      {/* File upload */}
      {mode === "file" && (
        <form onSubmit={handleFileSubmit}>
          <input type="file" accept="audio/*" onChange={handleFileChange} />
          <button type="submit" disabled={!file || loading} style={{ marginLeft: 8 }}>
            {loading ? "Separating\u2026" : "Separate"}
          </button>
        </form>
      )}

      {/* Search */}
      {mode === "search" && (
        <div>
          <input
            type="text"
            value={query}
            onChange={(e) => { setQuery(e.target.value); setSelected(null); }}
            placeholder="Search for a song..."
            disabled={loading}
            style={{
              width: "100%", padding: "10px 12px", fontSize: 14,
              border: "2px solid #ccc", borderRadius: 6,
              boxSizing: "border-box",
            }}
          />
          {searching && (
            <p style={{ fontSize: 13, color: "#888", margin: "8px 0 0" }}>Searching...</p>
          )}

          {/* Results */}
          {!loading && results.length > 0 && (
            <div style={{ marginTop: 8, display: "flex", flexDirection: "column", gap: 2 }}>
              {results.map((track) => (
                <button
                  key={track.deezer_id}
                  onClick={() => handleSearchSeparate(track)}
                  style={{
                    display: "flex", alignItems: "center", gap: 10,
                    padding: "8px 10px",
                    background: selected?.deezer_id === track.deezer_id ? "#1DB95418" : "#fafafa",
                    border: selected?.deezer_id === track.deezer_id
                      ? "1px solid #1DB954" : "1px solid #eee",
                    borderRadius: 6, cursor: "pointer", textAlign: "left",
                    width: "100%",
                  }}
                >
                  {track.cover && (
                    <img
                      src={track.cover}
                      alt=""
                      style={{ width: 40, height: 40, borderRadius: 4, objectFit: "cover" }}
                    />
                  )}
                  <div style={{ flex: 1, minWidth: 0 }}>
                    <div style={{
                      fontWeight: 600, fontSize: 13,
                      whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis",
                    }}>
                      {track.title}
                    </div>
                    <div style={{
                      fontSize: 12, color: "#888",
                      whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis",
                    }}>
                      {track.artist} — {track.album}
                    </div>
                  </div>
                  <span style={{ fontSize: 12, color: "#aaa", flexShrink: 0 }}>
                    {formatDuration(track.duration)}
                  </span>
                </button>
              ))}
            </div>
          )}

          {/* No results */}
          {!loading && !searching && query.length >= 2 && results.length === 0 && (
            <p style={{ fontSize: 13, color: "#888", marginTop: 8 }}>No results found</p>
          )}
        </div>
      )}

      {/* Error */}
      {error && <p style={{ color: "red" }}>{error}</p>}

      {/* Progress */}
      {loading && (
        <div style={{ marginTop: "1.5rem" }}>
          {selected && (
            <div style={{
              display: "flex", alignItems: "center", gap: 10,
              marginBottom: 12, padding: "8px 10px",
              background: "#f5f5f5", borderRadius: 6,
            }}>
              {selected.cover && (
                <img src={selected.cover} alt="" style={{ width: 48, height: 48, borderRadius: 4 }} />
              )}
              <div>
                <div style={{ fontWeight: 600, fontSize: 14 }}>{selected.title}</div>
                <div style={{ fontSize: 12, color: "#888" }}>{selected.artist}</div>
              </div>
            </div>
          )}
          <div style={{
            background: "#e0e0e0", borderRadius: 4,
            overflow: "hidden", height: 24, position: "relative",
          }}>
            <div style={{
              width: `${progress}%`, height: "100%",
              background: "#1DB954", transition: "width 0.3s ease", borderRadius: 4,
            }} />
            <span style={{
              position: "absolute", top: 0, left: 0, right: 0,
              textAlign: "center", lineHeight: "24px",
              fontSize: 13, fontWeight: "bold",
              color: progress > 50 ? "#fff" : "#333",
            }}>
              {progress}%
            </span>
          </div>
          <p style={{ fontSize: 13, color: "#666", marginTop: 8, fontFamily: "monospace" }}>
            {log}
          </p>
        </div>
      )}

      {/* Stems */}
      {stems && (
        <div style={{ marginTop: "1.5rem" }}>
          <div style={{ display: "flex", alignItems: "center", gap: 12, marginBottom: "1rem" }}>
            <h2 style={{ margin: 0 }}>Stems</h2>
            <button
              onClick={handlePlayAll}
              style={{
                padding: "6px 16px",
                background: allPlaying ? "#f44336" : "#2196f3",
                color: "#fff", border: "none", borderRadius: 4,
                cursor: "pointer", fontWeight: "bold",
              }}
            >
              {allPlaying ? "\u25A0 Stop All" : "\u25B6 Play All"}
            </button>
          </div>
          {Object.entries(stems).map(([name, url]) => (
            <StemPlayer
              key={name}
              name={name}
              url={url}
              onRef={(el) => registerAudio(name, el)}
            />
          ))}
        </div>
      )}
    </div>
  );
}

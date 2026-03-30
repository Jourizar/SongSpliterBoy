import { useRef, useEffect, useCallback } from "react";

const BAR_COUNT = 48;
const FFT_SIZE = 2048;

const STEM_COLORS = {
  vocals:  { bar: "#e74c3c", bg: "#2a1012" },
  drums:   { bar: "#f39c12", bg: "#2a2010" },
  bass:    { bar: "#3498db", bg: "#102030" },
  guitar:  { bar: "#2ecc71", bg: "#0f2a18" },
  piano:   { bar: "#9b59b6", bg: "#1e1028" },
  other:   { bar: "#1abc9c", bg: "#0f2a26" },
};
const DEFAULT_COLOR = { bar: "#95a5a6", bg: "#1a1a1a" };

// Shared AudioContext (one per page)
let sharedCtx = null;
function getAudioContext() {
  if (!sharedCtx) sharedCtx = new (window.AudioContext || window.webkitAudioContext)();
  return sharedCtx;
}

// Cache media element sources so we don't create duplicates
const sourceCache = new WeakMap();

export default function SpectrumAnalyzer({ audioEl, stemName, width = 560, height = 80 }) {
  const canvasRef = useRef(null);
  const analyserRef = useRef(null);
  const rafRef = useRef(null);
  const connectedRef = useRef(false);

  const colors = STEM_COLORS[stemName] || DEFAULT_COLOR;

  const connect = useCallback(() => {
    if (!audioEl || connectedRef.current) return;
    connectedRef.current = true;

    const ctx = getAudioContext();
    const analyser = ctx.createAnalyser();
    analyser.fftSize = FFT_SIZE;
    analyser.smoothingTimeConstant = 0.8;
    analyserRef.current = analyser;

    let source = sourceCache.get(audioEl);
    if (!source) {
      source = ctx.createMediaElementSource(audioEl);
      sourceCache.set(audioEl, source);
    }
    source.connect(analyser);
    analyser.connect(ctx.destination);
  }, [audioEl]);

  // Draw loop
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");

    function draw() {
      rafRef.current = requestAnimationFrame(draw);
      const analyser = analyserRef.current;
      const w = canvas.width;
      const h = canvas.height;

      ctx.fillStyle = colors.bg;
      ctx.fillRect(0, 0, w, h);

      if (!analyser) return;

      const bufLen = analyser.frequencyBinCount;
      const data = new Uint8Array(bufLen);
      analyser.getByteFrequencyData(data);

      const barW = (w / BAR_COUNT) - 1;
      const step = Math.floor(bufLen / BAR_COUNT);

      for (let i = 0; i < BAR_COUNT; i++) {
        // Average a range of frequency bins for each bar
        let sum = 0;
        const start = i * step;
        for (let j = start; j < start + step && j < bufLen; j++) sum += data[j];
        const avg = sum / step;

        const barH = (avg / 255) * h;
        const x = i * (barW + 1);
        const y = h - barH;

        // Gradient from dim to bright
        const alpha = 0.4 + (avg / 255) * 0.6;
        ctx.fillStyle = colors.bar;
        ctx.globalAlpha = alpha;
        ctx.fillRect(x, y, barW, barH);

        // Peak cap
        ctx.globalAlpha = 1;
        if (barH > 2) {
          ctx.fillStyle = "#fff";
          ctx.globalAlpha = 0.7;
          ctx.fillRect(x, y, barW, 2);
        }
        ctx.globalAlpha = 1;
      }

      // Subtle grid lines
      ctx.strokeStyle = "rgba(255,255,255,0.05)";
      ctx.lineWidth = 1;
      for (let y = 0; y < h; y += h / 4) {
        ctx.beginPath();
        ctx.moveTo(0, y);
        ctx.lineTo(w, y);
        ctx.stroke();
      }
    }

    draw();
    return () => cancelAnimationFrame(rafRef.current);
  }, [colors]);

  // Connect analyser when audio starts playing
  useEffect(() => {
    if (!audioEl) return;
    const onPlay = () => {
      if (sharedCtx?.state === "suspended") sharedCtx.resume();
      connect();
    };
    audioEl.addEventListener("play", onPlay);
    // If already playing
    if (!audioEl.paused) onPlay();
    return () => audioEl.removeEventListener("play", onPlay);
  }, [audioEl, connect]);

  return (
    <canvas
      ref={canvasRef}
      width={width}
      height={height}
      style={{
        width: "100%",
        height,
        borderRadius: 4,
        display: "block",
        marginTop: 4,
      }}
    />
  );
}

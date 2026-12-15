"use client";

import { useEffect, useRef, useState, type RefObject } from "react";
import type { Audio, Music } from "./useJarvis";

const NOTES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"];

function noteOf(hz: number) {
  const n = Math.round(12 * Math.log2(hz / 440)) + 69; // MIDI 번호
  return { name: NOTES[n % 12], octave: Math.floor(n / 12) - 1, midi: n };
}

const fmt = (s: number) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;

export default function MusicStage({ music, audio }: { music: Music; audio: RefObject<Audio> }) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const noteRef = useRef<HTMLDivElement>(null);
  const hzRef = useRef<HTMLDivElement>(null);
  const [now, setNow] = useState(0);

  // 재생 위치: 1.5초마다 오는 값 사이를 부드럽게 채운다
  useEffect(() => {
    const t = setInterval(() => setNow(performance.now()), 250);
    return () => clearInterval(t);
  }, []);
  const position = Math.min(
    music.duration ?? 0,
    (music.position ?? 0) + (music.playing && music.ts && now > music.ts ? (now - music.ts) / 1000 : 0),
  );

  useEffect(() => {
    const cv = canvas.current!;
    const ctx = cv.getContext("2d")!;
    let raf = 0;
    const smooth: number[] = new Array(48).fill(0);
    const peaks: number[] = new Array(48).fill(0);
    const pitchTrail: { t: number; midi: number | null; lvl: number }[] = [];
    let lastPitch = 0;

    const draw = () => {
      const dpr = window.devicePixelRatio || 1;
      const W = cv.clientWidth, H = cv.clientHeight;
      if (cv.width !== W * dpr) { cv.width = W * dpr; cv.height = H * dpr; }
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, W, H);
      const a = audio.current;
      const bands = a?.bands?.length ? a.bands : smooth;
      for (let i = 0; i < 48; i++) {
        smooth[i] += ((bands[i] ?? 0) - smooth[i]) * 0.35;
        peaks[i] = Math.max(peaks[i] - 0.008, smooth[i]);
      }
      const t = performance.now();
      if (a && t - lastPitch > 60) {
        lastPitch = t;
        pitchTrail.push({ t, midi: a.pitch ? 69 + 12 * Math.log2(a.pitch / 440) : null, lvl: a.level });
        while (pitchTrail.length && t - pitchTrail[0].t > 9000) pitchTrail.shift();
        if (a.pitch && noteRef.current && hzRef.current) {
          const n = noteOf(a.pitch);
          noteRef.current.textContent = `${n.name}${n.octave}`;
          hzRef.current.textContent = `${a.pitch.toFixed(0)} Hz`;
        }
      }

      // 1) 원형 스펙트럼 (앨범 표지 주위, 좌우 대칭)
      const cx = W * 0.32, cy = H * 0.46, R = Math.min(W, H) * 0.2;
      ctx.lineCap = "round";
      for (let i = 0; i < 96; i++) {
        const bi = i < 48 ? i : 95 - i;
        const v = smooth[bi];
        const ang = (i / 96) * Math.PI * 2 - Math.PI / 2;
        const r1 = R + 10, r2 = R + 14 + v * R * 0.9;
        ctx.strokeStyle = `hsla(${190 + v * 30}, 100%, ${55 + v * 25}%, ${0.35 + v * 0.65})`;
        ctx.lineWidth = 3;
        ctx.beginPath();
        ctx.moveTo(cx + Math.cos(ang) * r1, cy + Math.sin(ang) * r1);
        ctx.lineTo(cx + Math.cos(ang) * r2, cy + Math.sin(ang) * r2);
        ctx.stroke();
        const rp = R + 16 + peaks[bi] * R * 0.9;
        ctx.fillStyle = "rgba(200,250,255,0.7)";
        ctx.fillRect(cx + Math.cos(ang) * rp - 1, cy + Math.sin(ang) * rp - 1, 2, 2);
      }
      const lvl = Math.min(1, (a?.level ?? 0) * 10);
      ctx.strokeStyle = `rgba(120,230,255,${0.25 + lvl * 0.6})`;
      ctx.lineWidth = 1.5;
      ctx.beginPath(); ctx.arc(cx, cy, R + 6 + lvl * 8, 0, Math.PI * 2); ctx.stroke();

      // 2) 오른쪽: 막대 스펙트럼 (저음 → 고음)
      const bx = W * 0.58, bw = W * 0.38, by = H * 0.6, bh = H * 0.19;
      const w = bw / 48;
      for (let i = 0; i < 48; i++) {
        const v = smooth[i];
        const g = ctx.createLinearGradient(0, by, 0, by - bh);
        g.addColorStop(0, "rgba(0,140,255,0.9)");
        g.addColorStop(1, "rgba(160,255,255,0.95)");
        ctx.fillStyle = g;
        ctx.fillRect(bx + i * w + 1, by - v * bh, w - 2, v * bh);
        ctx.fillStyle = "rgba(220,255,255,0.8)";
        ctx.fillRect(bx + i * w + 1, by - peaks[i] * bh - 3, w - 2, 2);
        ctx.fillStyle = "rgba(0,160,255,0.18)"; // 반사
        ctx.fillRect(bx + i * w + 1, by + 4, w - 2, v * bh * 0.15);
      }
      ctx.fillStyle = "rgba(140,220,255,0.6)";
      ctx.font = "10px var(--font-hud), monospace";
      ["60Hz", "250", "1k", "4k", "7.5k"].forEach((l, i) => ctx.fillText(l, bx + (i / 4) * (bw - 24), by + bh * 0.15 + 16));

      // 3) 아래: 음 높이 궤적 (최근 9초, C2~C7)
      const px = W * 0.06, pw = W * 0.9, py = H * 0.74, ph = H * 0.13;
      const lo = 36, hi = 96;
      ctx.strokeStyle = "rgba(80,180,255,0.15)";
      ctx.lineWidth = 1;
      ctx.fillStyle = "rgba(120,200,255,0.5)";
      for (let m = lo; m <= hi; m += 12) {
        const y = py + ph - ((m - lo) / (hi - lo)) * ph;
        ctx.beginPath(); ctx.moveTo(px, y); ctx.lineTo(px + pw, y); ctx.stroke();
        ctx.fillText(`C${m / 12 - 1}`, px - 22, y + 3);
      }
      ctx.strokeStyle = "rgba(150,250,255,0.95)";
      ctx.lineWidth = 2;
      ctx.shadowColor = "#5ff"; ctx.shadowBlur = 8;
      ctx.beginPath();
      let pen = false;
      for (const p of pitchTrail) {
        const x = px + pw - ((t - p.t) / 9000) * pw;
        if (p.midi == null || p.midi < lo || p.midi > hi) { pen = false; continue; }
        const y = py + ph - ((p.midi - lo) / (hi - lo)) * ph;
        if (pen) ctx.lineTo(x, y); else ctx.moveTo(x, y);
        pen = true;
      }
      ctx.stroke();
      ctx.shadowBlur = 0;

      raf = requestAnimationFrame(draw);
    };
    raf = requestAnimationFrame(draw);
    return () => cancelAnimationFrame(raf);
  }, [audio]);

  const pct = music.duration ? (position / music.duration) * 100 : 0;
  return (
    <div className="musicstage">
      <canvas ref={canvas} className="music-canvas" />
      <div className={`album ${music.playing ? "spinning" : ""}`}>
        {music.art ? <img src={music.art} alt="" /> : <div className="album-empty">♪</div>}
      </div>
      <div className="track">
        <div className="tag">{music.playing ? "NOW PLAYING" : "PAUSED"} · AUDIO ANALYSIS</div>
        <div className="track-title">{music.title || "—"}</div>
        <div className="track-artist">{music.artist}</div>
        {music.album && <div className="track-album">{music.album}</div>}
        <div className="pitch">
          <div className="pitch-label">PITCH</div>
          <div ref={noteRef} className="pitch-note">—</div>
          <div ref={hzRef} className="pitch-hz" />
        </div>
      </div>
      {!!music.duration && (
        <div className="progress">
          <span>{fmt(position)}</span>
          <div className="bar"><i style={{ width: `${pct}%` }} /></div>
          <span>{fmt(music.duration)}</span>
        </div>
      )}
      <div className="corner tl" /><div className="corner tr" /><div className="corner bl" /><div className="corner br" />
    </div>
  );
}

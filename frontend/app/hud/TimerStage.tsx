"use client";

import { useEffect, useState } from "react";
import type { Timers } from "./useJarvis";

const pad = (n: number) => String(Math.floor(n)).padStart(2, "0");

function clock(sec: number, centis = false) {
  sec = Math.max(0, sec);
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = Math.floor(sec % 60);
  const base = h ? `${h}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
  return centis ? `${base}.${pad((sec * 100) % 100)}` : base;
}

export default function TimerStage({ timers, fired }: { timers: Timers; fired: { label: string; ts: number } | null }) {
  const [now, setNow] = useState(() => Date.now() / 1000);
  useEffect(() => {
    let raf = 0;
    const tick = () => { setNow(Date.now() / 1000); raf = requestAnimationFrame(tick); };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, []);

  const sw = timers.stopwatch;
  const swTime = sw.elapsed + (sw.running ? now - sw.started : 0);
  const showSw = sw.running || sw.elapsed > 0;
  const flashing = fired && Date.now() - fired.ts < 8000;
  const list = timers.timers;
  const C = 2 * Math.PI * 88;

  return (
    <div className={`timerstage ${flashing ? "flash" : ""}`}>
      <header className="ts-head">
        <span className="tag">CHRONO</span>
        <span className="ts-q">타이머 · 알람 · 스톱워치</span>
      </header>

      <div className="chrono-grid">
        <section className="chrono-timers">
          {list.length === 0 && !flashing && <div className="ts-none">진행 중인 타이머가 없습니다</div>}
          {flashing && (
            <div className="chrono-fired">
              <span className="tag warn">TIME UP</span>
              <b>{fired!.label}</b>
            </div>
          )}
          {list.map((t, i) => {
            const left = t.ends - now;
            const k = t.total > 0 ? Math.max(0, Math.min(1, left / t.total)) : 0;
            const big = i === 0;
            return (
              <div key={t.id} className={`chrono-timer ${big ? "big" : ""} ${left < 10 ? "ending" : ""}`}>
                <svg viewBox="-100 -100 200 200">
                  <circle r="96" className="ct-ticks" />
                  <circle r="88" className="cr-track" />
                  <circle r="88" className="cr-sec" strokeDasharray={`${k * C} ${C}`} transform="rotate(-90)" />
                  <text y={big ? 10 : 12} className="ct-time">{clock(left)}</text>
                  <text y={big ? 36 : 42} className="ct-label">
                    {t.kind === "alarm" ? `알람 ${new Date(t.ends * 1000).toTimeString().slice(0, 5)}` : "타이머"}
                  </text>
                </svg>
                <span className="ct-name">{t.label || (t.kind === "alarm" ? "알람" : "타이머")} <small>#{t.id}</small></span>
              </div>
            );
          })}
        </section>

        <section className={`chrono-sw ${showSw ? "" : "idle"}`}>
          <div className="ts-sub">STOPWATCH · {sw.running ? "RUNNING" : showSw ? "PAUSED" : "READY"}</div>
          <div className={`sw-time ${sw.running ? "running" : ""}`}>{clock(swTime, true)}</div>
          <div className="sw-bar"><i style={{ width: `${(swTime % 60) / 0.6}%` }} /></div>
          <ol className="sw-laps">
            {sw.laps.map((lap, i) => (
              <li key={i}>
                <span>LAP {pad(i + 1)}</span>
                <b>{clock(lap, true)}</b>
                <em>+{clock(lap - (sw.laps[i - 1] ?? 0), true)}</em>
              </li>
            )).reverse()}
          </ol>
          {!showSw && <div className="ts-none">&quot;스톱워치 시작&quot;이라고 말해 보세요</div>}
        </section>
      </div>
      <div className="corner tl" /><div className="corner tr" /><div className="corner bl" /><div className="corner br" />
    </div>
  );
}

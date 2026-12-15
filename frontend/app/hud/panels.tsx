"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";
import type { Exchange, Step, Timers, Today } from "./useJarvis";

const WEEK = ["일요일", "월요일", "화요일", "수요일", "목요일", "금요일", "토요일"];
const WEEK_EN = ["SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT"];

export function useClock() {
  const [now, setNow] = useState<Date | null>(null);
  useEffect(() => {
    setNow(new Date());
    const t = setInterval(() => setNow(new Date()), 1000);
    return () => clearInterval(t);
  }, []);
  return now;
}

export function Panel({ title, code, children, className = "" }: { title: string; code?: string; children: ReactNode; className?: string }) {
  return (
    <section className={`panel ${className}`}>
      <header>
        <span className="p-title">{title}</span>
        {code && <span className="p-code">{code}</span>}
      </header>
      <div className="p-body">{children}</div>
    </section>
  );
}

/* 상단 날짜 눈금자 (01~말일, 오늘 강조) */
export function TopRuler({ now }: { now: Date | null }) {
  const days = now ? new Date(now.getFullYear(), now.getMonth() + 1, 0).getDate() : 31;
  const today = now?.getDate() ?? 0;
  return (
    <div className="ruler">
      {Array.from({ length: days }, (_, i) => (
        <span key={i} className={i + 1 === today ? "today" : ""}>{String(i + 1).padStart(2, "0")}</span>
      ))}
    </div>
  );
}

/* 큰 원형 날짜 + 시계 */
export function ClockPanel({ now }: { now: Date | null }) {
  if (!now) return <div className="clock" />;
  const sec = now.getSeconds();
  const C = 2 * Math.PI * 62;
  return (
    <div className="clock">
      <svg viewBox="-80 -80 160 160" className="clock-ring">
        <circle r="74" className="cr-outer" />
        <circle r="62" className="cr-track" />
        <circle r="62" className="cr-sec" strokeDasharray={`${(sec / 60) * C} ${C}`} transform="rotate(-90)" />
        <circle r="52" className="cr-inner" />
      </svg>
      <div className="clock-face">
        <div className="c-month">{now.getMonth() + 1}월</div>
        <div className="c-day">{String(now.getDate()).padStart(2, "0")}</div>
        <div className="c-week">{WEEK_EN[now.getDay()]}</div>
      </div>
      <div className="clock-side">
        <div className="c-weekday">{WEEK[now.getDay()]}</div>
        <div className="c-time">
          {String(now.getHours()).padStart(2, "0")}:{String(now.getMinutes()).padStart(2, "0")}
          <small>{String(sec).padStart(2, "0")}</small>
        </div>
        <div className="c-year">{now.getFullYear()} · KST</div>
      </div>
    </div>
  );
}

function Bar({ label, value, unit = "%", warn = 85 }: { label: string; value: number | null | undefined; unit?: string; warn?: number }) {
  const v = value ?? 0;
  return (
    <div className={`bar-row ${v >= warn ? "warn" : ""}`}>
      <span className="b-label">{label}</span>
      <div className="b-track"><i style={{ width: `${Math.min(100, v)}%` }} /></div>
      <span className="b-val">{value == null ? "--" : `${Math.round(v)}${unit}`}</span>
    </div>
  );
}

/* 시스템 진단: CPU 기록 그래프 + 막대 + 네트워크 */
export function SystemPanel({ system }: { system: any }) {
  const hist = useRef<number[]>([]);
  if (system && hist.current[hist.current.length - 1] !== system.ts) {
    hist.current = [...hist.current.slice(-59), system.cpu];
  }
  const pts = hist.current.map((v, i) => `${(i / 59) * 200},${40 - (v / 100) * 38}`).join(" ");
  return (
    <Panel title="SYSTEM DIAGNOSTICS" code="SYS-01">
      <svg viewBox="0 0 200 42" className="spark" preserveAspectRatio="none">
        <polyline points={pts} />
      </svg>
      <Bar label="CPU" value={system?.cpu} />
      <Bar label="RAM" value={system?.ram} />
      <Bar label="DISK" value={system?.disk_used} />
      <Bar label="PWR" value={system?.battery} warn={101} />
      <div className="net">
        <div><span>▲ UP</span><b>{fmtRate(system?.up_kbs)}</b></div>
        <div><span>▼ DOWN</span><b>{fmtRate(system?.down_kbs)}</b></div>
        <div><span>UPTIME</span><b>{system ? `${system.uptime_h}h` : "--"}</b></div>
        <div><span>PROC</span><b>{system?.processes ?? "--"}</b></div>
      </div>
      {system?.health && (
        <div className="health">
          <div className="h-row">
            <span>SELF-CHECK {system.health.at}</span>
            <b><i className="ok" />{system.health.ok}<i className="warn" />{system.health.warn}<i className="bad" />{system.health.bad}</b>
          </div>
          {system.health.issues.map((x: any) => (
            <div key={x.name} className={`h-issue ${x.status}`}><i className={x.status} />{x.name}</div>
          ))}
        </div>
      )}
    </Panel>
  );
}

const fmtRate = (k?: number) => (k == null ? "--" : k > 1024 ? `${(k / 1024).toFixed(1)} MB/s` : `${k.toFixed(0)} KB/s`);

/* 날씨 위젯 */
export function WeatherPanel({ weather }: { weather: any }) {
  const now = weather?.now;
  const C = 2 * Math.PI * 34;
  const pct = now ? Math.max(0, Math.min(1, (now.temp + 15) / 50)) : 0;
  return (
    <Panel title="ATMOSPHERE" code={weather?.place ?? "WX"}>
      <div className="wx">
        <svg viewBox="-44 -44 88 88" className="wx-ring">
          <circle r="40" className="cr-outer" />
          <circle r="34" className="cr-track" />
          <circle r="34" className="cr-sec" strokeDasharray={`${pct * C} ${C}`} transform="rotate(-90)" />
          <text y="7" className="wx-temp">{now ? `${Math.round(now.temp)}°` : "--"}</text>
        </svg>
        <div className="wx-info">
          <div className="wx-sky">{now?.sky ?? "수신 대기"}</div>
          <div>체감 {now ? `${Math.round(now.feels_like)}°` : "--"} · 습도 {now?.humidity ?? "--"}%</div>
          <div>
            미세 <b className={`g-${weather?.fine_dust?.pm10_grade}`}>{weather?.fine_dust?.pm10_grade ?? "--"}</b>
            {" · "}초미세 <b className={`g-${weather?.fine_dust?.pm2_5_grade}`}>{weather?.fine_dust?.pm2_5_grade ?? "--"}</b>
          </div>
        </div>
      </div>
      {weather?.daily && (
        <div className="wx-days">
          {weather.daily.slice(0, 3).map((d: any, i: number) => (
            <div key={d.date}>
              <span>{i === 0 ? "오늘" : i === 1 ? "내일" : WEEK[new Date(d.date).getDay()].slice(0, 1)}</span>
              <b>{Math.round(d.max)}° / {Math.round(d.min)}°</b>
              <small>{d.sky} · ☂{d.rain_chance}%</small>
            </div>
          ))}
        </div>
      )}
    </Panel>
  );
}

/* 생각 과정: 단계별 진행 */
export function ProcessPanel({ steps, question }: { steps: Step[]; question: string }) {
  return (
    <Panel title="PROCESS" code="AI-CORE">
      {question && <div className="proc-q">“{question}”</div>}
      <ol className="proc">
        {steps.length === 0 && <li className="idle">대기 중</li>}
        {steps.map((s, i) => (
          <li key={s.id} className={s.done ? "done" : "active"}>
            <span className="idx">{String(i + 1).padStart(2, "0")}</span>
            <span className="lbl">{s.label}</span>
            <span className="st">{s.done ? "OK" : "···"}</span>
          </li>
        ))}
      </ol>
    </Panel>
  );
}

export function LogPanel({ log }: { log: Exchange[] }) {
  return (
    <Panel title="COMM LOG" code={`${log.length}`} className="grow">
      <ul className="log">
        {log.length === 0 && <li className="idle">기록 없음</li>}
        {log.map((x) => (
          <li key={x.ts}>
            <time>{new Date(x.ts).toLocaleTimeString("ko-KR", { hour: "2-digit", minute: "2-digit" })}</time>
            <p className="q">{x.q}</p>
            <p className="a">{x.a}</p>
          </li>
        ))}
      </ul>
    </Panel>
  );
}

/* 하단 모듈: 사용 중인 기능이 빛난다 */
const MODULES: [string, string, ReactNode][] = [
  ["voice", "VOICE", <path key="v" d="M-4 -10 h8 v14 a4 4 0 0 1 -8 0 z M-10 2 a10 10 0 0 0 20 0 M0 12 v5" />],
  ["web", "WEB", <g key="w"><circle r="11" /><path d="M-11 0 h22 M0 -11 c-7 7 -7 15 0 22 c7 -7 7 -15 0 -22" /></g>],
  ["map", "GEO", <path key="m" d="M0 13 c-8 -9 -11 -13 -11 -18 a11 11 0 0 1 22 0 c0 5 -3 9 -11 18 z M0 -9 a4 4 0 1 0 0.1 0" />],
  ["calendar", "CAL", <g key="c"><rect x="-11" y="-9" width="22" height="20" rx="2" /><path d="M-11 -3 h22 M-5 -13 v6 M5 -13 v6" /></g>],
  ["mail", "MAIL", <g key="ml"><rect x="-12" y="-8" width="24" height="17" rx="2" /><path d="M-12 -7 l12 9 l12 -9" /></g>],
  ["music", "AUDIO", <path key="mu" d="M-6 9 a4 4 0 1 1 0 -0.1 M-2 9 v-20 l12 -3 v18 M10 4 a4 4 0 1 1 0 -0.1" />],
  ["tasks", "TASKS", <path key="t" d="M-11 -8 l3 3 l5 -6 M-11 3 l3 3 l5 -6 M2 -6 h10 M2 5 h10" />],
  ["timer", "TIMER", <g key="ti"><circle r="11" cy="2" /><path d="M0 2 v-6 M0 2 l4 3 M-4 -13 h8" /></g>],
  ["memory", "MEMORY", <path key="me" d="M-9 -10 h18 v20 h-18 z M-5 -10 v-3 M0 -10 v-3 M5 -10 v-3 M-5 10 v3 M0 10 v3 M5 10 v3 M-4 -4 h8 v8 h-8 z" />],
  ["system", "SYSTEM", <g key="s"><circle r="5" /><path d="M0 -12 v4 M0 8 v4 M-12 0 h4 M8 0 h4 M-8.5 -8.5 l3 3 M5.5 5.5 l3 3 M-8.5 8.5 l3 -3 M5.5 -5.5 l3 -3" /></g>],
];

export function Dock({ modules, voiceActive, musicPlaying }: { modules: Record<string, number>; voiceActive: boolean; musicPlaying: boolean }) {
  const [now, setNow] = useState(0);
  useEffect(() => {
    setNow(Date.now());
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, []);
  return (
    <nav className="dock">
      {MODULES.map(([id, label, icon]) => {
        const on = (id === "voice" && voiceActive) || (id === "music" && musicPlaying) || now - (modules[id] ?? 0) < 20000;
        return (
          <div key={id} className={`mod ${on ? "on" : ""}`}>
            <svg viewBox="-30 -30 60 60">
              <circle r="27" className="m-outer" />
              <circle r="22" className="m-inner" strokeDasharray="4 3" />
              <g className="m-icon">{icon}</g>
            </svg>
            <span>{label}</span>
          </div>
        );
      })}
    </nav>
  );
}

/* 오늘 요약: 다음 일정 · 남은 할 일 · 진행 중 타이머 */
export function TodayPanel({ today, timers, clock }: { today: Today | null; timers: Timers; clock: Date | null }) {
  const now = clock?.getTime() ?? 0; // 서버 렌더링 중에는 시각을 읽지 않는다 (Next 16 규칙)
  const next = today?.events?.find((e) => !e.all_day && new Date(e.end).getTime() > now);
  const open = (today?.tasks ?? []).filter((t) => t.status !== "completed");
  const t0 = timers.timers[0];
  const left = t0 ? Math.max(0, t0.ends - now / 1000) : 0;
  return (
    <Panel title="TODAY" code={today?.connected === false ? "OFFLINE" : `${open.length} OPEN`}>
      {today?.connected === false ? (
        <div className="idle">Google 미연결</div>
      ) : (
        <div className="today">
          <div className="td-row">
            <span>NEXT</span>
            {next ? (
              <b>
                {new Date(next.start).toTimeString().slice(0, 5)} {next.title}
              </b>
            ) : (
              <b className="dim">남은 일정 없음</b>
            )}
          </div>
          <ul className="td-tasks">
            {open.slice(0, 3).map((t) => <li key={t.id}>▢ {t.title}</li>)}
            {open.length > 3 && <li className="dim">외 {open.length - 3}건</li>}
            {open.length === 0 && <li className="dim">남은 할 일 없음</li>}
          </ul>
          {(t0 || timers.stopwatch.running) && (
            <div className="td-row timer">
              <span>CHRONO</span>
              <b>
                {t0 ? `${t0.label || "타이머"} ${Math.floor(left / 60)}:${String(Math.floor(left % 60)).padStart(2, "0")}` : "스톱워치 작동 중"}
              </b>
            </div>
          )}
        </div>
      )}
    </Panel>
  );
}

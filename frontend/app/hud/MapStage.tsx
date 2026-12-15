"use client";

import { useEffect, useRef, useState } from "react";
import { createGeo, type Geo, type LngLat, type Pin } from "./geo";
import type { MapEvent } from "./useJarvis";

type Card =
  | { type: "weather"; d: MapEvent }
  | { type: "route"; d: MapEvent }
  | { type: "places"; d: MapEvent }
  | { type: "subway"; d: MapEvent }
  | { type: "here"; d: MapEvent }
  | { type: "spot"; d: MapEvent };

const KOREA: LngLat = [127.6, 36.3];
// 오른쪽 결과 카드에 가리지 않게 대상을 화면 중심보다 왼쪽에 둔다
const OFFSET: [number, number] = [-170, 10];
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

function markerEl(role: string, label: string, index?: number) {
  const el = document.createElement("div");
  el.className = `mk mk-${role}`;
  el.innerHTML =
    `<div class="mk-ring"></div><div class="mk-ring r2"></div><div class="mk-dot">${index ?? ""}</div>` +
    `<div class="mk-label">${label.replace(/</g, "&lt;")}</div>`;
  return el;
}

export default function MapStage({ events }: { events: MapEvent[] }) {
  const box = useRef<HTMLDivElement>(null);
  const geo = useRef<Geo | null>(null);
  const ready = useRef<Promise<Geo | null> | null>(null);
  const pins = useRef<Pin[]>([]);
  const done = useRef(0); // 재생한 이벤트 수
  const gen = useRef(0); // 장면 번호 (새 질문이면 증가해서 이전 애니메이션 중단)
  const queue = useRef<Promise<void>>(Promise.resolve());
  const carRaf = useRef(0);
  const [engine, setEngine] = useState("");
  const [title, setTitle] = useState("");
  const [steps, setSteps] = useState<{ label: string; done: boolean }[]>([]);
  const [card, setCard] = useState<Card | null>(null);

  useEffect(() => {
    let dead = false;
    // 마운트마다 새 컨테이너 (개발 모드의 이중 마운트에서 이전 지도 정리가 새 지도를 지우지 않게)
    const el = document.createElement("div");
    el.className = "hudmap-inner";
    box.current!.appendChild(el);
    ready.current = createGeo(el, [126.978, 37.566], 10.5).then((g) => {
      if (dead) { g.destroy(); el.remove(); return null; }
      geo.current = g;
      setEngine(g.engine);
      return g;
    });
    return () => {
      dead = true;
      cancelAnimationFrame(carRaf.current);
      geo.current?.destroy();
      geo.current = null;
      if (ready.current) ready.current.then(() => el.remove()); else el.remove();
    };
  }, []);

  // 새 이벤트가 오면 순서대로 재생 대기열에 넣는다
  useEffect(() => {
    if (events.length < done.current || (events[0]?.kind === "start" && done.current > 0 && events.length === 1)) {
      reset();
    }
    const fresh = events.slice(done.current);
    done.current = events.length;
    const g = gen.current;
    for (const ev of fresh) {
      queue.current = queue.current.then(() => (g === gen.current ? play(ev, g) : undefined)).catch(() => {});
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [events]);

  function reset() {
    gen.current++;
    done.current = 0;
    queue.current = Promise.resolve();
    cancelAnimationFrame(carRaf.current);
    pins.current.forEach((p) => p.remove());
    pins.current = [];
    geo.current?.route([]);
    setSteps([]);
    setCard(null);
    setTitle("");
  }

  const step = (label: string) =>
    setSteps((s) => [...s.map((x) => ({ ...x, done: true })), { label, done: false }]);

  async function play(ev: MapEvent, g: number) {
    const m = await ready.current;
    if (!m || g !== gen.current) return;
    const alive = () => g === gen.current;
    const pin = (el: HTMLElement, p: LngLat) => { const x = m.pin(el, p); pins.current.push(x); return x; };

    switch (ev.kind) {
      case "start": {
        setTitle(ev.title);
        step("좌표계 초기화 · 위성 링크");
        if (m.zoom() > 8) {
          m.fly(KOREA, 6.4, { duration: 1100 });
          await sleep(1000);
        }
        break;
      }
      case "locate": {
        step(`${ev.role === "origin" ? "출발지" : ev.role === "destination" ? "도착지" : ev.role === "me" ? "현재 위치" : "위치"} 확인 · ${ev.label}`);
        m.fly([ev.lon, ev.lat], ev.role === "target" ? 13.2 : 12, { pitch: 35, duration: 1900, offset: OFFSET });
        await sleep(1500);
        if (!alive()) return;
        pin(markerEl(ev.role, ev.label), [ev.lon, ev.lat]);
        await sleep(600);
        break;
      }
      case "weather": {
        step("기상·대기질 데이터 수신");
        pin(Object.assign(document.createElement("div"), { className: "radar" }), [ev.lon, ev.lat]);
        await sleep(700);
        if (!alive()) return;
        setCard({ type: "weather", d: ev });
        m.drift({ bearing: 25, pitch: 55, zoom: 12.4, duration: 7000, offset: OFFSET });
        step(`분석 완료 · ${ev.sky} ${Math.round(ev.temp)}°`);
        break;
      }
      case "places": {
        const items: any[] = ev.items ?? [];
        step(`장소 탐색 · ${items.length}곳 발견`);
        if (!items.length) break;
        m.fit(items.map((p) => [p.lon, p.lat] as LngLat), { top: 90, bottom: 90, left: 70, right: 380 }, { maxZoom: 16, pitch: 40 });
        await sleep(1300);
        for (let i = 0; i < items.length && alive(); i++) {
          const p = items[i];
          pin(markerEl("place", p.name, i + 1), [p.lon, p.lat]);
          await sleep(260);
        }
        setCard({ type: "places", d: ev });
        break;
      }
      case "route": {
        step(ev.mode === "transit" ? "대중교통 경로 탐색 · ODsay" : "최적 경로 계산 · 실시간 교통 반영");
        const path: LngLat[] = ev.path ?? [];
        if (path.length < 2) break;
        m.fit(path, { top: 90, bottom: 110, left: 70, right: 380 }, { pitch: 30 });
        await sleep(1500);
        const t0 = performance.now();
        const DRAW = 2600;
        // 경로가 그려지는 애니메이션
        await new Promise<void>((resolve) => {
          const tick = () => {
            if (!alive()) return resolve();
            const k = Math.min(1, (performance.now() - t0) / DRAW);
            const n = Math.max(2, Math.floor(path.length * (1 - Math.pow(1 - k, 2))));
            m.route(path.slice(0, n));
            if (k < 1) requestAnimationFrame(tick);
            else resolve();
          };
          requestAnimationFrame(tick);
        });
        if (!alive()) return;
        // 경로를 따라 계속 달리는 점
        const car = pin(Object.assign(document.createElement("div"), { className: "car" }), path[0]);
        const c0 = performance.now();
        const run = () => {
          const k = ((performance.now() - c0) / 6000) % 1;
          car.move(path[Math.floor(k * (path.length - 1))]);
          carRaf.current = requestAnimationFrame(run);
        };
        carRaf.current = requestAnimationFrame(run);
        step(`도착 예상 · ${ev.minutes}분 (${ev.km}km)`);
        setCard({ type: "route", d: ev });
        break;
      }
      case "here": {
        step(`위치 확정 · 오차 ±${ev.accuracy}m`);
        pin(Object.assign(document.createElement("div"), { className: "radar me" }), [ev.lon, ev.lat]);
        setCard({ type: "here", d: ev });
        m.drift({ zoom: 15, pitch: 45, bearing: 20, duration: 5000, offset: OFFSET });
        break;
      }
      case "spot": {
        step(`위치 확정 · ${ev.category || "주소"}`);
        setCard({ type: "spot", d: ev });
        m.drift({ zoom: ev.zoom ?? 16, pitch: 45, bearing: 15, duration: 5000, offset: OFFSET });
        break;
      }
      case "subway": {
        step("열차 위치 수신");
        await sleep(500);
        setCard({ type: "subway", d: ev });
        m.drift({ bearing: -20, pitch: 50, duration: 6000, offset: OFFSET });
        break;
      }
    }
  }

  return (
    <div className="mapstage">
      <div ref={box} className="hudmap" />
      <div className="map-grid" />
      <div className="map-scan" />
      <div className="map-head">
        <span className="tag">GEO-INTEL{engine === "kakao" ? " · KAKAO" : ""}</span>
        <span className="map-title">{title || "위치 분석"}</span>
      </div>
      <ol className="map-steps">
        {steps.map((s, i) => (
          <li key={i} className={s.done ? "done" : "active"}>
            <span className="idx">{String(i + 1).padStart(2, "0")}</span>
            {s.label}
          </li>
        ))}
      </ol>
      {card && <MapCard card={card} />}
      <div className="corner tl" /><div className="corner tr" /><div className="corner bl" /><div className="corner br" />
    </div>
  );
}

function MapCard({ card }: { card: Card }) {
  const d = card.d;
  if (card.type === "weather") {
    const hours: any[] = d.hours ?? [];
    const temps = hours.map((h) => h.temp);
    const lo = Math.min(...temps, d.temp) - 1;
    const hi = Math.max(...temps, d.temp) + 1;
    return (
      <div className="map-card">
        <div className="mc-head">ATMOSPHERIC · {d.place}</div>
        <div className="mc-big">{Math.round(d.temp)}<small>°C</small></div>
        <div className="mc-sub">{d.sky} · 체감 {Math.round(d.feels)}°</div>
        <div className="mc-grid">
          <span>습도</span><b>{d.humidity}%</b>
          <span>바람</span><b>{d.wind} km/h</b>
          <span>미세먼지</span><b className={`g-${d.pm10}`}>{d.pm10}</b>
          <span>초미세먼지</span><b className={`g-${d.pm25}`}>{d.pm25}</b>
        </div>
        {hours.length > 1 && (
          <svg className="mc-chart" viewBox="0 0 300 70">
            <polyline
              points={hours.map((h, i) => `${15 + (i * 270) / (hours.length - 1)},${60 - ((h.temp - lo) / (hi - lo)) * 45}`).join(" ")}
            />
            {hours.map((h, i) => (
              <g key={i} transform={`translate(${15 + (i * 270) / (hours.length - 1)},0)`}>
                <circle cy={60 - ((h.temp - lo) / (hi - lo)) * 45} r="3" />
                <text y="69">{h.time}</text>
                <text y={52 - ((h.temp - lo) / (hi - lo)) * 45} className="v">{Math.round(h.temp)}°</text>
              </g>
            ))}
          </svg>
        )}
      </div>
    );
  }
  if (card.type === "route") {
    return (
      <div className="map-card">
        <div className="mc-head">{d.mode === "transit" ? "ROUTE · TRANSIT" : "ROUTE · LIVE TRAFFIC"}</div>
        <div className="mc-route"><span>{d.origin}</span><i /> <span>{d.destination}</span></div>
        <div className="mc-big">{d.minutes}<small>분</small></div>
        {d.mode === "transit" ? (
          <>
            <div className="mc-grid">
              <span>요금</span><b>{Number(d.fare).toLocaleString()}원</b>
              <span>환승</span><b>{d.transfers}회</b>
            </div>
            <ol className="mc-list">
              {(d.steps ?? []).filter((t: string) => !t.startsWith("도보")).map((t: string, i: number) => (
                <li key={i} style={{ animationDelay: `${i * 0.12}s` }}><em>{i + 1}</em><span>{t}</span></li>
              ))}
            </ol>
          </>
        ) : (
        <div className="mc-grid">
          <span>거리</span><b>{d.km} km</b>
          <span>택시비</span><b>{Number(d.fare).toLocaleString()}원</b>
          <span>통행료</span><b>{Number(d.toll).toLocaleString()}원</b>
        </div>
        )}
      </div>
    );
  }
  if (card.type === "places") {
    return (
      <div className="map-card">
        <div className="mc-head">LOCATIONS · {d.items.length}</div>
        <ol className="mc-list">
          {d.items.map((p: any, i: number) => (
            <li key={i} style={{ animationDelay: `${i * 0.12}s` }}>
              <em>{i + 1}</em>
              <span>{p.name}<small>{p.category}</small></span>
              {p.distance != null && <b>{p.distance >= 1000 ? `${(p.distance / 1000).toFixed(1)}km` : `${p.distance}m`}</b>}
            </li>
          ))}
        </ol>
      </div>
    );
  }
  if (card.type === "spot") {
    return (
      <div className="map-card">
        <div className="mc-head">LOCATION{d.category ? ` · ${d.category}` : ""}</div>
        <div className="mc-sub" style={{ fontSize: 20 }}>{d.name}</div>
        <div className="mc-grid">
          {d.address && d.address !== d.name && (<><span>주소</span><b>{d.address}</b></>)}
          {d.phone && (<><span>전화</span><b>{d.phone}</b></>)}
          <span>위도</span><b>{Number(d.lat).toFixed(5)}</b>
          <span>경도</span><b>{Number(d.lon).toFixed(5)}</b>
        </div>
      </div>
    );
  }
  if (card.type === "here") {
    return (
      <div className="map-card">
        <div className="mc-head">CURRENT POSITION</div>
        <div className="mc-sub" style={{ fontSize: 20 }}>{d.name}</div>
        <div className="mc-grid">
          <span>위도</span><b>{Number(d.lat).toFixed(5)}</b>
          <span>경도</span><b>{Number(d.lon).toFixed(5)}</b>
          <span>정확도</span><b>±{d.accuracy}m</b>
        </div>
      </div>
    );
  }
  return (
    <div className="map-card">
      <div className="mc-head">METRO · {d.station}</div>
      <ol className="mc-list">
        {(d.arrivals ?? []).map((a: any, i: number) => (
          <li key={i} style={{ animationDelay: `${i * 0.12}s` }}>
            <em className="line">{a.line.replace("호선", "")}</em>
            <span>{a.direction}<small>{a.status}</small></span>
            {a.minutes != null && <b>{a.minutes}분</b>}
          </li>
        ))}
      </ol>
    </div>
  );
}

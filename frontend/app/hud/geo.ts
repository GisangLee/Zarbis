"use client";

// 지도 엔진 어댑터: 카카오맵(JavaScript 키가 있고 도메인이 등록돼 있을 때) → 실패하면 MapLibre(OpenFreeMap).
// MapStage는 이 인터페이스만 쓰므로 연출 코드는 엔진과 무관하다. 줌 값은 MapLibre 기준(0~20)으로 통일한다.

import { GeoJSONSource, LngLatBounds, Map as MLMap, Marker, setWorkerUrl } from "maplibre-gl";

export type LngLat = [number, number]; // [경도, 위도]
export type Pad = { top: number; bottom: number; left: number; right: number };
export interface Pin { move(p: LngLat): void; remove(): void }
export interface Geo {
  engine: "kakao" | "maplibre";
  zoom(): number;
  /** center를 화면 중심에서 offset(px)만큼 옮긴 위치에 보이게 이동 */
  fly(center: LngLat, zoom: number, o?: { pitch?: number; bearing?: number; duration?: number; offset?: [number, number] }): void;
  /** 현재 위치에서 천천히 도는 연출 (카카오는 기울기·회전이 없어 한 단계 확대로 대신) */
  drift(o: { zoom?: number; pitch?: number; bearing?: number; duration: number; offset?: [number, number] }): void;
  fit(points: LngLat[], pad: Pad, o?: { maxZoom?: number; pitch?: number }): void;
  pin(el: HTMLElement, p: LngLat): Pin;
  route(path: LngLat[]): void;
  destroy(): void;
}

const KAKAO_KEY = process.env.NEXT_PUBLIC_KAKAO_JS_KEY ?? "";

export async function createGeo(box: HTMLDivElement, center: LngLat, zoom: number): Promise<Geo> {
  if (KAKAO_KEY) {
    try {
      return await kakaoGeo(box, center, zoom);
    } catch (e) {
      console.warn("[jarvis] 카카오맵을 불러오지 못해 기본 지도로 표시합니다:", e);
    }
  }
  return maplibreGeo(box, center, zoom);
}

/* ───────────────────────── Kakao ───────────────────────── */

// eslint-disable-next-line @typescript-eslint/no-explicit-any
type K = any;
let sdk: Promise<K> | null = null;

function loadKakao(): Promise<K> {
  if (sdk) return sdk;
  sdk = new Promise<K>((resolve, reject) => {
    const w = window as K;
    if (w.kakao?.maps?.Map) return resolve(w.kakao);
    const s = document.createElement("script");
    s.src = `https://dapi.kakao.com/v2/maps/sdk.js?appkey=${KAKAO_KEY}&autoload=false`;
    s.async = true;
    const timer = setTimeout(() => reject(new Error("timeout")), 8000);
    // 도메인 미등록이면 401 → onerror
    s.onerror = () => { clearTimeout(timer); reject(new Error("SDK 401 (도메인 미등록 또는 키 오류)")); };
    s.onload = () => {
      if (!w.kakao?.maps?.load) { clearTimeout(timer); return reject(new Error("SDK 형식 오류")); }
      w.kakao.maps.load(() => { clearTimeout(timer); resolve(w.kakao); });
    };
    document.head.appendChild(s);
  });
  sdk.catch(() => { sdk = null; });
  return sdk;
}

// MapLibre 줌(클수록 확대) ↔ 카카오 레벨(1이 가장 확대, 14가 가장 축소)
const toLevel = (z: number) => Math.min(14, Math.max(1, Math.round(19.2 - z)));
const toZoom = (lv: number) => 19.2 - lv;

async function kakaoGeo(box: HTMLDivElement, center: LngLat, zoom: number): Promise<Geo> {
  const kakao = await loadKakao();
  const km = kakao.maps;
  box.classList.add("kmap");
  const map = new km.Map(box, {
    center: new km.LatLng(center[1], center[0]),
    level: toLevel(zoom),
    draggable: false,
    scrollwheel: false,
    disableDoubleClick: true,
    disableDoubleClickZoom: true,
    keyboardShortcuts: false,
  });
  const ll = (p: LngLat) => new km.LatLng(p[1], p[0]);
  // 컨테이너 크기가 늦게 정해지는 경우 대비
  requestAnimationFrame(() => map.relayout());

  const glow = new km.Polyline({ path: [], strokeWeight: 14, strokeColor: "#77ffff", strokeOpacity: 0.35, strokeStyle: "solid" });
  const line = new km.Polyline({ path: [], strokeWeight: 4, strokeColor: "#ffffff", strokeOpacity: 1, strokeStyle: "solid" });
  glow.setMap(map);
  line.setMap(map);

  // 이동은 순서대로 하나씩 (앞 이동이 끝나기 전에 다음 이동이 끼어들면 축척 계산이 틀어진다)
  let chain: Promise<void> = Promise.resolve();
  const queue = (f: () => Promise<void>) => { chain = chain.then(f).catch(() => {}); };
  let target: LngLat | null = null;
  let targetOffset: [number, number] | undefined;
  /** 지도 움직임이 멈출 때까지 (변화가 없어서 idle이 안 오면 최대 ms까지만) 기다린다 */
  const idle = (ms = 1500) =>
    new Promise<void>((resolve) => {
      const done = () => { clearTimeout(t); km.event.removeListener(map, "idle", done); resolve(); };
      const t = setTimeout(done, ms);
      km.event.addListener(map, "idle", done);
    });

  /** target이 화면 중심 + offset 위치에 오도록 하는 지도 중심 */
  const shifted = (target: LngLat, offset?: [number, number]) => {
    if (!offset) return ll(target);
    const proj = map.getProjection();
    const pt = proj.containerPointFromCoords(ll(target));
    return proj.coordsFromContainerPoint(new km.Point(pt.x - offset[0], pt.y - offset[1]));
  };

  return {
    engine: "kakao",
    zoom: () => toZoom(map.getLevel()),
    fly(c, z, o) {
      target = c;
      targetOffset = o?.offset;
      const lv = toLevel(z);
      queue(async () => {
        map.relayout(); // 화면 전환 애니메이션 중에 만들어져 크기를 잘못 알고 있을 수 있음
        // 1) 목적지로 이동 → 2) 그 자리에서 확대/축소 → 3) 확대가 끝난 축척으로 카드 자리만큼 비켜 세움
        if (lv !== map.getLevel()) {
          map.panTo(ll(c));
          await idle();
          map.setLevel(lv, { animate: { duration: 700 }, anchor: ll(c) });
          await idle(2500);
        }
        map.panTo(shifted(c, o?.offset));
        await idle();
      });
    },
    drift(o) {
      if (o.zoom == null) return;
      const lv = toLevel(o.zoom);
      queue(async () => {
        if (lv === map.getLevel()) return;
        map.relayout();
        // 대상 지점을 기준으로 확대해서, 카드 옆에 놓인 위치가 그대로 유지되게
        map.setLevel(lv, { animate: { duration: 1500 }, anchor: target ? ll(target) : map.getCenter() });
        await idle(3000);
        if (!target) return;
        map.panTo(shifted(target, targetOffset));
        await idle();
      });
    },
    fit(points, pad, o) {
      target = null;
      map.relayout();
      const b = new km.LatLngBounds();
      points.forEach((p) => b.extend(ll(p)));
      map.setBounds(b, pad.top, pad.right, pad.bottom, pad.left);
      if (o?.maxZoom != null && map.getLevel() < toLevel(o.maxZoom)) map.setLevel(toLevel(o.maxZoom));
    },
    pin(el, p) {
      const ov = new km.CustomOverlay({ content: el, position: ll(p), xAnchor: 0.5, yAnchor: 0.5, zIndex: 3 });
      ov.setMap(map);
      return { move: (q) => ov.setPosition(ll(q)), remove: () => ov.setMap(null) };
    },
    route(path) {
      const pts = path.map(ll);
      glow.setPath(pts);
      line.setPath(pts);
    },
    destroy() {
      glow.setMap(null);
      line.setMap(null);
      box.classList.remove("kmap");
      box.innerHTML = "";
    },
  };
}

/* ───────────────────────── MapLibre ───────────────────────── */

// 키 없이 쓰는 무료 벡터 지도 (OpenStreetMap 데이터). 불러온 뒤 HUD 색으로 다시 칠한다.
const STYLE_URL = "https://tiles.openfreemap.org/styles/dark";
let workerSet = false;

/** 지도 레이어를 홀로그램 색(남색 바탕 + 하늘색 선)으로 바꾸고, 지명은 한국어 이름을 먼저 쓴다. */
function paintHud(m: MLMap) {
  const set = (id: string, prop: string, value: unknown) => {
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    try { m.setPaintProperty(id, prop as any, value); } catch { /* 없는 속성은 무시 */ }
  };
  for (const layer of m.getStyle().layers ?? []) {
    const id = layer.id;
    if (layer.type === "background") set(id, "background-color", "#020c18");
    else if (layer.type === "fill") {
      if (id === "water") set(id, "fill-color", "#04253f");
      else if (id === "building") {
        set(id, "fill-color", "rgba(41,197,255,0.07)");
        set(id, "fill-outline-color", "rgba(41,197,255,0.25)");
      } else set(id, "fill-color", "rgba(12,60,95,0.28)");
    } else if (layer.type === "line") {
      const major = /motorway|major|trunk|primary/.test(id);
      const color =
        id.startsWith("boundary") ? "rgba(90,200,255,0.45)"
        : id.startsWith("railway") ? "rgba(140,210,255,0.28)"
        : id.startsWith("waterway") ? "rgba(20,90,140,0.8)"
        : major ? "rgba(41,197,255,0.42)" : "rgba(41,197,255,0.13)";
      set(id, "line-color", color);
    } else if (layer.type === "symbol") {
      set(id, "text-color", /place_city|place_state|place_country/.test(id) ? "#d6f6ff" : "#8fd3f5");
      set(id, "text-halo-color", "rgba(2,12,24,0.9)");
      set(id, "text-halo-width", 1.4);
      try {
        if (m.getLayoutProperty(id, "text-field") != null) {
          m.setLayoutProperty(id, "text-field", ["coalesce", ["get", "name:ko"], ["get", "name"]]);
        }
      } catch { /* 글자 없는 레이어 */ }
    }
  }
}

async function maplibreGeo(box: HTMLDivElement, center: LngLat, zoom: number): Promise<Geo> {
  if (!workerSet) { setWorkerUrl("/maplibre-worker"); workerSet = true; } // app/maplibre-worker/route.ts
  await import("maplibre-gl/dist/maplibre-gl.css");
  const m = new MLMap({ container: box, style: STYLE_URL, center, zoom, attributionControl: { compact: true }, interactive: false });
  // 스타일에 아이콘 묶음(sprite)이 없어 빠진 아이콘은 투명 이미지로 채운다
  m.setMissingStyleImageResolver((id) => {
    if (!m.hasImage(id)) m.addImage(id, { width: 1, height: 1, data: new Uint8Array(4) });
  });
  await new Promise<void>((resolve) => {
    m.on("load", () => {
      paintHud(m);
      m.addSource("route", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
      m.addLayer({
        id: "route-glow", type: "line", source: "route",
        layout: { "line-cap": "round", "line-join": "round" },
        paint: { "line-color": "#7ff", "line-width": 16, "line-blur": 10, "line-opacity": 0.55 },
      });
      m.addLayer({
        id: "route-line", type: "line", source: "route",
        layout: { "line-cap": "round", "line-join": "round" },
        paint: { "line-color": "#ffffff", "line-width": 4.5 },
      });
      resolve();
    });
  });
  return {
    engine: "maplibre",
    zoom: () => m.getZoom(),
    fly: (c, z, o) => m.flyTo({ center: c, zoom: z, pitch: o?.pitch ?? 0, bearing: o?.bearing ?? 0, duration: o?.duration ?? 1500, curve: 1.5, offset: o?.offset }),
    drift: (o) => m.easeTo({ zoom: o.zoom, pitch: o.pitch, bearing: o.bearing, duration: o.duration, offset: o.offset }),
    fit(points, pad, o) {
      const b = new LngLatBounds();
      points.forEach((p) => b.extend(p));
      m.fitBounds(b, { padding: pad, maxZoom: o?.maxZoom, pitch: o?.pitch ?? 0, duration: 1600 });
    },
    pin(el, p) {
      const mk = new Marker({ element: el }).setLngLat(p).addTo(m);
      return { move: (q) => mk.setLngLat(q), remove: () => mk.remove() };
    },
    route(path) {
      (m.getSource("route") as GeoJSONSource | undefined)?.setData(
        path.length ? { type: "Feature", properties: {}, geometry: { type: "LineString", coordinates: path } } : { type: "FeatureCollection", features: [] },
      );
    },
    destroy: () => m.remove(),
  };
}

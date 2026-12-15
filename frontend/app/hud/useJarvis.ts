"use client";

import { useEffect, useRef, useState } from "react";
import demoData from "./demo.json";

// Mac 에서는 백엔드에 바로, 휴대폰(Tailscale HTTPS 주소)에서는 같은 주소의 /ws 로 (tailscale serve 가 백엔드로 넘김)
const WS_URL =
  typeof window !== "undefined" && !["localhost", "127.0.0.1"].includes(window.location.hostname)
    ? `wss://${window.location.host}/ws`
    : "ws://localhost:8765/ws";

export type Status =
  | "offline" | "starting" | "listening" | "responding" | "recording"
  | "followup" | "transcribing" | "thinking" | "speaking";

export type Step = { id: number; label: string; tool?: string; done: boolean };
export type Exchange = { q: string; a: string; ts: number };
export type MapEvent = { kind: string; [k: string]: any };
export type Music = {
  playing: boolean; title: string; artist?: string; album?: string; art?: string;
  duration?: number; position?: number; id?: string; ts?: number;
};
export type Audio = { level: number; bands: number[]; pitch: number | null };
export type TaskItem = { id: string; title: string; due?: string; notes?: string; status?: string; completed?: string };
export type EventItem = { id: string; title: string; start: string; end: string; location?: string; all_day?: boolean };
export type Today = { connected: boolean; date?: string; tasks?: TaskItem[]; events?: EventItem[] };
export type TimerItem = { id: number; label: string; kind: "timer" | "alarm"; ends: number; total: number };
export type Timers = {
  timers: TimerItem[];
  stopwatch: { running: boolean; started: number; elapsed: number; laps: number[] };
};
export type SceneKind = "map" | "task" | "timer" | "disk" | "security" | "studio";
export type Studio = {
  name: string; summary: string; status: string; status_ko: string; image: string; caption: string; url: string;
  stages: { key: string; label: string; state: "done" | "active" | "todo" }[];
  qa: { passed: number; failed: number; untested: number } | null;
};

// Claude 도구 이름 → 화면에 보일 진행 단계 이름 / 하단 모듈
const TOOL_INFO: Record<string, [string, string]> = {
  WebSearch: ["웹 검색", "web"],
  WebFetch: ["웹 페이지 읽기", "web"],
  weather: ["날씨·대기질 데이터 조회", "map"],
  subway_arrivals: ["지하철 실시간 도착 조회", "map"],
  place_search: ["주변 장소 검색", "map"],
  driving_time: ["경로·교통 계산", "map"],
  calendar_list_events: ["캘린더 확인", "calendar"],
  calendar_create_event: ["일정 등록", "calendar"],
  calendar_delete_event: ["일정 삭제 확인", "calendar"],
  gmail_search: ["메일함 검색", "mail"],
  gmail_read: ["메일 읽기", "mail"],
  gmail_send: ["메일 발송 확인", "mail"],
  tasks_list: ["할 일 확인", "tasks"],
  tasks_add: ["할 일 추가", "tasks"],
  tasks_complete: ["할 일 완료", "tasks"],
  notes_add: ["메모 저장", "tasks"],
  notes_search: ["메모 검색", "tasks"],
  notes_read: ["메모 읽기", "tasks"],
  spotify_play: ["음악 재생", "music"],
  spotify_control: ["음악 제어", "music"],
  spotify_volume: ["음악 볼륨", "music"],
  spotify_now_playing: ["재생 곡 확인", "music"],
  media_control: ["미디어 제어", "music"],
  set_timer: ["타이머 설정", "timer"],
  set_alarm: ["알람 설정", "timer"],
  stopwatch: ["스톱워치", "timer"],
  current_location: ["현재 위치 확인", "map"],
  show_map: ["지도 표시", "map"],
  list_timers: ["타이머 확인", "timer"],
  cancel_timer: ["타이머 취소", "timer"],
  memory_save: ["기억 저장", "memory"],
  memory_update: ["기억 수정", "memory"],
  memory_history: ["기억 돌아보기", "memory"],
  calculate: ["계산", "system"],
  date_calc: ["날짜 계산", "system"],
  answer_accuracy: ["답변 정확도", "system"],
  memory_delete: ["기억 삭제", "memory"],
  confirm_action: ["승인된 작업 실행", "system"],
  cancel_action: ["작업 취소", "system"],
  system_status: ["시스템 진단", "system"],
  jarvis_selfcheck: ["자비스 자가 점검", "system"],
  doc_search: ["내 자료 검색", "system"],
  project_start: ["프로젝트 접수", "tasks"],
  project_status: ["프로젝트 현황", "tasks"],
  project_approve: ["단계 승인", "tasks"],
  project_revise: ["수정 요청 전달", "tasks"],
  project_show: ["산출물 표시", "tasks"],
  project_deploy: ["배포 준비", "system"],
  project_apply_files: ["원본 적용 준비", "system"],
  project_rollback: ["배포 되돌리기 준비", "system"],
  project_control: ["프로젝트 제어", "tasks"],
  dev_projects: ["프로젝트 찾기", "system"],
  dev_ask: ["코드 확인 시작", "system"],
  dev_status: ["코드 확인 현황", "system"],
  dev_continue: ["코드 이어서 확인", "system"],
  dev_stop: ["코드 확인 중지", "system"],
  market_quote: ["시세 확인", "system"],
  market_alert_add: ["시세 알림 설정", "system"],
  market_alerts: ["시세 알림 확인", "system"],
  market_watch: ["관심 시세 설정", "system"],
  appliance_add: ["설명서 받는 중", "system"],
  appliance_list: ["가전 목록 확인", "system"],
  manual_search: ["설명서 찾는 중", "system"],
  study_read: ["문서 읽는 중", "system"],
  quiz_create: ["퀴즈 만드는 중", "system"],
  quiz_next: ["퀴즈 문제 준비", "system"],
  quiz_answer: ["퀴즈 채점", "system"],
  quiz_list: ["퀴즈 성적 확인", "system"],
  diary_search: ["지난 대화 찾기", "system"],
  diary_read: ["대화 일기 읽기", "system"],
  subscriptions_list: ["구독 정리", "system"],
  login_alerts: ["로그인 경고 확인", "system"],
  docker_containers: ["컨테이너 상태 확인", "system"],
  doc_read: ["문서 읽기", "system"],
  doc_index_status: ["자료 색인 확인", "system"],
  calendar_conflicts: ["일정 충돌 확인", "system"],
  scan_files: ["파일 백신 검사", "system"],
  quarantine_list: ["격리 파일 확인", "system"],
  quarantine_action: ["격리 파일 처리 준비", "system"],
  jarvis_set_expiry: ["만료일 감시 등록", "system"],
  disk_analyze: ["디스크 용량 분석", "system"],
  security_scan: ["네트워크 보안 점검", "system"],
  security_events: ["보안 기록 조회", "system"],
  security_trust_device: ["기기 신뢰 등록", "system"],
  security_harden: ["방어 설정 준비", "system"],
  disk_cleanup: ["디스크 정리 준비", "system"],
  get_volume: ["볼륨 확인", "system"],
  set_volume: ["볼륨 조절", "system"],
  open_app: ["앱 실행", "system"],
  open_url: ["웹 페이지 열기", "web"],
  open_folder: ["폴더 열기", "system"],
  security_full_audit: ["전체 보안 검사", "system"],
  security_report: ["보안 보고", "system"],
  security_deep_monitor: ["관리자 감시 모드", "system"],
  router_check: ["공유기 점검", "system"],
  jarvis_schedule: ["예약 작업 확인", "timer"],
  phone_call_me: ["전화 걸기", "voice"],
  google_login: ["Google 다시 로그인", "calendar"],
  phone_settings: ["전화 알림 설정", "timer"],
  home_presence: ["귀가 감지 · 외출 모드", "system"],
    pdf_create: ["PDF 문서 작성", "tasks"],
  pdf_from_web: ["웹 페이지 PDF 저장", "web"],
  pdf_read: ["PDF 읽기", "tasks"],
  pdf_merge: ["PDF 합치기", "tasks"],
};

export function toolInfo(name: string): [string, string] {
  const short = name.replace(/^mcp__jarvis__/, "");
  return TOOL_INFO[short] ?? [short, "system"];
}

export function useJarvis() {
  const [status, setStatus] = useState<Status>("offline");
  const [question, setQuestion] = useState("");
  const [subtitle, setSubtitle] = useState("");
  const [notice, setNotice] = useState("");
  const [steps, setSteps] = useState<Step[]>([]);
  const [modules, setModules] = useState<Record<string, number>>({}); // 모듈 → 마지막 사용 시각
  const [log, setLog] = useState<Exchange[]>([]);
  const [mapEvents, setMapEvents] = useState<MapEvent[]>([]);
  const [taskEvents, setTaskEvents] = useState<MapEvent[]>([]);
  const [diskEvents, setDiskEvents] = useState<MapEvent[]>([]);
  const [secEvents, setSecEvents] = useState<MapEvent[]>([]); // 새 질문에도 유지 (정리 확인 "응" 뒤에도 결과를 보여 주려고)
  const [studio, setStudio] = useState<Studio | null>(null); // 프로젝트 공정 현황판
  const [scene, setScene] = useState<{ kind: SceneKind; ts: number } | null>(null); // 지금 보여 줄 작업 화면
  const [today, setToday] = useState<Today | null>(null);
  const [presence, setPresence] = useState<{ state: string; since?: string } | null>(null);
  const [timers, setTimers] = useState<Timers>({ timers: [], stopwatch: { running: false, started: 0, elapsed: 0, laps: [] } });
  const [fired, setFired] = useState<{ label: string; ts: number } | null>(null);
  const [place, setPlace] = useState("");
  const [music, setMusic] = useState<Music>({ playing: false, title: "" });
  const [system, setSystem] = useState<any>(null);
  const [weather, setWeather] = useState<any>(null);
  const audio = useRef<Audio>({ level: 0, bands: [], pitch: null });
  const audioTs = useRef(0);
  const pendingQ = useRef("");
  const stepSeq = useRef(0); // 진행 단계 번호: effect가 다시 실행돼도 이어서 센다

  useEffect(() => {
    let ws: WebSocket;
    let closed = false;
    let retry: ReturnType<typeof setTimeout>;
    let noticeTimer: ReturnType<typeof setTimeout>;

    // 번호는 갱신 함수 밖에서 정한다 (개발 모드에서 갱신 함수가 두 번 실행돼도 번호가 겹치지 않게)
    const addStep = (label: string, tool?: string) => {
      const id = ++stepSeq.current;
      setSteps((s) => [...s.map((x) => ({ ...x, done: true })), { id, label, tool, done: false }]);
    };
    const finishSteps = () => setSteps((s) => s.map((x) => ({ ...x, done: true })));

    const handle = (ev: any) => {
        switch (ev.type) {
          case "audio":
            audio.current = ev;
            audioTs.current = performance.now();
            break;
          case "status":
            setStatus(ev.status);
            if (ev.status === "recording" || ev.status === "followup") {
              setSubtitle("");
            }
            if (ev.status === "recording") {
              const id = ++stepSeq.current;
              setSteps([{ id, label: "음성 수신", done: false }]);
            }
            if (ev.status === "transcribing") addStep("음성 인식 · 화자 인증");
            if (ev.status === "speaking") addStep("답변 음성 출력");
            if (ev.status === "listening") finishSteps();
            break;
          case "transcript":
            setQuestion(ev.text);
            pendingQ.current = ev.text;
            setMapEvents([]); // 새 질문: 이전 작업 화면 정리
            setTaskEvents([]);
            setScene(null);
            addStep("의도 분석");
            break;
          case "tool": {
            const [label, mod] = toolInfo(ev.name);
            addStep(label, ev.name);
            setModules((m) => ({ ...m, [mod]: Date.now() }));
            if (mod === "timer") setScene({ kind: "timer", ts: Date.now() });
            break;
          }
          case "map":
            setMapEvents((m) => (ev.kind === "start" ? [ev] : [...m, ev]));
            setScene({ kind: "map", ts: Date.now() });
            break;
          case "task":
            setTaskEvents((m) => [...m, ev]);
            setScene({ kind: "task", ts: Date.now() });
            break;
          case "disk":
            setDiskEvents((m) => (ev.kind === "start" ? [ev] : [...m, ev]));
            setScene({ kind: "disk", ts: Date.now() });
            break;
          case "security":
            setSecEvents((m) => {
              // 전체 검사 중에 돌아가는 네트워크 점검(start)은 목록을 지우지 않는다
              const auditing = m.some((x) => x.kind === "audit_start") && !m.some((x) => x.kind === "audit_result");
              if (ev.kind === "audit_start" || (ev.kind === "start" && !auditing)) return [ev];
              return [...m, ev].slice(-80);
            });
            // 점검 중이거나 위험 경보면 보안 화면으로 (낮은 경보는 기록만)
            if (ev.kind !== "event" || ev.event?.severity === "high") setScene({ kind: "security", ts: Date.now() });
            if (ev.kind === "event" && ev.event?.severity === "high") setNotice(`보안 경보 · ${ev.event.title}`);
            break;
          case "studio":
            setStudio(ev);
            setScene({ kind: "studio", ts: Date.now() });
            break;
          case "today":
            setToday(ev);
            break;
          case "presence":
            setPresence({ state: ev.state, since: ev.since });
            break;
          case "timers":
            setTimers(ev);
            break;
          case "timer": // 타이머 종료: 타이머 화면을 띄우고 깜빡인다
            setFired({ label: ev.label || "타이머", ts: Date.now() });
            setScene({ kind: "timer", ts: Date.now() });
            break;
          case "subtitle":
            setSubtitle(ev.text);
            break;
          case "answer":
            setLog((l) => [{ q: pendingQ.current, a: ev.text, ts: Date.now() }, ...l].slice(0, 30));
            break;
          case "error":
            setNotice(ev.text);
            break;
          case "rejected":
            setNotice(`등록되지 않은 목소리 · 무시됨 (유사도 ${ev.similarity})`);
            clearTimeout(noticeTimer);
            noticeTimer = setTimeout(() => setNotice(""), 3000);
            break;
          case "music":
            setMusic({ ...ev, ts: performance.now() });
            break;
          case "system":
            setSystem(ev);
            break;
          case "weather":
            setWeather(ev);
            setPlace(ev.place ?? "");
            break;
        }
    };

    // 데모 모드: http://localhost:3000/?demo=route (weather | route | places | subway | music)
    const demo = new URLSearchParams(window.location.search).get("demo");
    if (demo) {
      const stop = runDemo(demo, handle);
      return () => { closed = true; stop(); };
    }

    // 현재 위치: 브라우저 위치 권한으로 얻어 백엔드에 보낸다 (날씨·길찾기·주변 검색의 기본 위치)
    let lastFix: GeolocationPosition | null = null;
    const sendFix = () => {
      if (lastFix && ws?.readyState === WebSocket.OPEN) {
        const c = lastFix.coords;
        ws.send(JSON.stringify({ type: "location", lat: c.latitude, lon: c.longitude, accuracy: c.accuracy }));
      }
    };
    const geoWatch = navigator.geolocation?.watchPosition(
      (pos) => { lastFix = pos; sendFix(); },
      (err) => console.warn("location unavailable:", err.message),
      { enableHighAccuracy: false, maximumAge: 120_000, timeout: 30_000 },
    );

    const connect = () => {
      ws = new WebSocket(WS_URL);
      ws.onopen = sendFix;
      ws.onmessage = (e) => {
        const m = JSON.parse(e.data);
        if (m.type === "hello") {
          // 자비스가 다시 켜졌으면(새로 배포 포함) 화면도 새로 불러온다 → 휴대폰도 늘 최신 화면
          const w = window as any;
          if (w.__jarvisBoot && w.__jarvisBoot !== m.boot) { location.reload(); return; }
          w.__jarvisBoot = m.boot;
          return;
        }
        handle(m);
      };
      ws.onclose = () => {
        setStatus("offline");
        if (!closed) retry = setTimeout(connect, 1500);
      };
    };
    connect();
    return () => {
      closed = true;
      clearTimeout(retry);
      if (geoWatch != null) navigator.geolocation.clearWatch(geoWatch);
      ws.close();
    };
  }, []);

  return {
    status, question, subtitle, notice, steps, modules, log,
    mapEvents, taskEvents, diskEvents, secEvents, scene, today, timers, fired, place,
    music, system, weather, audio, audioTs, presence, studio,
  };
}

const DEMO_Q: Record<string, [string, string, string]> = {
  weather: ["강남구 날씨 어때?", "mcp__jarvis__weather", "강남구는 지금 구름 조금, 6도예요. 미세먼지는 보통입니다."],
  route: ["강남역에서 판교역까지 차로 얼마나 걸려?", "mcp__jarvis__driving_time", "지금 출발하면 약 28분 걸려요. 거리는 16킬로미터입니다."],
  places: ["강남역 근처 카페 알려줘", "mcp__jarvis__place_search", "강남역 근처 카페 다섯 곳을 찾았어요. 가장 가까운 곳부터 보여드릴게요."],
  subway: ["강남역 2호선 언제 와?", "mcp__jarvis__subway_arrivals", "성수행 열차가 곧 도착해요. 다음 열차는 5분 뒤입니다."],
};

function runDemo(kind: string, handle: (ev: any) => void): () => void {
  const timers: ReturnType<typeof setTimeout>[] = [];
  const at = (ms: number, ev: any) => timers.push(setTimeout(() => handle(ev), ms));
  let raf = 0;
  handle({ type: "status", status: "listening" });
  handle({
    type: "weather", place: "서울", now: { sky: "구름 조금", temp: 5.7, feels_like: 3.4, humidity: 72 },
    fine_dust: { pm10_grade: "보통", pm2_5_grade: "좋음" },
    daily: [
      { date: "2026-12-13", sky: "구름 조금", max: 8, min: 1, rain_chance: 10 },
      { date: "2026-12-14", sky: "흐림", max: 6, min: 0, rain_chance: 40 },
      { date: "2026-12-15", sky: "약한 눈", max: 2, min: -4, rain_chance: 60 },
    ],
  });
  handle({ type: "system", cpu: 23, ram: 61, disk_used: 42, battery: 100, up_kbs: 12, down_kbs: 340, uptime_h: 12.4, processes: 612, ts: 1 });
  if (kind === "music") {
    handle({ type: "music", playing: true, title: "데모 트랙", artist: "JARVIS Audio", album: "Visualizer Test", art: "", duration: 200, position: 42 });
    // 가짜 스펙트럼: 화음이 바뀌는 것처럼
    const t0 = performance.now();
    const tick = () => {
      const t = (performance.now() - t0) / 1000;
      const f0 = 220 * Math.pow(2, Math.round(4 * Math.sin(t * 0.7)) / 12);
      const bands = Array.from({ length: 48 }, (_, i) => {
        const hz = 50 * Math.pow(150, i / 48);
        const near = [1, 2, 3, 4].reduce((m, h) => Math.max(m, Math.exp(-Math.pow(Math.log2(hz / (f0 * h)) * 6, 2)) / h), 0);
        return Math.min(1, near * (0.7 + 0.3 * Math.sin(t * 8 + i)) + 0.08 * Math.random());
      });
      handle({ type: "audio", level: 0.05 + 0.04 * Math.sin(t * 6), bands, pitch: f0 });
      raf = window.setTimeout(tick, 80) as unknown as number;
    };
    tick();
    return () => clearTimeout(raf);
  }
  const nowS = Date.now() / 1000;
  const day = new Date();
  const iso = (h: number, m = 0) => { const d = new Date(day); d.setHours(h, m, 0, 0); return d.toISOString(); };
  const ymdStr = `${day.getFullYear()}-${String(day.getMonth() + 1).padStart(2, "0")}-${String(day.getDate()).padStart(2, "0")}`;
  if (kind === "tasks") {
    const tasks = [
      { id: "t1", title: "주간 보고서 제출", due: ymdStr, status: "needsAction" },
      { id: "t2", title: "치과 예약 전화", due: "2026-12-14", status: "needsAction" },
      { id: "t3", title: "운동 30분", status: "needsAction", notes: "저녁 먹기 전에" },
      { id: "t4", title: "택배 반품 접수", due: "2026-12-10", status: "needsAction" },
      { id: "t5", title: "장보기 목록 정리", status: "completed" },
    ];
    const evs = [
      { id: "e1", title: "팀 스탠드업", start: iso(9, 30), end: iso(10), location: "Zoom" },
      { id: "e2", title: "점심 약속", start: iso(12), end: iso(13, 30), location: "강남역" },
      { id: "e3", title: "디자인 리뷰", start: iso(15), end: iso(16, 30) },
    ];
    handle({ type: "today", connected: true, date: ymdStr, tasks, events: evs });
    handle({ type: "status", status: "thinking" });
    handle({ type: "transcript", text: "오늘 할 일이랑 일정 알려주고, 우유 사기 추가해줘" });
    at(600, { type: "tool", name: "mcp__jarvis__calendar_list_events" });
    at(900, { type: "task", kind: "events", items: evs, start: ymdStr, days: 1 });
    at(1800, { type: "tool", name: "mcp__jarvis__tasks_list" });
    at(2100, { type: "task", kind: "tasks", items: tasks.filter((t) => t.status !== "completed") });
    at(3600, { type: "tool", name: "mcp__jarvis__tasks_add" });
    at(3900, { type: "task", kind: "task_added", item: { id: "t6", title: "우유 사기", due: ymdStr, status: "needsAction" } });
    at(5200, { type: "tool", name: "mcp__jarvis__tasks_complete" });
    at(5500, { type: "task", kind: "task_done", item: { id: "t3", title: "운동 30분", status: "completed" } });
    at(6600, { type: "task", kind: "step", label: "시간 충돌 검사" });
    at(7200, { type: "task", kind: "event_added", item: { id: "e4", title: "치과", start: iso(18), end: iso(19), location: "역삼동" } });
    at(8200, { type: "task", kind: "pending", id: "e2", summary: "일정 삭제: 점심 약속 12:00" });
    at(8400, { type: "status", status: "speaking" });
    at(8500, { type: "subtitle", text: "오늘 일정은 세 개고, 우유 사기를 추가했어요. 점심 약속은 정말 지울까요?" });
    return () => timers.forEach(clearTimeout);
  }
  if (kind === "timer") {
    handle({ type: "status", status: "speaking" });
    handle({ type: "transcript", text: "라면 3분 타이머 맞추고 스톱워치 시작해줘" });
    handle({ type: "tool", name: "mcp__jarvis__set_timer" });
    handle({
      type: "timers",
      timers: [
        { id: 1, label: "라면", kind: "timer", ends: nowS + 178, total: 180 },
        { id: 2, label: "빨래", kind: "timer", ends: nowS + 1500, total: 2400 },
        { id: 3, label: "기상", kind: "alarm", ends: nowS + 36000, total: 50000 },
      ],
      stopwatch: { running: true, started: nowS - 83.4, elapsed: 0, laps: [21.32, 45.87, 70.05] },
    });
    return () => {};
  }
  if (kind === "disk") {
    handle({ type: "transcript", text: "디스크 용량 분석해줘" });
    handle({ type: "status", status: "thinking" });
    handle({ type: "tool", name: "mcp__jarvis__disk_analyze" });
    at(300, { type: "disk", kind: "start", total: 460.4, used: 411.2, free: 49.3 });
    at(500, { type: "disk", kind: "step", label: "디스크 볼륨 확인" });
    at(900, { type: "disk", kind: "step", label: "홈 폴더 31개 영역 병렬 스캔" });
    at(2600, { type: "disk", kind: "step", label: "Library 스캔 완료 · 173.2GB" });
    at(3200, { type: "disk", kind: "step", label: "캐시·빌드 산출물·백업 분류" });
    at(3600, { type: "disk", kind: "step", label: "1GB 넘는 파일 검색" });
    at(4200, {
      type: "disk", kind: "result", total: 460.4, used: 411.2, free: 49.3, home: 236.5, seconds: 55, safe_gb: 27.2, review_gb: 2.5,
      folders: [
        { name: "Library", path: "~/Library", gb: 173.2 }, { name: "Applications (앱)", path: "/Applications", gb: 31.0 },
        { name: ".vagrant.d", path: "~/.vagrant.d", gb: 14.8 }, { name: ".vscode", path: "~/.vscode", gb: 10.1 },
        { name: ".gradle", path: "~/.gradle", gb: 5.5 },
      ],
      breakdown: { Library: [
        { name: "Application Support", path: "~/Library/Application Support", gb: 85.6 },
        { name: "Containers", path: "~/Library/Containers", gb: 48.1 }, { name: "Caches", path: "~/Library/Caches", gb: 20.8 },
      ] },
      candidates: [
        { id: "caches", label: "앱 캐시", level: "safe", gb: 20.8 }, { id: "gradle", label: "Gradle 캐시", level: "safe", gb: 4.4 },
        { id: "bun", label: "bun 캐시", level: "safe", gb: 0.9 },
        { id: "downloads_old", label: "다운로드의 90일 넘은 파일", level: "review", gb: 1.3, count: 92 },
        { id: "installers", label: "다운로드의 설치 파일", level: "review", gb: 1.2, count: 8 },
        { id: "app_maplestory", label: "MapleStory 앱 데이터", level: "manual", gb: 52.1 },
        { id: "docker", label: "Docker 데이터", level: "manual", gb: 40.0 },
        { id: "vagrant", label: "Vagrant 가상머신 이미지", level: "manual", gb: 14.8 },
      ],
    });
    at(4600, { type: "status", status: "speaking" });
    at(4700, { type: "subtitle", text: "남은 공간이 49기가로 11퍼센트뿐이에요. 캐시와 빌드 파일 27기가는 바로 지워도 돼요." });
    at(9000, { type: "status", status: "listening" });
  }
  if (kind === "audit") {
    handle({ type: "transcript", text: "컴퓨터 전체 보안 검사해줘" });
    handle({ type: "status", status: "thinking" });
    handle({ type: "tool", name: "mcp__jarvis__security_full_audit" });
    at(300, { type: "security", kind: "audit_start" });
    at(500, { type: "security", kind: "step", label: "시스템 로그·패킷 수집 중 (1~2분)" });
    const sec = (id: string, name: string, status: string, findings: any[] = [], note = "") =>
      ({ type: "security", kind: "audit_section", section: { id, name, status, findings, note } });
    const F = (level: string, title: string) => ({ level, title, detail: "" });
    const S = [
      sec("malware", "악성코드", "warn", [F("medium", "서명 없는 국내 보안 프로그램이 자동 실행: AnySign(공인인증서 보안)")]),
      sec("packets", "네트워크 패킷", "ok"),
      sec("vulns", "보안 취약점", "alert", [F("high", "공유기 관리자 비밀번호가 공장 기본값")]),
      sec("procs", "위험 프로세스", "warn", [F("medium", "서명 없는 국내 보안 프로그램이 root로 실행 중")]),
      sec("tools", "해킹 도구 설치", "ok", [F("low", "ngrok 설치됨"), F("low", "wireshark 설치됨")]),
      sec("root", "root 탈취 시도", "ok"),
      sec("kernel", "커널", "ok", [F("low", "시스템 확장 1개 활성화")]),
      sec("oslogs", "OS 로그", "ok"),
    ];
    S.forEach((e, i) => at(1500 + i * 450, e));
    at(5400, { type: "security", kind: "audit_result", verdict: "위험", high: 1, medium: 2, sections: S.map((e) => e.section) });
    at(5600, { type: "status", status: "speaking" });
    at(5700, { type: "subtitle", text: "전체 검사 결과는 위험 1건, 주의 2건이에요. 가장 급한 건 공유기 기본 비밀번호예요." });
    at(10000, { type: "status", status: "listening" });
  }
  if (kind === "security") {
    handle({ type: "transcript", text: "우리 네트워크에 침입자 있는지 점검해줘" });
    handle({ type: "status", status: "thinking" });
    handle({ type: "tool", name: "mcp__jarvis__security_scan" });
    at(300, { type: "security", kind: "start" });
    at(500, { type: "security", kind: "step", label: "네트워크 기기 탐색" });
    at(2200, { type: "security", kind: "step", label: "기기 7대 식별 · 중간자 공격 검사" });
    at(2800, { type: "security", kind: "step", label: "열린 포트·접속 검사" });
    at(3400, { type: "security", kind: "step", label: "방화벽·DNS·와이파이 점검" });
    at(4200, {
      type: "security", kind: "result", verdict: "양호 (개선 권장 사항 있음)", intrusion: false,
      network: { gateway: "192.168.0.254", me: "192.168.0.88", network: "192.168.0.0/24" },
      firewall: { enabled: false, stealth: false }, wifi: { security: "wpa2_personal", weak: false },
      dns: [{ server: "168.126.63.1", provider: "KT", trusted: true }],
      protection: { filevault: true, gatekeeper: true, sip: true },
      devices: [
        { ip: "192.168.0.2", name: "", role: "", trusted: true, new: false, random_mac: true },
        { ip: "192.168.0.9", name: "", role: "", trusted: true, new: false, random_mac: false },
        { ip: "192.168.0.11", name: "", role: "", trusted: true, new: false, random_mac: true },
        { ip: "192.168.0.49", name: "", role: "", trusted: false, new: true, random_mac: false },
        { ip: "192.168.0.88", name: "", role: "이 컴퓨터", trusted: true, new: false, random_mac: true },
        { ip: "192.168.0.95", name: "", role: "", trusted: true, new: false, random_mac: false },
        { ip: "192.168.0.254", name: "", role: "공유기", trusted: true, new: false, random_mac: false },
      ],
      risks: [
        { level: "medium", title: "방화벽이 꺼져 있습니다.", fix: "" },
        { level: "low", title: "처음 보는 기기 1대가 네트워크에 있습니다.", fix: "" },
        { level: "low", title: "알 수 없는 프로그램이 포트를 열어 두었습니다: CrossEXService", fix: "" },
      ],
      blocked: [{ time: "2026-12-13 19:19:51", title: "자비스 무단 접근 차단", reason: "토큰 없이 자비스 도구 서버 접근 시도" }],
    });
    at(4600, { type: "status", status: "speaking" });
    at(4700, { type: "subtitle", text: "침입 흔적은 없어요. 다만 방화벽이 꺼져 있어서 켜 두시는 걸 권해요." });
    at(9000, { type: "status", status: "listening" });
  }
  if (kind === "here") {
    handle({ type: "transcript", text: "내 위치 어디야?" });
    handle({ type: "status", status: "thinking" });
    handle({ type: "tool", name: "mcp__jarvis__current_location" });
    const here = { lat: 37.4979, lon: 127.0276 };
    at(400, { type: "map", kind: "start", task: "location", title: "현재 위치" });
    at(900, { type: "map", kind: "locate", ...here, label: "서울특별시 서초구 서초2동", role: "me" });
    at(1300, { type: "map", kind: "here", ...here, name: "서울특별시 서초구 서초2동", accuracy: 35 });
    return () => timers.forEach(clearTimeout);
  }
  const events = (demoData as Record<string, any[]>)[kind];
  const q = DEMO_Q[kind];
  if (!events || !q) return () => {};
  at(500, { type: "status", status: "recording" });
  at(1800, { type: "status", status: "transcribing" });
  at(2400, { type: "transcript", text: q[0] });
  at(2500, { type: "status", status: "thinking" });
  at(3300, { type: "tool", name: q[1] });
  events.forEach((ev, i) => at(3500 + i * 700, { type: "map", ...ev }));
  at(3500 + events.length * 700 + 3500, { type: "status", status: "speaking" });
  at(3500 + events.length * 700 + 3600, { type: "subtitle", text: q[2] });
  at(3500 + events.length * 700 + 9000, { type: "answer", text: q[2] });
  at(3500 + events.length * 700 + 9100, { type: "subtitle", text: "" });
  at(3500 + events.length * 700 + 9200, { type: "status", status: "followup" });
  return () => timers.forEach(clearTimeout);
}

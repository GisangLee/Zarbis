"use client";

// 휴대폰 '누르고 말하기': 누르는 동안 녹음 → 놓으면 자비스로 보내고 → 답을 자비스 목소리로 재생.
import { useCallback, useEffect, useRef, useState } from "react";

export type PttState = "idle" | "arming" | "recording" | "sending" | "playing" | "error";
export type Turn = { id: number; q: string; a: string; tools?: string[]; ms?: number; err?: string };

const API = "/api/voice";
const MIN_MS = 450; // 이보다 짧게 누르면 실수로 보고 버린다
const STORE = "jarvis-mobile-turns";

function pickMime(): string {
  const cands = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg;codecs=opus"];
  if (typeof MediaRecorder === "undefined") return "";
  return cands.find((m) => MediaRecorder.isTypeSupported(m)) ?? "";
}

function b64ToBuf(b64: string): ArrayBuffer {
  const bin = atob(b64);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out.buffer;
}

export function usePushToTalk() {
  const [state, setState] = useState<PttState>("idle");
  const [hint, setHint] = useState("");
  const [elapsed, setElapsed] = useState(0);
  const [turns, setTurns] = useState<Turn[]>([]);
  const level = useRef(0); // 녹음 음량 0~1 (화면 애니메이션용)

  const stream = useRef<MediaStream | null>(null);
  const rec = useRef<MediaRecorder | null>(null);
  const chunks = useRef<Blob[]>([]);
  const started = useRef(0);
  const ctx = useRef<AudioContext | null>(null);
  const analyser = useRef<AnalyserNode | null>(null);
  const player = useRef<AudioBufferSourceNode | null>(null);
  const cancelled = useRef(false);
  const tick = useRef<ReturnType<typeof setInterval> | null>(null);

  const supported =
    typeof window !== "undefined" && window.isSecureContext && !!navigator.mediaDevices?.getUserMedia && !!pickMime();

  useEffect(() => {
    try {
      const saved = JSON.parse(sessionStorage.getItem(STORE) || "[]");
      if (Array.isArray(saved)) setTurns(saved.slice(-30));
    } catch {}
  }, []);
  useEffect(() => {
    try { sessionStorage.setItem(STORE, JSON.stringify(turns.slice(-30))); } catch {}
  }, [turns]);

  // 재생용 AudioContext: 버튼을 누르는 순간(사용자 동작) 열어 둬야, 답이 늦게 와도 소리를 낼 수 있다
  const unlockAudio = useCallback(() => {
    if (!ctx.current) ctx.current = new AudioContext();
    if (ctx.current.state === "suspended") ctx.current.resume();
    return ctx.current;
  }, []);

  const stopPlayback = useCallback(() => {
    try { player.current?.stop(); } catch {}
    player.current = null;
    setState((s) => (s === "playing" ? "idle" : s));
  }, []);

  const play = useCallback(async (b64: string) => {
    const ac = unlockAudio();
    const buf = await ac.decodeAudioData(b64ToBuf(b64));
    const src = ac.createBufferSource();
    src.buffer = buf;
    src.connect(ac.destination);
    player.current = src;
    setState("playing");
    src.onended = () => {
      if (player.current === src) { player.current = null; setState("idle"); }
    };
    src.start();
  }, [unlockAudio]);

  // 휴대폰에서 생긴 문제를 자비스 로그에 남긴다 (원인 찾기용)
  const report = useCallback((msg: string) => {
    fetch(API, { method: "POST", headers: { "content-type": "application/json" },
                 body: JSON.stringify({ client_log: msg.slice(0, 500) }) }).catch(() => {});
  }, []);

  const send = useCallback(async (body: Blob | string, mime: string) => {
    setState("sending");
    const id = Date.now();
    const isText = typeof body === "string";
    setTurns((t) => [...t, { id, q: isText ? body : "…", a: "" }]);
    try {
      const r = await fetch(API, {
        method: "POST",
        headers: { "content-type": isText ? "application/json" : mime },
        body: isText ? JSON.stringify({ text: body }) : body,
      });
      if (!r.ok) report(`http ${r.status}`);
      if (!r.ok) throw new Error(r.status === 403 ? "접근이 막혔어요 (Tailscale 연결 확인)" : `서버 오류 ${r.status}`);
      const d = await r.json();
      setTurns((t) => t.map((x) => (x.id === id
        ? { ...x, q: d.heard || x.q, a: d.answer || "", tools: d.tools, ms: d.ms, err: d.error } : x)));
      if (d.audio_wav_b64) {
        try {
          await play(d.audio_wav_b64);
        } catch (e: any) {
          report(`audio play failed: ${e?.name} ${e?.message}`);
          try {
            const a = new Audio(`data:audio/wav;base64,${d.audio_wav_b64}`);
            setState("playing");
            a.onended = () => setState("idle");
            await a.play();
          } catch (e2: any) {
            report(`html audio failed: ${e2?.name} ${e2?.message}`);
            setState("idle");
            setHint("소리를 재생하지 못했어요. 휴대폰 미디어 볼륨을 확인해 주세요.");
          }
        }
      } else {
        if (!d.error) report("no audio in response");
        setState("idle");
      }
    } catch (e: any) {
      setTurns((t) => t.map((x) => (x.id === id ? { ...x, err: e?.message || "연결 실패" } : x)));
      setState("error");
      setTimeout(() => setState((s) => (s === "error" ? "idle" : s)), 2500);
    }
  }, [play]);

  // 화면이 열릴 때 한 번: 이 브라우저가 녹음·재생을 할 수 있는지 기록 (휴대폰 문제 진단용)
  useEffect(() => {
    if (typeof window === "undefined" || ["localhost", "127.0.0.1"].includes(location.hostname)) return;
    report(`open: secure=${window.isSecureContext} gum=${!!navigator.mediaDevices?.getUserMedia} ` +
           `rec=${typeof MediaRecorder !== "undefined"} mime=${pickMime() || "none"} ua=${navigator.userAgent}`);
  }, [report]);

  // 마이크를 계속 켜 두면 안드로이드가 '통화 모드'로 바뀌어 답 소리가 수화부로 작게 나간다 → 녹음이 끝나면 바로 끈다
  const releaseMic = useCallback(() => {
    stream.current?.getTracks().forEach((t) => t.stop());
    stream.current = null;
    analyser.current = null;
  }, []);

  const toggle = useRef(false);     // 짧게 눌렀으면 '눌러서 시작 → 다시 눌러서 보내기' 방식
  const pressAt = useRef(0);

  const begin = useCallback(async () => {
    setHint("");
    if (!supported) {
      setHint("이 브라우저에서는 녹음할 수 없어요. 카카오톡 등 앱 안 브라우저 말고 Chrome 에서 열어 주세요.");
      report("press but unsupported");
      return;
    }
    const ac = unlockAudio();
    cancelled.current = false;
    setState("arming");
    try {
      stream.current = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      });
      const an = ac.createAnalyser();
      an.fftSize = 512;
      ac.createMediaStreamSource(stream.current).connect(an);
      analyser.current = an;
    } catch (e: any) {
      setState("idle");
      setHint("마이크 권한이 필요해요. 주소창 왼쪽 아이콘 → 권한 → 마이크 허용");
      report(`getUserMedia failed: ${e?.name} ${e?.message}`);
      return;
    }
    if (cancelled.current) { releaseMic(); setState("idle"); return; }
    const mime = pickMime();
    let mr: MediaRecorder;
    try {
      mr = new MediaRecorder(stream.current!, { mimeType: mime });
    } catch (e: any) {
      releaseMic(); setState("idle");
      setHint("녹음을 시작하지 못했어요.");
      report(`MediaRecorder failed: ${mime} ${e?.message}`);
      return;
    }
    chunks.current = [];
    mr.ondataavailable = (e) => { if (e.data.size) chunks.current.push(e.data); };
    mr.onstop = () => {
      const dur = Date.now() - started.current;
      if (tick.current) clearInterval(tick.current);
      level.current = 0;
      toggle.current = false;
      releaseMic();
      if (cancelled.current) { setState("idle"); return; }
      const blob = new Blob(chunks.current, { type: mime });
      if (dur < 600 || blob.size < 1500) {
        setState("idle");
        setHint("너무 짧았어요. 버튼을 누른 채 말하거나, 한 번 눌러 말하고 다시 눌러 보내세요.");
        report(`too short: ${dur}ms ${blob.size}B`);
        return;
      }
      send(blob, mime);
    };
    rec.current = mr;
    mr.start(250); // 0.25초마다 조각 저장 (중간에 끊겨도 녹음이 남게)
    started.current = Date.now();
    setElapsed(0);
    setState("recording");
    navigator.vibrate?.(25);
    const data = new Uint8Array(256);
    tick.current = setInterval(() => {
      setElapsed(Date.now() - started.current);
      if (analyser.current) {
        analyser.current.getByteTimeDomainData(data);
        let peak = 0;
        for (const v of data) peak = Math.max(peak, Math.abs(v - 128));
        level.current = Math.min(1, peak / 64);
      }
      if (Date.now() - started.current > 90_000) rec.current?.stop(); // 최대 90초
    }, 80);
  }, [supported, unlockAudio, send, releaseMic, report]);

  const finish = useCallback((cancel = false) => {
    cancelled.current = cancel;
    if (rec.current && rec.current.state === "recording") {
      navigator.vibrate?.(cancel ? [10, 40, 10] : 15);
      rec.current.stop();
    }
  }, []);

  // 버튼 누름: 녹음 중(눌러서 시작 방식)이면 보내기, 답하는 중이면 멈춤, 아니면 녹음 시작
  const press = useCallback(() => {
    pressAt.current = Date.now();
    report(`press state=${state}`);
    if (state === "recording" && toggle.current) { setHint(""); finish(false); return; }
    if (state === "playing") { stopPlayback(); return; }
    if (state === "sending" || state === "arming" || state === "recording") return;
    toggle.current = false;
    begin();
  }, [state, begin, finish, stopPlayback, report]);

  // 버튼 뗌: 오래 눌렀으면 보내기, 짧게 눌렀으면 계속 녹음 (다시 누르면 보냄)
  const release = useCallback(() => {
    const held = Date.now() - pressAt.current;
    if (state === "arming") { toggle.current = true; setHint("말씀하세요. 다 말하면 버튼을 한 번 더 누르세요."); return; }
    if (state !== "recording") return;
    if (toggle.current) return;
    if (held < 500) { toggle.current = true; setHint("말씀하세요. 다 말하면 버튼을 한 번 더 누르세요."); return; }
    finish(false);
  }, [state, finish]);

  const cancel = useCallback(() => finish(true), [finish]);

  const sendText = useCallback((text: string) => {
    if (!text.trim() || state === "sending") return;
    if (state === "playing") stopPlayback();
    unlockAudio();
    send(text.trim(), "");
  }, [state, send, stopPlayback, unlockAudio]);

  return { state, hint, elapsed, turns, level, supported, press, release, cancel, sendText, stopPlayback,
           toggleMode: toggle.current, clear: () => setTurns([]) };
}

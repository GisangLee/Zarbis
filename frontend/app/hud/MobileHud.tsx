"use client";

// 휴대폰 화면: 위 = 상태, 가운데 = 작업 화면(반응로·지도·음악 등), 아래 = 대화 기록과 누르고 말하기.
import dynamic from "next/dynamic";
import { useEffect, useRef, useState } from "react";
import MusicStage from "./MusicStage";
import TaskStage from "./TaskStage";
import DiskStage from "./DiskStage";
import SecurityStage from "./SecurityStage";
import TimerStage from "./TimerStage";
import StudioStage from "./StudioStage";
import Reactor from "./Reactor";
import type { useJarvis } from "./useJarvis";
import { usePushToTalk, type PttState } from "./usePushToTalk";

const MapStage = dynamic(() => import("./MapStage"), { ssr: false });

type J = ReturnType<typeof useJarvis>;

const QUICK = ["오늘 일정 알려줘", "지금 날씨 어때?", "집에 별일 없어?", "남은 할 일 뭐야?"];

const PTT_LABEL: Record<PttState, string> = {
  idle: "누른 채로 말하기 · 또는 눌러서 시작",
  arming: "마이크 준비 중…",
  recording: "손을 떼면 보내요",
  sending: "생각 중…",
  playing: "답변 중 · 누르면 멈춤",
  error: "다시 시도해 주세요",
};

function mmss(ms: number) {
  const s = Math.floor(ms / 1000);
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

function useVw() {
  const [w, setW] = useState(360);
  useEffect(() => {
    const f = () => setW(window.innerWidth);
    f();
    window.addEventListener("resize", f);
    return () => window.removeEventListener("resize", f);
  }, []);
  return w;
}

export default function MobileHud({ j, now, stage }: { j: J; now: Date | null; stage: string }) {
  const ptt = usePushToTalk();
  const vw = useVw();
  const [typing, setTyping] = useState(false);
  const [text, setText] = useState("");
  const logRef = useRef<HTMLDivElement>(null);
  const ring = useRef<HTMLDivElement>(null);

  // 대화가 늘면 맨 아래로
  useEffect(() => {
    logRef.current?.scrollTo({ top: logRef.current.scrollHeight, behavior: "smooth" });
  }, [ptt.turns]);

  // 녹음 음량에 맞춰 버튼 둘레가 커진다 (렌더 없이 직접)
  useEffect(() => {
    let raf = 0;
    const loop = () => {
      if (ring.current) ring.current.style.setProperty("--lv", String(ptt.level.current));
      raf = requestAnimationFrame(loop);
    };
    loop();
    return () => cancelAnimationFrame(raf);
  }, [ptt.level]);

  const offline = j.status === "offline";
  const busy = ptt.state === "sending";
  const reactorStatus = ptt.state === "recording" ? "recording" : busy ? "thinking"
    : ptt.state === "playing" ? "speaking" : j.status;
  const time = now ? now.toLocaleTimeString("ko-KR", { hour: "2-digit", minute: "2-digit", hour12: false }) : "--:--";
  const lastMac = j.question || j.subtitle;

  const onDown = (e: React.PointerEvent) => {
    e.preventDefault();
    try { (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId); } catch {}
    ptt.press();
  };
  const onUp = (e: React.PointerEvent) => {
    e.preventDefault();
    ptt.release();
  };
  // 안드로이드는 길게 누르면 누르기를 '취소'로 끝내기도 한다 → 취소가 아니라 손을 뗀 것으로 본다
  const onCancel = () => ptt.release();

  const submit = (e?: React.FormEvent) => {
    e?.preventDefault();
    if (!text.trim()) return;
    ptt.sendText(text);
    setText("");
  };

  return (
    <main className="m-hud">
      <div className="bg-grid" />
      <div className="bg-vignette" />

      <header className="m-top">
        <div className="m-brand">
          <b>J.A.R.V.I.S</b>
          <span>{time}</span>
        </div>
        <div className="m-chips">
          {j.presence && j.presence.state !== "unknown" && (
            <span className={`m-chip ${j.presence.state}`}>{j.presence.state === "home" ? "⌂ 집" : "◌ 외출"}</span>
          )}
          {j.weather?.now && <span className="m-chip wx">{Math.round(j.weather.now.temp)}° {j.weather.now.sky}</span>}
          <span className={`m-chip m-link ${offline ? "down" : ""}`}><i />{offline ? "연결 끊김" : "온라인"}</span>
        </div>
      </header>

      <section className={`m-stage m-stage-${stage}`}>
        {stage === "reactor" && <Reactor status={reactorStatus} audio={j.audio} size={Math.min(vw * 0.62, 300)} />}
        {j.mapEvents.length > 0 && (
          <div className={`m-layer ${stage === "map" ? "show" : "hide"}`}><MapStage events={j.mapEvents} /></div>
        )}
        {stage === "music" && <div className="m-fit"><MusicStage music={j.music} audio={j.audio} /></div>}
        {stage === "task" && <div className="m-fit"><TaskStage today={j.today} events={j.taskEvents} question={j.question} /></div>}
        {stage === "timer" && <div className="m-fit"><TimerStage timers={j.timers} fired={j.fired} /></div>}
        {stage === "disk" && <div className="m-fit"><DiskStage events={j.diskEvents} question={j.question} /></div>}
        {stage === "studio" && j.studio && <StudioStage data={j.studio} />}
        {stage === "security" && <div className="m-fit"><SecurityStage events={j.secEvents} question={j.question} /></div>}
        {stage !== "reactor" && (
          <div className="m-mini"><Reactor status={reactorStatus} audio={j.audio} size={56} compact /></div>
        )}
      </section>

      <section className="m-log" ref={logRef}>
        {ptt.turns.length === 0 && (
          <div className="m-empty">
            <p>아래 버튼을 <b>누른 채로</b> 말하고, 다 말하면 손을 떼세요.</p>
            {lastMac && <p className="m-mac">Mac 자비스 · {lastMac}</p>}
          </div>
        )}
        {ptt.turns.map((t) => (
          <div key={t.id} className="m-turn">
            <p className="m-q">{t.q}</p>
            {t.a && <p className="m-a">{t.a}</p>}
            {!t.a && !t.err && <p className="m-a pending"><span /><span /><span /></p>}
            {t.err && <p className="m-err">{t.err}</p>}
          </div>
        ))}
      </section>

      <div className="m-quick">
        {QUICK.map((q) => (
          <button key={q} disabled={busy || offline} onClick={() => ptt.sendText(q)}>{q}</button>
        ))}
      </div>

      <footer className="m-bottom">
        {ptt.hint && <p className="m-hint">{ptt.hint}</p>}
        {typing ? (
          <form className="m-type" onSubmit={submit}>
            <button type="button" className="m-icon" aria-label="음성으로" onClick={() => setTyping(false)}>🎙</button>
            <input autoFocus value={text} onChange={(e) => setText(e.target.value)} placeholder="자비스에게 글로 보내기"
                   enterKeyHint="send" />
            <button type="submit" className="m-send" disabled={!text.trim() || busy}>보내기</button>
          </form>
        ) : (
          <div className="m-ptt-row">
            <button className="m-icon" aria-label="글로 입력" onClick={() => setTyping(true)}>⌨</button>
            <div className={`m-ptt-wrap s-${ptt.state}`} ref={ring}>
              <button
                className="m-ptt"
                disabled={offline || busy}
                onPointerDown={onDown}
                onPointerUp={onUp}
                onPointerCancel={onCancel}
                onContextMenu={(e) => e.preventDefault()}
                aria-label="누른 채로 말하기"
              >
                <span className="m-ptt-ic">{ptt.state === "playing" ? "■" : ptt.state === "sending" ? "…" : "●"}</span>
              </button>
            </div>
            <button className="m-icon" aria-label="대화 지우기" onClick={ptt.clear}>⟲</button>
          </div>
        )}
        {!typing && (
          <p className="m-ptt-label">
            {ptt.state === "recording"
              ? `${ptt.toggleMode ? "다시 누르면 보내요" : PTT_LABEL.recording} · ${mmss(ptt.elapsed)}`
              : PTT_LABEL[ptt.state]}
          </p>
        )}
      </footer>
    </main>
  );
}

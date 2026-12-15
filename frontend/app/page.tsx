"use client";

import dynamic from "next/dynamic";
import MusicStage from "./hud/MusicStage";
import TaskStage from "./hud/TaskStage";
import DiskStage from "./hud/DiskStage";
import SecurityStage from "./hud/SecurityStage";
import TimerStage from "./hud/TimerStage";
import StudioStage from "./hud/StudioStage";
import Reactor, { STATUS_KO } from "./hud/Reactor";
import {
  ClockPanel, Dock, LogPanel, ProcessPanel, SystemPanel, TodayPanel, TopRuler, WeatherPanel, useClock,
} from "./hud/panels";
import { useJarvis } from "./hud/useJarvis";
import MobileHud from "./hud/MobileHud";
import { useEffect, useState } from "react";

// 지도 라이브러리는 브라우저(window)가 있어야 해서 서버 렌더링에서 뺀다
const MapStage = dynamic(() => import("./hud/MapStage"), { ssr: false });

const SCENE_HOLD_MS = 45_000; // 대화가 끝난 뒤 작업 화면(지도·할 일·타이머)을 남겨 두는 시간

// 휴대폰(좁은 화면, 또는 Tailscale 주소로 연 터치 기기)이면 모바일 화면
function useIsMobile() {
  const [m, setM] = useState(false);
  useEffect(() => {
    const q = window.matchMedia("(max-width: 820px), (pointer: coarse) and (max-width: 1100px)");
    const f = () => setM(q.matches);
    f();
    q.addEventListener("change", f);
    return () => q.removeEventListener("change", f);
  }, []);
  return m;
}

export default function Home() {
  const j = useJarvis();
  const now = useClock();
  const mobile = useIsMobile();

  const conversing = j.status !== "listening" && j.status !== "offline" && j.status !== "starting";
  const t = now?.getTime() ?? 0;
  const sceneActive = j.scene && (conversing || t - j.scene.ts < SCENE_HOLD_MS);
  const musicActive = j.music.playing && !!j.music.title;
  // 곧 끝나는 타이머(1분 이내)나 돌아가는 스톱워치가 있으면 평소에도 타이머 화면
  const chronoLive = j.timers.stopwatch.running || j.timers.timers.some((x) => x.ends * 1000 - t < 60_000);
  const stage = sceneActive ? j.scene!.kind : musicActive ? "music" : chronoLive ? "timer" : "reactor";

  if (mobile) return <MobileHud j={j} now={now} stage={stage} />;

  return (
    <main className="hud">
      <div className="bg-grid" />
      <div className="bg-vignette" />

      <header className="topbar">
        <TopRuler now={now} />
        <div className="brand">
          <span className="b-line" />
          <h1>J.A.R.V.I.S</h1>
          <span className="b-sub">PERSONAL AI SYSTEM · MK-I</span>
          <span className="b-line" />
        </div>
        <div className={`link ${j.status === "offline" ? "down" : ""}`}>
          <span className="lock">◈ VOICE LOCK</span>
          {j.presence && j.presence.state !== "unknown" && (
            <span className={`presence ${j.presence.state}`}>{j.presence.state === "home" ? "⌂ HOME" : "◌ AWAY MODE"}</span>
          )}
          {j.place && <span className="here">⌖ {j.place}</span>}
          <i /> {j.status === "offline" ? "LINK LOST" : "SYSTEM ONLINE"}
        </div>
      </header>

      <aside className="col left">
        <ClockPanel now={now} />
        <SystemPanel system={j.system} />
        <TodayPanel today={j.today} timers={j.timers} clock={now} />
      </aside>

      <section className="center">
        <div className={`stage stage-${stage}`}>
          {stage === "reactor" && <Reactor status={j.status} audio={j.audio} size={460} />}
          {j.mapEvents.length > 0 && (
            <div className={`stage-layer ${stage === "map" ? "show" : "hide"}`}>
              <MapStage events={j.mapEvents} />
            </div>
          )}
          {stage === "music" && <MusicStage music={j.music} audio={j.audio} />}
          {stage === "task" && <TaskStage today={j.today} events={j.taskEvents} question={j.question} />}
          {stage === "timer" && <TimerStage timers={j.timers} fired={j.fired} />}
          {stage === "disk" && <DiskStage events={j.diskEvents} question={j.question} />}
          {stage === "security" && <SecurityStage events={j.secEvents} question={j.question} />}
          {stage === "studio" && j.studio && <StudioStage data={j.studio} />}
          {stage !== "reactor" && (
            <div className="mini-reactor">
              <Reactor status={j.status} audio={j.audio} size={92} compact />
            </div>
          )}
        </div>

        <div className="status-line">
          <span className={`dot s-${j.status}`} />
          {STATUS_KO[j.status]}
        </div>
        <div className="captions">
          {j.question && <p className="cap-q">{j.question}</p>}
          {j.subtitle && <p key={j.subtitle} className="cap-a">{j.subtitle}</p>}
          {j.notice && <p className="cap-n">{j.notice}</p>}
        </div>
      </section>

      <aside className="col right">
        <WeatherPanel weather={j.weather} />
        <ProcessPanel steps={j.steps} question={j.question} />
        <LogPanel log={j.log} />
      </aside>

      <footer className="bottom">
        <Dock
          modules={j.modules}
          voiceActive={["recording", "followup", "transcribing"].includes(j.status)}
          musicPlaying={musicActive}
        />
      </footer>
    </main>
  );
}

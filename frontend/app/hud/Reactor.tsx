"use client";

import { useEffect, useRef, type RefObject } from "react";
import type { Audio, Status } from "./useJarvis";

export const STATUS_LABEL: Record<Status, string> = {
  offline: "OFFLINE",
  starting: "BOOTING",
  listening: "STANDBY",
  responding: "YES SIR",
  recording: "LISTENING",
  followup: "GO AHEAD",
  transcribing: "ANALYZING",
  thinking: "PROCESSING",
  speaking: "RESPONDING",
};

export const STATUS_KO: Record<Status, string> = {
  offline: "백엔드 연결 끊김",
  starting: "시스템 기동 중",
  listening: "\"헤이 자비스\" 대기 중",
  responding: "응답 중",
  recording: "듣고 있습니다",
  followup: "말씀하세요",
  transcribing: "음성 분석 중",
  thinking: "생각 중",
  speaking: "답변 중",
};

const ticks = Array.from({ length: 120 }, (_, i) => i);
const segs = Array.from({ length: 36 }, (_, i) => i);

function arc(r: number, a0: number, a1: number) {
  // 서버와 브라우저의 삼각함수 끝자리 차이로 생기는 hydration 경고를 막기 위해 반올림
  const p = (a: number) => [r * Math.cos((a * Math.PI) / 180), r * Math.sin((a * Math.PI) / 180)].map((v) => Math.round(v * 1000) / 1000);
  const [x0, y0] = p(a0);
  const [x1, y1] = p(a1);
  return `M ${x0} ${y0} A ${r} ${r} 0 ${a1 - a0 > 180 ? 1 : 0} 1 ${x1} ${y1}`;
}

export default function Reactor({
  status, audio, size = 420, compact = false,
}: { status: Status; audio: RefObject<Audio>; size?: number; compact?: boolean }) {
  const ref = useRef<SVGSVGElement>(null);
  const bars = useRef<SVGGElement>(null);

  // 마이크 음량·스펙트럼에 맞춰 안쪽 링과 막대가 움직인다 (React 렌더 없이 직접 갱신)
  useEffect(() => {
    let raf = 0;
    let smooth = 0;
    const loop = () => {
      const a = audio.current;
      const speaking = status === "speaking" || status === "responding";
      const target = speaking ? 0.35 + 0.25 * Math.sin(performance.now() / 120) : Math.min(1, (a?.level ?? 0) * 12);
      smooth += (target - smooth) * 0.25;
      ref.current?.style.setProperty("--lvl", smooth.toFixed(3));
      const g = bars.current;
      if (g && a?.bands?.length) {
        const kids = g.children;
        for (let i = 0; i < kids.length; i++) {
          const b = a.bands[i % a.bands.length] ?? 0;
          const v = speaking ? 0.3 + 0.5 * Math.abs(Math.sin(performance.now() / 160 + i)) : b;
          (kids[i] as SVGElement).setAttribute("y2", String(-118 - v * 26));
        }
      }
      raf = requestAnimationFrame(loop);
    };
    raf = requestAnimationFrame(loop);
    return () => cancelAnimationFrame(raf);
  }, [audio, status]);

  return (
    <svg
      ref={ref}
      className={`reactor s-${status} ${compact ? "compact" : ""}`}
      viewBox="-210 -210 420 420"
      width={size}
      height={size}
    >
      <defs>
        <radialGradient id="core" r="0.5">
          <stop offset="0%" stopColor="var(--c-hot)" stopOpacity="0.95" />
          <stop offset="45%" stopColor="var(--c-main)" stopOpacity="0.55" />
          <stop offset="100%" stopColor="var(--c-main)" stopOpacity="0" />
        </radialGradient>
        <filter id="glow" x="-50%" y="-50%" width="200%" height="200%">
          <feGaussianBlur stdDeviation="2.4" result="b" />
          <feMerge>
            <feMergeNode in="b" />
            <feMergeNode in="SourceGraphic" />
          </feMerge>
        </filter>
      </defs>

      <g filter="url(#glow)">
        {/* 가장 바깥: 눈금 링 */}
        <g className="spin slow">
          {ticks.map((i) => (
            <line
              key={i}
              x1="0" y1={i % 10 === 0 ? -200 : -196} x2="0" y2="-188"
              transform={`rotate(${i * 3})`}
              className={i % 10 === 0 ? "tick major" : "tick"}
            />
          ))}
        </g>
        {/* 끊긴 호 링 */}
        <g className="spin rev mid">
          <path d={arc(176, -80, 40)} className="ring thick" />
          <path d={arc(176, 60, 150)} className="ring thick" />
          <path d={arc(176, 170, 250)} className="ring thin" />
        </g>
        <g className="spin fast">
          {segs.map((i) => (
            <path key={i} d={arc(160, i * 10, i * 10 + 6)} className={i % 4 === 0 ? "seg on" : "seg"} />
          ))}
        </g>
        <circle r="146" className="ring thin dim" />
        {/* 스펙트럼 막대 */}
        <g ref={bars} className="bars">
          {Array.from({ length: 72 }, (_, i) => (
            <line key={i} x1="0" y1="-118" x2="0" y2="-120" transform={`rotate(${i * 5})`} />
          ))}
        </g>
        <g className="spin rev slow">
          <path d={arc(108, 0, 100)} className="ring thick" />
          <path d={arc(108, 180, 280)} className="ring thick" />
        </g>
        <circle r="96" className="ring thin" strokeDasharray="2 6" />
        {/* 음량에 반응하는 안쪽 링 */}
        <circle r="82" className="ring pulse" />
        <circle r="70" fill="url(#core)" className="core" />
        <circle r="46" className="ring thin bright" />
        <g className="spin mid">
          <path d={arc(58, 0, 60)} className="ring thick" />
          <path d={arc(58, 120, 180)} className="ring thick" />
          <path d={arc(58, 240, 300)} className="ring thick" />
        </g>
      </g>
      {!compact && (
        <>
          <text y="-6" className="r-title">J.A.R.V.I.S</text>
          <text y="16" className="r-status">{STATUS_LABEL[status]}</text>
        </>
      )}
    </svg>
  );
}

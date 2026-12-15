"use client";

import { useMemo } from "react";
import type { MapEvent } from "./useJarvis";

type Folder = { name: string; path: string; gb: number };
type Cand = { id: string; label: string; level: "safe" | "review" | "manual"; gb: number; path: string; count?: number };

const LEVEL: Record<Cand["level"], [string, string]> = {
  safe: ["안전", "lv-safe"],
  review: ["확인", "lv-review"],
  manual: ["판단", "lv-manual"],
};

/** 디스크 분석 이벤트(start/step/result/pending/cleaned)를 화면 상태로 접는다. */
function useDisk(events: MapEvent[]) {
  return useMemo(() => {
    type Vol = { total: number; used: number; free: number };
    let vol = null as Vol | null;
    let result = null as MapEvent | null;
    const steps: string[] = [];
    let pending = "";
    let cleaned = null as { freed: number; free: number } | null;
    for (const ev of events) {
      if (ev.kind === "start") vol = { total: ev.total, used: ev.used, free: ev.free };
      else if (ev.kind === "step") { if (steps[steps.length - 1] !== ev.label) steps.push(ev.label); }
      else if (ev.kind === "result") {
        result = ev;
        vol = { total: ev.total, used: ev.used, free: ev.free };
      } else if (ev.kind === "pending") pending = ev.label;
      else if (ev.kind === "cleaned") {
        cleaned = { freed: ev.freed, free: ev.free };
        pending = "";
        if (vol) vol = { total: vol.total, free: ev.free, used: +(vol.total - ev.free).toFixed(1) };
      }
    }
    return { vol, result, steps, pending, cleaned };
  }, [events]);
}

export default function DiskStage({ events, question }: { events: MapEvent[]; question: string }) {
  const { vol, result, steps, pending, cleaned } = useDisk(events);
  const scanning = !result && !cleaned;
  const usedPct = vol ? vol.used / vol.total : 0;
  const R = 74;
  const C = 2 * Math.PI * R;

  // 용량 많이 쓰는 곳: 홈 최상위 + Library 안쪽을 들여쓰기로
  const rows = useMemo(() => {
    if (!result) return [] as (Folder & { sub?: boolean })[];
    const out: (Folder & { sub?: boolean })[] = [];
    for (const f of (result.folders as Folder[]).slice(0, 5)) {
      out.push(f);
      if (f.name === "Library") {
        for (const s of (result.breakdown?.Library as Folder[] | undefined)?.slice(0, 3) ?? []) out.push({ ...s, sub: true });
      }
    }
    return out.slice(0, 8);
  }, [result]);
  const maxGb = Math.max(1, ...rows.map((r) => r.gb));
  const cands = ((result?.candidates as Cand[] | undefined) ?? []).slice(0, 8);

  return (
    <div className="diskstage">
      <div className="ds-head">
        <span className="tag">STORAGE</span>
        <span className="ds-q">{question || "디스크 분석"}</span>
        {result && <span className="ds-time">SCAN {result.seconds}s</span>}
      </div>

      <div className="ds-left">
        <div className={`ds-donut ${scanning ? "scan" : ""}`}>
          <svg viewBox="0 0 180 180">
            <circle className="dn-track" cx="90" cy="90" r={R} />
            <circle className={`dn-used ${usedPct > 0.85 ? "hot" : ""}`} cx="90" cy="90" r={R}
              strokeDasharray={`${(C * usedPct).toFixed(1)} ${C.toFixed(1)}`} transform="rotate(-90 90 90)" />
            {scanning && <circle className="dn-sweep" cx="90" cy="90" r={R - 14} />}
          </svg>
          <div className="dn-center">
            <b>{vol ? Math.round(vol.free) : "—"}<small>GB</small></b>
            <span>남은 공간{vol ? ` · ${Math.round((vol.free / vol.total) * 100)}%` : ""}</span>
            {vol && <em>{Math.round(vol.used)} / {Math.round(vol.total)} GB 사용</em>}
          </div>
        </div>

        {result && (
          <div className="ds-reclaim">
            <div><span className="lv-safe">바로 정리 가능</span><b>{result.safe_gb}<small>GB</small></b></div>
            <div><span className="lv-review">확인 후 정리</span><b>{result.review_gb}<small>GB</small></b></div>
          </div>
        )}
        {cleaned && (
          <div className="ds-cleaned">정리 완료 · {cleaned.freed}GB 확보 · 남은 공간 {cleaned.free}GB</div>
        )}
        {pending && <div className="ds-pending">◆ {pending}<small>"응"이라고 하면 정리합니다</small></div>}

        <ol className="ds-steps">
          {steps.slice(-4).map((s, i, a) => (
            <li key={`${i}-${s}`} className={i === a.length - 1 && scanning ? "active" : "done"}>{s}</li>
          ))}
        </ol>
      </div>

      <div className="ds-right">
        <div className="ts-sub">용량을 많이 쓰는 곳</div>
        {scanning ? (
          <div className="ds-scanbars">{Array.from({ length: 6 }, (_, i) => <i key={i} style={{ animationDelay: `${i * 0.15}s` }} />)}</div>
        ) : (
          <ul className="ds-bars">
            {rows.map((r, i) => (
              <li key={r.path} className={r.sub ? "sub" : ""} style={{ animationDelay: `${i * 0.08}s` }}>
                <span className="nm" title={r.path}>{r.sub ? "└ " : ""}{r.name}</span>
                <span className="bar"><i style={{ width: `${(r.gb / maxGb) * 100}%` }} /></span>
                <b>{r.gb}GB</b>
              </li>
            ))}
          </ul>
        )}

        {cands.length > 0 && (
          <>
            <div className="ts-sub" style={{ marginTop: 14 }}>정리 후보</div>
            <ul className="ds-cands">
              {cands.map((c, i) => (
                <li key={c.id} style={{ animationDelay: `${0.3 + i * 0.08}s` }}>
                  <em className={LEVEL[c.level][1]}>{LEVEL[c.level][0]}</em>
                  <span>{c.label}{c.count ? <small> · {c.count}개</small> : null}</span>
                  <b>{c.gb}GB</b>
                </li>
              ))}
            </ul>
          </>
        )}
      </div>
      <div className="corner tl" /><div className="corner tr" /><div className="corner bl" /><div className="corner br" />
    </div>
  );
}

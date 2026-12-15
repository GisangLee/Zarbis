"use client";

import { useMemo } from "react";
import type { MapEvent } from "./useJarvis";

type Device = { ip: string; name: string; role: string; trusted: boolean; new: boolean; random_mac: boolean };
type Risk = { level: "high" | "medium" | "low"; title: string; fix: string };

const LV: Record<string, [string, string]> = {
  high: ["위험", "sv-high"], medium: ["주의", "sv-med"], low: ["참고", "sv-low"], info: ["정보", "sv-low"],
};

function useSecurity(events: MapEvent[]) {
  return useMemo(() => {
    let result: MapEvent | null = null as MapEvent | null;
    const steps: string[] = [];
    const alerts: any[] = [];
    let scanning = false;
    let auditing = false;
    let audit: MapEvent | null = null as MapEvent | null;
    const sections: any[] = [];
    for (const ev of events) {
      if (ev.kind === "audit_start") { auditing = true; audit = null; sections.length = 0; steps.length = 0; result = null; }
      else if (ev.kind === "audit_section") sections.push(ev.section);
      else if (ev.kind === "audit_result") { audit = ev; auditing = false; }
      else if (ev.kind === "start") { scanning = true; result = null; if (!auditing) steps.length = 0; }
      else if (ev.kind === "step") { if (steps[steps.length - 1] !== ev.label) steps.push(ev.label); }
      else if (ev.kind === "result") { result = ev; scanning = false; }
      else if (ev.kind === "event") alerts.push(ev.event);
    }
    return { result, steps, alerts: alerts.slice(-4).reverse(), scanning: scanning || auditing, auditing, audit, sections };
  }, [events]);
}

const AREAS: [string, string][] = [
  ["malware", "악성코드"], ["packets", "패킷"], ["vulns", "취약점"], ["procs", "위험 프로세스"],
  ["tools", "해킹 도구"], ["root", "root 탈취"], ["kernel", "커널"], ["oslogs", "OS 로그"],
];

export default function SecurityStage({ events, question }: { events: MapEvent[]; question: string }) {
  const { result: r, steps, alerts, scanning, auditing, audit, sections } = useSecurity(events);
  const verdict: string = audit?.verdict ?? (auditing ? "전체 검사 중" : r?.verdict ?? (scanning ? "스캔 중" : alerts.length ? "경보" : "대기"));
  const tone = audit ? (audit.verdict === "위험" ? "alert" : audit.verdict === "주의" ? "warn" : "ok")
    : auditing ? "scan"
    : !r ? (alerts.some((a) => a.severity === "high") ? "alert" : "scan")
    : r.intrusion ? "alert" : (r.risks as Risk[]).some((x) => x.level === "high") ? "warn" : "ok";
  const showAudit = auditing || !!audit;
  const areaList: any[] = audit?.sections ?? sections;
  const devices: Device[] = r?.devices ?? [];
  const gw = devices.find((d) => d.role === "공유기");
  const others = devices.filter((d) => d !== gw);

  const checks: [string, boolean | null | undefined][] = r ? [
    ["방화벽", r.firewall?.enabled],
    ["스텔스 모드", r.firewall?.stealth],
    ["와이파이 암호화", r.wifi?.security ? !r.wifi.weak : null],
    ["DNS", (r.dns ?? []).length ? (r.dns as any[]).every((d) => d.trusted) : null],
    ["디스크 암호화", r.protection?.filevault],
    ["앱 검증", r.protection?.gatekeeper],
    ["시스템 보호", r.protection?.sip],
    ["자비스 잠금", true],
  ] : [];

  return (
    <div className={`secstage tone-${tone}`}>
      <div className="ds-head">
        <span className="tag">DEFENSE GRID</span>
        <span className="ds-q">{question || "보안 점검"}</span>
        {r?.network?.network && <span className="ds-time">NET {r.network.network}</span>}
      </div>

      <div className="sc-left">
        <div className={`sc-shield ${scanning ? "scan" : ""}`}>
          <svg viewBox="0 15 200 170">
            <circle className="sh-ring" cx="100" cy="100" r="88" />
            <circle className="sh-ring2" cx="100" cy="100" r="74" />
            <path className="sh-icon" d="M100 52 L136 66 V100 C136 124 120 140 100 148 C80 140 64 124 64 100 V66 Z" />
            {scanning && <circle className="sh-sweep" cx="100" cy="100" r="80" />}
          </svg>
          <div className="sh-text"><b>{verdict}</b>{audit ? <span>위험 {audit.high} · 주의 {audit.medium}</span> : r && !showAudit && <span>위험 {(r.risks as Risk[]).filter((x) => x.level === "high").length} · 주의 {(r.risks as Risk[]).filter((x) => x.level === "medium").length}</span>}</div>
        </div>

        {showAudit && (
          <ul className="au-areas">
            {AREAS.map(([id, label], i) => {
              const sec = areaList.find((x) => x.id === id);
              const st: string = sec?.status ?? "pending";
              return (
                <li key={id} className={`au-${st}`} style={{ animationDelay: `${i * 0.05}s` }}>
                  <i>{st === "ok" ? "✓" : st === "warn" ? "!" : st === "alert" ? "✕" : st === "skip" ? "–" : "…"}</i>
                  <b>{label}</b>
                  <span>{sec ? (sec.findings.find((f: any) => f.level !== "low")?.title ?? (st === "skip" ? sec.note : "이상 없음")) : "검사 중"}</span>
                </li>
              );
            })}
          </ul>
        )}
        {!showAudit && checks.length > 0 && (
          <ul className="sc-checks">
            {checks.map(([label, ok], i) => (
              <li key={label} className={ok === true ? "ok" : ok === false ? "bad" : "na"} style={{ animationDelay: `${i * 0.06}s` }}>
                <i>{ok === true ? "✓" : ok === false ? "✕" : "–"}</i>{label}
              </li>
            ))}
          </ul>
        )}
        <ol className="ds-steps">
          {steps.slice(-3).map((s, i, a) => (
            <li key={`${i}-${s}`} className={i === a.length - 1 && scanning ? "active" : "done"}>{s}</li>
          ))}
        </ol>
      </div>

      <div className="sc-right">
        <div className="sc-radar">
          <svg viewBox="-125 -92 250 184">
            {[30, 55, 78].map((rad) => <ellipse key={rad} className="rd-ring" rx={rad * 1.45} ry={rad} />)}
            <line className="rd-axis" x1="-115" y1="0" x2="115" y2="0" /><line className="rd-axis" x1="0" y1="-78" x2="0" y2="78" />
            {scanning && <path className="rd-sweep" d="M0 0 L113 0 A113 78 0 0 0 80 -55 Z" />}
            {others.map((d, i) => {
              const a = (i / Math.max(1, others.length)) * Math.PI * 2 - Math.PI / 2;
              const ring = d.role === "이 컴퓨터" ? 30 : d.trusted ? 55 : 78;
              const x = Math.cos(a) * ring * 1.45;
              const y = Math.sin(a) * ring;
              return (
                <g key={d.ip} className={`rd-dev ${d.role === "이 컴퓨터" ? "me" : d.new && !d.trusted ? "new" : "known"}`}
                  style={{ animationDelay: `${0.2 + i * 0.1}s` }}>
                  <line x1="0" y1="0" x2={x} y2={y} />
                  <circle cx={x} cy={y} r={d.role === "이 컴퓨터" ? 5 : 4} />
                  <text x={x} y={y - 8}>{d.role || d.name || d.ip.split(".").slice(-1)[0]}</text>
                </g>
              );
            })}
            <g className="rd-gw"><circle r="8" /><text y="20">{gw ? "공유기" : "?"}</text></g>
          </svg>
          <span className="rd-legend">기기 {devices.length}대 <em className="k">● 아는 기기</em> <em className="n">● 처음 보는 기기</em></span>
        </div>

        {r ? (
          <>
            <div className="ts-sub">위험 요소</div>
            <ul className="sc-risks">
              {(r.risks as Risk[]).length === 0 && <li className="none">발견된 위험 없음</li>}
              {(r.risks as Risk[]).slice(0, 5).map((x, i) => (
                <li key={i} style={{ animationDelay: `${0.3 + i * 0.08}s` }}>
                  <em className={LV[x.level][1]}>{LV[x.level][0]}</em><span>{x.title}</span>
                </li>
              ))}
            </ul>
            {(r.blocked ?? []).length > 0 && (
              <>
                <div className="ts-sub" style={{ marginTop: 10 }}>차단한 공격</div>
                <ul className="sc-risks">
                  {(r.blocked as any[]).slice(-3).reverse().map((b, i) => (
                    <li key={i}><em className="sv-high">차단</em><span>{b.time.slice(5, 16)} · {b.reason}</span></li>
                  ))}
                </ul>
              </>
            )}
          </>
        ) : alerts.length > 0 ? (
          <>
            <div className="ts-sub">실시간 경보</div>
            <ul className="sc-risks">
              {alerts.map((a, i) => (
                <li key={i}><em className={LV[a.severity]?.[1] ?? "sv-low"}>{LV[a.severity]?.[0] ?? a.severity}</em>
                  <span>{a.time.slice(11, 16)} · {a.title}{a.detail?.reason ? ` · ${a.detail.reason}` : a.detail?.ip ? ` · ${a.detail.ip}` : ""}</span></li>
              ))}
            </ul>
          </>
        ) : null}
      </div>
      <div className="corner tl" /><div className="corner tr" /><div className="corner bl" /><div className="corner br" />
    </div>
  );
}

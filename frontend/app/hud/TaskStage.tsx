"use client";

import { useEffect, useMemo, useState } from "react";
import type { EventItem, MapEvent, TaskItem, Today } from "./useJarvis";

const WEEK = ["일", "월", "화", "수", "목", "금", "토"];
const pad = (n: number) => String(n).padStart(2, "0");
const ymd = (d: Date) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
const hm = (iso: string) => {
  const d = new Date(iso);
  return `${pad(d.getHours())}:${pad(d.getMinutes())}`;
};
const hourOf = (iso: string) => {
  const d = new Date(iso);
  return d.getHours() + d.getMinutes() / 60;
};

/** 오늘 요약(today)에 이번 대화의 도구 결과(events)를 겹쳐서 화면에 보일 목록을 만든다. */
function useBoard(today: Today | null, events: MapEvent[]) {
  return useMemo(() => {
    let tasks: TaskItem[] = [...(today?.tasks ?? [])];
    let evs: EventItem[] = [...(today?.events ?? [])];
    let date = today?.date ?? ymd(new Date());
    const fresh = new Set<string>(); // 방금 추가된 것
    const justDone = new Set<string>(); // 방금 완료한 것
    let pending: { id: string; summary: string } | null = null;
    const steps: string[] = [];
    let mode: "tasks" | "events" | "both" = "both";

    const upsertTask = (t: TaskItem) => {
      tasks = tasks.some((x) => x.id === t.id) ? tasks.map((x) => (x.id === t.id ? t : x)) : [t, ...tasks];
    };
    for (const ev of events) {
      switch (ev.kind) {
        case "tasks": {
          const done = tasks.filter((t) => t.status === "completed");
          tasks = [...ev.items, ...done.filter((d) => !ev.items.some((i: TaskItem) => i.id === d.id))];
          steps.push(`할 일 동기화 · ${ev.items.length}건 수신`);
          mode = mode === "events" ? "both" : "tasks";
          break;
        }
        case "events":
          if (ev.start && ev.start !== date && ev.days === 1) date = ev.start; // "내일 일정"이면 내일 시간축
          evs = (ev.items as EventItem[]).filter((e) => e.start.slice(0, 10) === date);
          steps.push(`캘린더 동기화 · ${ev.items.length}건 수신`);
          mode = mode === "tasks" ? "both" : "events";
          break;
        case "step":
          steps.push(ev.label);
          break;
        case "task_added":
          upsertTask(ev.item);
          fresh.add(ev.item.id);
          steps.push(`할 일 등록 · ${ev.item.title}`);
          break;
        case "task_done":
          upsertTask({ ...ev.item, status: "completed" });
          justDone.add(ev.item.id);
          steps.push(`완료 처리 · ${ev.item.title}`);
          break;
        case "event_added":
          if (ev.item.start.slice(0, 10) !== date) date = ev.item.start.slice(0, 10);
          evs = [...evs.filter((e) => e.id !== ev.item.id), ev.item];
          fresh.add(ev.item.id);
          steps.push(`일정 등록 · ${ev.item.title} ${ev.item.all_day ? "" : hm(ev.item.start)}`);
          break;
        case "pending":
          pending = { id: ev.id, summary: ev.summary };
          steps.push("승인 대기 · 음성 확인 필요");
          break;
        case "event_deleted":
          evs = evs.filter((e) => e.id !== ev.id);
          if (pending?.id === ev.id) pending = null;
          steps.push(`삭제 완료 · ${ev.summary}`);
          break;
      }
    }
    evs.sort((a, b) => a.start.localeCompare(b.start));
    const open = tasks.filter((t) => t.status !== "completed");
    const done = tasks.filter((t) => t.status === "completed");
    return { open, done, evs, date, fresh, justDone, pending, steps, mode };
  }, [today, events]);
}

function dueLabel(due: string | undefined, today: string) {
  if (!due) return { text: "", cls: "" };
  if (due < today) return { text: "기한 지남", cls: "over" };
  if (due === today) return { text: "오늘", cls: "soon" };
  const d = new Date(due);
  const diff = Math.round((d.getTime() - new Date(today).getTime()) / 86_400_000);
  return { text: diff === 1 ? "내일" : `${d.getMonth() + 1}/${d.getDate()} (${WEEK[d.getDay()]})`, cls: "" };
}

export default function TaskStage({ today, events, question }: { today: Today | null; events: MapEvent[]; question: string }) {
  const b = useBoard(today, events);
  const [now, setNow] = useState(() => new Date());
  const [shown, setShown] = useState(0); // 완료율: 0에서 올라가는 연출
  useEffect(() => {
    const t = setInterval(() => setNow(new Date()), 30_000);
    return () => clearInterval(t);
  }, []);

  const total = b.open.length + b.done.length;
  const ratio = total ? b.done.length / total : 0;
  useEffect(() => {
    const t = setTimeout(() => setShown(ratio), 250);
    return () => clearTimeout(t);
  }, [ratio]);

  const todayStr = ymd(now);
  const isToday = b.date === todayStr;
  const timed = b.evs.filter((e) => !e.all_day);
  const allDay = b.evs.filter((e) => e.all_day);
  const dueOnDate = b.open.filter((t) => t.due === b.date);
  const first = Math.min(8, ...timed.map((e) => Math.floor(hourOf(e.start))));
  const last = Math.max(21, ...timed.map((e) => Math.ceil(hourOf(e.end))));
  const span = last - first;
  const y = (h: number) => `${((h - first) / span) * 100}%`;
  const d = new Date(b.date);
  const C = 2 * Math.PI * 30;

  if (today && !today.connected) {
    return (
      <div className="taskstage">
        <div className="ts-empty">Google 계정이 연결되지 않았습니다<small>README의 Google 연결을 참고해 주세요</small></div>
      </div>
    );
  }

  return (
    <div className="taskstage">
      <header className="ts-head">
        <span className="tag">TASK OPS</span>
        <span className="ts-q">{question ? `“${question}”` : "오늘의 작전 보드"}</span>
        <div className="ts-progress">
          <svg viewBox="-36 -36 72 72">
            <circle r="30" className="cr-track" />
            <circle r="30" className="cr-sec" strokeDasharray={`${shown * C} ${C}`} transform="rotate(-90)" />
          </svg>
          <div>
            <b>{b.done.length}<small>/{total}</small></b>
            <span>오늘 완료</span>
          </div>
        </div>
      </header>

      <section className="ts-timeline">
        <div className="ts-sub">
          {isToday ? "TODAY" : "SCHEDULE"} · {d.getMonth() + 1}월 {d.getDate()}일 ({WEEK[d.getDay()]})
        </div>
        {(allDay.length > 0 || dueOnDate.length > 0) && (
          <div className="ts-allday">
            {allDay.map((e) => <span key={e.id} className={b.fresh.has(e.id) ? "fresh" : ""}>▬ {e.title}</span>)}
            {dueOnDate.map((t) => <span key={t.id} className="due">◆ 마감 · {t.title}</span>)}
          </div>
        )}
        <div className="ts-axis">
          {Array.from({ length: span + 1 }, (_, i) => (
            <div key={i} className="ts-hour" style={{ top: y(first + i) }}><span>{pad(first + i)}</span></div>
          ))}
          {timed.map((e, i) => (
            <div
              key={e.id}
              className={`ts-event ${b.fresh.has(e.id) ? "fresh" : ""} ${isToday && hourOf(e.end) < now.getHours() + now.getMinutes() / 60 ? "past" : ""}`}
              style={{
                top: y(hourOf(e.start)),
                height: `max(26px, calc(${y(hourOf(e.end))} - ${y(hourOf(e.start))}))`,
                animationDelay: `${0.15 + i * 0.12}s`,
              }}
            >
              <b>{hm(e.start)}</b> {e.title}
              {e.location && <small>{e.location}</small>}
            </div>
          ))}
          {isToday && (
            <div className="ts-now" style={{ top: y(now.getHours() + now.getMinutes() / 60) }}>
              <span>NOW {pad(now.getHours())}:{pad(now.getMinutes())}</span>
            </div>
          )}
          {timed.length === 0 && <div className="ts-none">일정 없음</div>}
        </div>
      </section>

      <section className="ts-missions">
        <div className="ts-sub">MISSION LIST · {b.open.length} OPEN</div>
        <ol className="ts-list">
          {b.open.length === 0 && <li className="ts-none">남은 할 일이 없습니다</li>}
          {b.open.map((t, i) => {
            const due = dueLabel(t.due, todayStr);
            return (
              <li key={t.id} className={b.fresh.has(t.id) ? "fresh" : ""} style={{ animationDelay: `${0.1 + i * 0.09}s` }}>
                <i className="box" />
                <span className="idx">{pad(i + 1)}</span>
                <span className="ttl">{t.title}{t.notes && <small>{t.notes}</small>}</span>
                {due.text && <em className={due.cls}>{due.text}</em>}
              </li>
            );
          })}
        </ol>
        {b.done.length > 0 && (
          <>
            <div className="ts-sub done">COMPLETED · {b.done.length}</div>
            <ol className="ts-list done">
              {b.done.map((t) => (
                <li key={t.id} className={b.justDone.has(t.id) ? "justdone" : ""}>
                  <i className="box checked" />
                  <span className="ttl">{t.title}</span>
                </li>
              ))}
            </ol>
          </>
        )}
      </section>

      {b.pending && (
        <div className="ts-pending">
          <span className="tag warn">AWAITING CONFIRMATION</span>
          <b>{b.pending.summary}</b>
          <small>&quot;응&quot;이라고 말하면 실행, &quot;아니&quot;라고 하면 취소합니다</small>
        </div>
      )}

      <ol className="map-steps ts-steps">
        {b.steps.map((s, i) => (
          <li key={i} className={i === b.steps.length - 1 ? "active" : "done"}>
            <span className="idx">{pad(i + 1)}</span>{s}
          </li>
        )).slice(-3)}
      </ol>
      <div className="corner tl" /><div className="corner tr" /><div className="corner bl" /><div className="corner br" />
    </div>
  );
}

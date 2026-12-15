"use client";

import type { Studio } from "./useJarvis";

const MARK = { done: "✓", active: "●", todo: "" } as const;

/** 프로젝트 공정 현황판: 단계 진행, 테스트 판정, 지금 보여 줄 산출물 그림. 누르는 것은 없다 (음성 전용). */
export default function StudioStage({ data }: { data: Studio }) {
  return (
    <div className="studio">
      <header className="st-head">
        <div>
          <span className="st-tag">PROJECT</span>
          <h2>{data.name}</h2>
          {data.summary && <p>{data.summary}</p>}
        </div>
        <b className={`st-status ${data.status}`}>{data.status_ko}</b>
      </header>

      <ol className="st-line">
        {data.stages.map((s, i) => (
          <li key={s.key} className={s.state === "active" ? `active ${data.status}` : s.state}>
            <i>{MARK[s.state] || i + 1}</i>
            <span>{s.label}</span>
          </li>
        ))}
      </ol>

      <div className="st-body">
        {data.image ? (
          <figure>
            {/* 백엔드가 보낸 data URL 이라 next/image 최적화 대상이 아니다 */}
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img src={data.image} alt={data.caption || data.name} />
            {data.caption && <figcaption>{data.caption}</figcaption>}
          </figure>
        ) : (
          data.caption && <p className="st-cap">{data.caption}</p>
        )}
        {data.qa && (
          <dl className="st-qa">
            <div className="ok"><dt>통과</dt><dd>{data.qa.passed}</dd></div>
            <div className={data.qa.failed ? "bad" : ""}><dt>불합격</dt><dd>{data.qa.failed}</dd></div>
            <div className={data.qa.untested ? "warn" : ""}><dt>미확인</dt><dd>{data.qa.untested}</dd></div>
          </dl>
        )}
      </div>
      {data.url && <p className="st-url">개발 서버 · {data.url.replace(/^https?:\/\//, "")}</p>}
    </div>
  );
}

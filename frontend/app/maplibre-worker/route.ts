// MapLibre 6은 지도 작업 파일(worker)을 자기 파일 옆에서 찾는데, 번들러가 그 경로를 바꿔 버린다.
// 그래서 설치된 원본 파일을 이 주소로 그대로 내보낸다 (패키지를 업데이트해도 버전이 맞음).
import { readFile } from "node:fs/promises";
import path from "node:path";

export async function GET() {
  const file = path.join(process.cwd(), "node_modules/maplibre-gl/dist/maplibre-gl-worker.mjs");
  return new Response(await readFile(file), {
    headers: { "content-type": "text/javascript; charset=utf-8", "cache-control": "public, max-age=3600" },
  });
}

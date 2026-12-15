import type { MetadataRoute } from "next";

// 휴대폰 Chrome "홈 화면에 추가" → 주소창 없는 앱처럼 열림
export default function manifest(): MetadataRoute.Manifest {
  return {
    name: "JARVIS",
    short_name: "JARVIS",
    start_url: "/",
    display: "standalone",
    orientation: "portrait",
    background_color: "#020912",
    theme_color: "#020912",
    icons: [{ src: "/icon", sizes: "512x512", type: "image/png" }],
  };
}

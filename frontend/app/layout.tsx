import type { Metadata, Viewport } from "next";
import { Orbitron, Rajdhani } from "next/font/google";
import "./globals.css";

// HUD 글꼴: 제목·숫자는 Orbitron, 본문은 Rajdhani (한글은 시스템 글꼴로 대체)
const orbitron = Orbitron({ variable: "--font-hud", subsets: ["latin"] });
const rajdhani = Rajdhani({ variable: "--font-body", subsets: ["latin"], weight: ["400", "500", "600", "700"] });

export const metadata: Metadata = {
  title: "JARVIS",
  description: "JARVIS client",
  appleWebApp: { capable: true, title: "JARVIS", statusBarStyle: "black-translucent" },
};

// 휴대폰: 화면 끝(노치·제스처 바)까지 쓰고, 확대 없이 앱처럼
export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  maximumScale: 1,
  viewportFit: "cover",
  themeColor: "#020912",
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="ko" className={`${orbitron.variable} ${rajdhani.variable}`}>
      <body>{children}</body>
    </html>
  );
}

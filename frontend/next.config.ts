import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // ./jarvis.sh deploy 는 운영 중인 화면을 건드리지 않게 다른 폴더에 먼저 빌드한 뒤 바꿔 끼운다
  distDir: process.env.NEXT_DIST_DIR || ".next",
  /* config options here */
  cacheComponents: true,
  partialPrefetching: true,
};

export default nextConfig;

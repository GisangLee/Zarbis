import { ImageResponse } from "next/og";

export const size = { width: 512, height: 512 };
export const contentType = "image/png";

// 앱 아이콘: 어두운 바탕에 빛나는 원형 반응로
export default function Icon() {
  return new ImageResponse(
    (
      <div style={{ width: "100%", height: "100%", display: "flex", alignItems: "center", justifyContent: "center",
                    background: "radial-gradient(circle, #06233d 0%, #020912 70%)" }}>
        <div style={{ width: 360, height: 360, borderRadius: 999, border: "18px solid #29c5ff", display: "flex",
                      alignItems: "center", justifyContent: "center", boxShadow: "0 0 80px #29c5ff" }}>
          <div style={{ width: 170, height: 170, borderRadius: 999, background: "#c8f7ff",
                        boxShadow: "0 0 90px #29c5ff" }} />
        </div>
      </div>
    ),
    size,
  );
}

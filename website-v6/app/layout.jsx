import "../style.css";
import "../fallback.css";
import "../live.css";
import "../player-activity.css";

export const metadata = {
  title: "Clickthrough — Live website checks",
  icons: { icon: "/assets/cursor.svg" },
  robots: { index: false, follow: false },
};

export const viewport = {
  width: "device-width",
  initialScale: 1,
  viewportFit: "cover",
  themeColor: "#000000",
};

export default function RootLayout({ children }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}

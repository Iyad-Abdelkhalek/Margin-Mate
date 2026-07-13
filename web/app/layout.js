import "./globals.css";
import { Fraunces, Outfit, IBM_Plex_Mono } from "next/font/google";
import Nav from "../components/Nav";

const display = Fraunces({ subsets: ["latin"], weight: ["500", "600", "700"], variable: "--font-display" });
const body = Outfit({ subsets: ["latin"], weight: ["300", "400", "500", "600"], variable: "--font-body" });
const mono = IBM_Plex_Mono({ subsets: ["latin"], weight: ["400", "500", "600"], variable: "--font-mono" });

export const metadata = {
  title: "Margin Mate — Dashboard",
  description: "Orders, tracking, and eBay listings — one source of truth.",
};

export default function RootLayout({ children }) {
  return (
    <html lang="en" className={`${display.variable} ${body.variable} ${mono.variable}`}>
      <body>
        <div className="shell">
          <aside className="sidebar">
            <div className="brand">
              <span className="brand-name">Margin<em>Mate</em></span>
              <span className="brand-sub">Reseller Cloud</span>
            </div>
            <Nav />
            <div className="sidebar-foot">
              Every sale, every cent,<br />every margin.
            </div>
          </aside>
          <main className="main">{children}</main>
        </div>
      </body>
    </html>
  );
}

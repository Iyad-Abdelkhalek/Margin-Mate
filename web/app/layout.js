import "./globals.css";
import { Fraunces, Outfit, IBM_Plex_Mono } from "next/font/google";

const display = Fraunces({ subsets: ["latin"], weight: ["500", "600", "700"], variable: "--font-display" });
const body = Outfit({ subsets: ["latin"], weight: ["300", "400", "500", "600"], variable: "--font-body" });
const mono = IBM_Plex_Mono({ subsets: ["latin"], weight: ["400", "500", "600"], variable: "--font-mono" });

export const metadata = {
  title: { default: "Margin Mate — Know your margin on every sale", template: "%s — Margin Mate" },
  description:
    "The reseller's ledger. Forward your order emails and Margin Mate tracks every parcel, lists to eBay, checks sold prices, and hands you tax-ready numbers.",
};

export const viewport = {
  themeColor: "#14301f",
};

export default function RootLayout({ children }) {
  return (
    <html lang="en" className={`${display.variable} ${body.variable} ${mono.variable}`}>
      <body>{children}</body>
    </html>
  );
}

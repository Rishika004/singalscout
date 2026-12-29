import type { Metadata } from "next";
import { JetBrains_Mono, Public_Sans } from "next/font/google";
import { Shell } from "@/components/shell";
import { Providers } from "./providers";
import "./globals.css";

const sans = Public_Sans({ subsets: ["latin"], variable: "--font-sans", display: "swap" });
const mono = JetBrains_Mono({ subsets: ["latin"], variable: "--font-mono", display: "swap" });

export const metadata: Metadata = {
  title: { default: "SignalScout", template: "%s · SignalScout" },
  description: "Find companies by the tools they run, with the evidence to prove it.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className={`${sans.variable} ${mono.variable}`}>
      <body className="min-h-screen antialiased">
        <Providers>
          <Shell>{children}</Shell>
        </Providers>
      </body>
    </html>
  );
}

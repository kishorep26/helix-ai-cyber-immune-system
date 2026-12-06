import { Analytics } from "@vercel/analytics/next";
import type { Metadata } from "next";
import { JetBrains_Mono, Rajdhani } from "next/font/google";
import type { ReactNode } from "react";

import "./globals.css";

const jetbrains = JetBrains_Mono({ subsets: ["latin"], variable: "--font-jetbrains" });
const rajdhani = Rajdhani({
  subsets: ["latin"],
  weight: ["500", "600", "700"],
  variable: "--font-rajdhani",
});

export const metadata: Metadata = {
  title: "Helix — autonomous on-call agent",
  description:
    "An LLM agent that investigates production alerts with tools, proposes remediations, and waits for human approval on risky actions.",
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body className={`${jetbrains.variable} ${rajdhani.variable} antialiased`}>{children}
        <Analytics />
      </body>
    </html>
  );
}

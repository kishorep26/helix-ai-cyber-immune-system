import type { AppProps } from "next/app";
import localFont from "next/font/local";

import "@/styles/globals.css";

const archivo = localFont({
  src: "../public/fonts/archivo-latin.woff2",
  weight: "400 600",
  variable: "--font-archivo",
});
const mono = localFont({
  src: "../public/fonts/spline-sans-mono-latin.woff2",
  weight: "400",
  variable: "--font-mono",
  // Only evidence and commands use it, and no page shows them first.
  preload: false,
  adjustFontFallback: false,
});

export default function App({ Component, pageProps }: AppProps) {
  return (
    <div className={`site ${archivo.variable} ${mono.variable}`}>
      <Component {...pageProps} />
    </div>
  );
}

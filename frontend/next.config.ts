import type { NextConfig } from "next";

const development = process.env.NODE_ENV === "development";

/**
 * Nothing is loaded from anywhere but this site, and nothing inline runs. The pages need no
 * exception: Next.js puts only data, and no code, into the HTML of these pages. The development
 * server does need two.
 */
const policy = [
  "default-src 'none'",
  `script-src 'self'${development ? " 'unsafe-eval'" : ""}`,
  `style-src 'self'${development ? " 'unsafe-inline'" : ""}`,
  "img-src 'self'",
  "font-src 'self'",
  "connect-src 'self'",
  "manifest-src 'self'",
  "base-uri 'none'",
  "form-action 'none'",
  "frame-ancestors 'none'",
].join("; ");

const nextConfig: NextConfig = {
  poweredByHeader: false,
  reactStrictMode: true,
  async headers() {
    return [
      {
        // The API sends its own headers.
        source: "/((?!api/).*)",
        headers: [
          { key: "Content-Security-Policy", value: policy },
          { key: "Cross-Origin-Opener-Policy", value: "same-origin" },
          { key: "Permissions-Policy", value: "camera=(), geolocation=(), microphone=()" },
          { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
          { key: "Strict-Transport-Security", value: "max-age=63072000" },
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "X-Frame-Options", value: "DENY" },
        ],
      },
      ...["/watch", "/manage", "/status/:path*"].map((source) => ({
        // Their addresses are for the people who have them.
        source,
        headers: [
          { key: "Referrer-Policy", value: "no-referrer" },
          { key: "X-Robots-Tag", value: "noindex" },
        ],
      })),
      {
        // The icon changes its colours with the browser's theme, in a style of its own.
        source: "/icon.svg",
        headers: [
          { key: "Content-Security-Policy", value: "default-src 'none'; style-src 'unsafe-inline'" },
        ],
      },
    ];
  },
  async rewrites() {
    // On Vercel the platform sends /api/* to the Python service. Elsewhere this does.
    if (process.env.VERCEL) return [];
    const api = process.env.HELIX_API_URL ?? "http://localhost:8000";
    return [{ source: "/api/:path*", destination: `${api}/api/:path*` }];
  },
};

export default nextConfig;

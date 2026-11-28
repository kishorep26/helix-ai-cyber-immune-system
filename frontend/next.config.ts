import type { NextConfig } from "next";

// On Vercel the API is served from the same origin (/api/* is routed to the Python service), so
// the client uses relative URLs. Elsewhere it defaults to the local API on :8000.
const apiUrl = process.env.NEXT_PUBLIC_API_URL ?? (process.env.VERCEL ? "" : "http://localhost:8000");

const nextConfig: NextConfig = {
  env: { NEXT_PUBLIC_API_URL: apiUrl },
  // The Docker image runs the self-contained server; `next start` locally needs the default.
  output: process.env.NEXT_STANDALONE === "1" ? "standalone" : undefined,
  poweredByHeader: false,
};

export default nextConfig;

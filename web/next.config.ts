import type { NextConfig } from "next";

// Browser talks only to Next; Next proxies /api/* to the Python API so the session cookie is same-origin
// and no venue/LLM key ever reaches the browser.
const API_URL = process.env.API_URL ?? "http://localhost:8000";

const nextConfig: NextConfig = {
  output: "standalone",
  compress: false, // gzip buffers the proxied SSE stream
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${API_URL}/api/:path*` }];
  },
};

export default nextConfig;

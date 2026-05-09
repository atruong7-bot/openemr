import type { NextConfig } from "next"
import path from "node:path"

const nextConfig: NextConfig = {
  // Pin Turbopack's workspace root to this dir so it doesn't pick up the
  // OpenEMR repo root by mistake (we share a parent dir with the PHP repo).
  turbopack: {
    root: path.join(__dirname),
  },
}

export default nextConfig

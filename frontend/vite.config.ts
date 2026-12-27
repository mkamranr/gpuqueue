import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

const daemon = process.env.GPUQUEUE_ENDPOINT ?? "http://127.0.0.1:8765";

export default defineConfig({
  plugins: [react()],
  build: {
    // Part of the Python package, so that installing GPUQueue does not need Node.
    outDir: "../gpuqueue/dashboard",
    emptyOutDir: true,
    // The page's security policy allows no data: URLs.
    assetsInlineLimit: 0,
    license: { fileName: "licenses/packages.md" },
  },
  server: { proxy: { "/api": daemon } },
  test: { environment: "jsdom", globals: true, setupFiles: "src/setup.ts" },
});

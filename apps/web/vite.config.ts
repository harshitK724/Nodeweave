import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    // Proxy API calls so the browser talks to one origin (no CORS fiddling in dev).
    proxy: {
      "/api": { target: "http://localhost:4000", rewrite: (p) => p.replace(/^\/api/, ""), ws: true },
    },
  },
});

import { defineConfig } from "vite";

export default defineConfig({
  build: { outDir: "../film_share/static", emptyOutDir: true },
  server: {
    host: "127.0.0.1",
    proxy: {
      "/api": {
        target: "http://127.0.0.1:18679",
        changeOrigin: true,
        headers: { Origin: "http://127.0.0.1:18679" },
      },
    },
  },
});

import { defineConfig } from "vite";
import vue from "@vitejs/plugin-vue";

export default defineConfig({
  plugins: [vue()],
  build: {
    target: "es2022",
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (id.includes("/src/i18n/")) {
            return "i18n";
          }
          if (
            id.includes("node_modules/vue/") ||
            id.includes("node_modules/@vue/") ||
            id.includes("node_modules/vue-router/") ||
            id.includes("node_modules/marked/") ||
            id.includes("node_modules/dompurify/")
          ) {
            return "vendor";
          }
        },
      },
    },
  },
  optimizeDeps: {
    esbuildOptions: {
      target: "es2022",
    },
  },
  server: {
    host: "127.0.0.1",
    port: 5173,
    proxy: {
      "/mcp": {
        target: "http://127.0.0.1:8780",
        changeOrigin: false,
      },
      "/api": {
        target: "http://127.0.0.1:8780",
        ws: true,
      },
    },
  },
});

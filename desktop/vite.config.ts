import { resolve } from "node:path";
import { defineConfig } from "vitest/config";

export default defineConfig({
  root: resolve(__dirname, "src/renderer"),
  base: "./",
  build: {
    outDir: resolve(__dirname, "dist/renderer"),
    emptyOutDir: true,
    rollupOptions: {
      input: {
        pet: resolve(__dirname, "src/renderer/pet.html"),
        popover: resolve(__dirname, "src/renderer/popover.html"),
      },
    },
  },
  test: {
    root: __dirname,
    include: ["tests/unit/**/*.test.ts"],
    environment: "node",
  },
});

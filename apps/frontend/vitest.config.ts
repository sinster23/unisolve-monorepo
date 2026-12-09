import { defineConfig } from "vitest/config";

// The frontend's Gist-sync data layer is tested here.
//
// - Pure modules (lib/gist-sync.ts, lib/refresh-queue.ts) run in the default "node"
//   environment; they never touch `window` and never render anything.
// - The `useDashboardData` hook tests opt into happy-dom with a per-file
//   `// @vitest-environment happy-dom` docblock, so only those files need a DOM.
//
// NEXT_PUBLIC_SYNC_CONCURRENCY is forced to "" so the default worker-pool size (4)
// is used regardless of the developer's shell environment; tests that need another
// value stub the env var explicitly.
export default defineConfig({
  // Next.js requires tsconfig `jsx: "preserve"`, so override Oxc here to transform TSX in Vitest.
  oxc: {
    jsx: {
      runtime: "automatic",
    },
  },
  test: {
    environment: "node",
    include: ["lib/**/*.test.ts", "lib/**/*.test.tsx", "components/**/*.test.tsx"],
    exclude: ["node_modules/**", ".next/**", "out/**"],
    env: {
      NEXT_PUBLIC_SYNC_CONCURRENCY: "",
    },
  },
});

import { defineConfig, devices } from "@playwright/test";

/**
 * Smoke tests against a running SnipOps (web + API). Start the stack first, e.g. `docker compose up -d`
 * or `run.bat`, then `npm run test:e2e`. Point E2E_BASE_URL elsewhere to test another deployment.
 */
export default defineConfig({
  testDir: "./e2e",
  timeout: 90_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  retries: 0,
  reporter: [["list"]],
  use: {
    baseURL: process.env.E2E_BASE_URL ?? "http://localhost:3100",
    trace: "retain-on-failure",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
});

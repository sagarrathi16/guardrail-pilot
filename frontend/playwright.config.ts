import { defineConfig } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";

function detectChromiumExecutable(): string | undefined {
  const localApp = process.env.LOCALAPPDATA;
  if (localApp) {
    const msPw = path.join(localApp, "ms-playwright");
    if (fs.existsSync(msPw)) {
      const dirs = fs
        .readdirSync(msPw)
        .filter((d) => d.startsWith("chromium-"))
        .sort()
        .reverse();
      for (const dir of dirs) {
        const candidate = path.join(msPw, dir, "chrome-win64", "chrome.exe");
        if (fs.existsSync(candidate)) return candidate;
      }
    }
  }
  const sysChrome = "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe";
  if (fs.existsSync(sysChrome)) return sysChrome;
  return undefined;
}

const detectedExecutable = detectChromiumExecutable();

export default defineConfig({
  testDir: "./tests/e2e",
  timeout: 60_000,
  expect: {
    timeout: 15_000,
  },
  use: {
    baseURL: process.env.E2E_BASE_URL || "http://127.0.0.1:8080",
    trace: "on-first-retry",
    ...(detectedExecutable ? { launchOptions: { executablePath: detectedExecutable } } : {}),
  },
});

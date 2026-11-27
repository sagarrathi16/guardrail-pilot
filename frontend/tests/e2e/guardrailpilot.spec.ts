import { expect, test } from "@playwright/test";

test.describe("GuardrailPilot M3 Expressive UI E2E", () => {
  test("verifies live Flagsmith loop, light/dark theme toggle, rollback, interactive lab, and mobile layout", async ({
    page,
  }) => {
    await page.request.post("/api/pilot/reset", { data: { rearm_flagsmith: true } });
    await page.emulateMedia({ colorScheme: "light" });

    await page.goto("/");
    await expect(page.getByText("GuardrailPilot")).toBeVisible();
    await expect(page.getByTestId("exp-status-pill")).toHaveAttribute("data-status", "running");
    await expect(page.locator("html")).toHaveAttribute("data-theme", "light");

    // 1. Run 210 baseline invoices
    await page.getByTestId("btn-run-baseline").click();
    await expect(page.getByTestId("telemetry-row-variant_b")).toContainText(/\d+/, {
      timeout: 30_000,
    });
    // Depending on live Flagsmith Bayesian convergence, baseline is either locked (HOLD_*) or clean PROPOSE_PROMOTE
    await expect(page.getByTestId("verdict-pill")).toHaveAttribute(
      "data-verdict",
      /^(HOLD_COLLECTING_DATA|HOLD_NOISY_CI|PROPOSE_PROMOTE)$/
    );

    // 2. Trigger messy stress wave -> verify breach card
    await page.getByTestId("btn-run-stress").click();
    await expect(page.getByTestId("verdict-pill")).toHaveAttribute(
      "data-verdict",
      "BREACH_PROPOSED_ROLLBACK",
      { timeout: 25_000 }
    );
    const approveBtn = page.getByTestId("btn-approve-decision");
    await expect(approveBtn).toBeEnabled();

    // Capture Light Mode M3 Expressive breach screenshot
    await page.screenshot({ path: "../data/e2e-breach-gate.png", fullPage: true });

    // 3. Approve Rollback -> Flagsmith transitions cleanly to paused
    await approveBtn.click();
    await expect(page.getByTestId("exp-status-pill")).toHaveAttribute("data-status", "paused", {
      timeout: 15_000,
    });
    await expect(page.getByTestId("latest-executed-receipt")).toContainText("Executed");

    // 4. Toggle to Dark Mode & inspect Sandbox Compare + Keyboard Audit Tab
    await page.getByTestId("btn-theme-toggle").click();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");

    await page.getByTestId("btn-sandbox-compare").click();
    await expect(page.getByTestId("sandbox-compare-grid")).toContainText("Variant A (Repair)", {
      timeout: 20_000,
    });

    const labTab = page.getByRole("tab", { name: /Interactive test lab/i });
    await labTab.focus();
    await page.keyboard.press("ArrowRight");
    await expect(page.getByRole("tab", { name: /Audit & Flagsmith status/i })).toHaveAttribute(
      "aria-selected",
      "true"
    );
    await expect(page.getByText(/Flagsmith control plane audit log/i)).toBeVisible();

    // Capture Dark Mode M3 Expressive post-rollback + Audit screenshot
    await page.screenshot({ path: "../data/e2e-audit-panel.png", fullPage: true });

    // 5. Mobile viewport check (390x844)
    await page.setViewportSize({ width: 390, height: 844 });
    const hasHorizontalOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth > window.innerWidth + 4
    );
    expect(hasHorizontalOverflow).toBe(false);

    await page.request.post("/api/pilot/reset", { data: { rearm_flagsmith: true } });
  });
});

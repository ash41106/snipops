import { expect, test, type Page } from "@playwright/test";

/** Collects console errors and page crashes, so every test also checks the page ran cleanly. */
function watchErrors(page: Page): string[] {
  const errors: string[] = [];
  page.on("console", (msg) => {
    if (msg.type() === "error") errors.push(msg.text());
  });
  page.on("pageerror", (err) => errors.push(err.message));
  return errors;
}

test("landing page renders with a demo button", async ({ page }) => {
  const errors = watchErrors(page);
  const resp = await page.goto("/");
  expect(resp?.status()).toBe(200);
  await expect(page.getByRole("button", { name: /live demo/i }).first()).toBeVisible();
  expect(resp?.headers()["content-security-policy"]).toContain("nonce-");
  expect(errors).toEqual([]);
});

test("security page renders", async ({ page }) => {
  const errors = watchErrors(page);
  const resp = await page.goto("/security");
  expect(resp?.status()).toBe(200);
  await expect(page.locator("h1").first()).toBeVisible();
  expect(errors).toEqual([]);
});

test("app pages need a session", async ({ page }) => {
  await page.goto("/dashboard");
  await expect(page).toHaveURL(/\/login\?next=%2Fdashboard/);
  await expect(page.getByLabel("Work email")).toBeVisible();
  await expect(page.getByLabel("Password")).toBeVisible();
});

test("wrong password shows an error, not a crash", async ({ page }) => {
  const errors = watchErrors(page);
  await page.goto("/login");
  await page.getByLabel("Work email").fill(`nobody-${Date.now()}@example.com`);
  await page.getByLabel("Password").fill("not-the-password-123");
  await page.getByRole("button", { name: /sign in|log in/i }).click();
  await expect(page).toHaveURL(/\/login/);
  await expect(page.getByText(/invalid|incorrect|wrong/i).first()).toBeVisible();
  // The failed login itself is logged by the browser as a 401; anything else is a real error.
  expect(errors.filter((e) => !/401|Unauthorized/i.test(e))).toEqual([]);
});

test("live demo opens a dashboard with findings", async ({ page }) => {
  const errors = watchErrors(page);
  await page.goto("/");
  await page.getByRole("button", { name: /live demo/i }).first().click();
  await expect(page).toHaveURL(/\/dashboard/, { timeout: 60_000 });
  // The first scan takes a few seconds; reload until its findings are listed.
  await expect(async () => {
    await page.goto("/findings");
    await expect(page.getByRole("row").nth(1)).toBeVisible({ timeout: 5_000 });
  }).toPass({ timeout: 75_000 });
  expect(errors).toEqual([]);
});

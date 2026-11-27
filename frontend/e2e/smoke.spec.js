import { test, expect } from '@playwright/test';

// ── Boot smoke ──────────────────────────────────────────────────────────────
// Runs against the built frontend with no backend. Catches white-screen /
// bundle / render regressions: the SPA must boot and present the login form.
// Bound to labels and roles, not placeholder copy — placeholders are decorative
// on this screen and pinning them made the smoke break on a wording change.
test.describe('app boot', () => {
  test('login screen renders with credential fields', async ({ page }) => {
    await page.goto('/');
    await expect(page.getByRole('heading', { name: 'Sign in' })).toBeVisible();
    await expect(page.getByLabel('Username')).toBeVisible();
    await expect(page.getByLabel('Password', { exact: true })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Sign in' })).toBeVisible();
  });

  test('no uncaught JavaScript errors on load', async ({ page }) => {
    const pageErrors = [];
    page.on('pageerror', (e) => pageErrors.push(String(e)));
    await page.goto('/');
    await expect(page.getByRole('heading', { name: 'Sign in' })).toBeVisible();
    expect(pageErrors).toEqual([]);
  });
});

// ── Authenticated core flow ─────────────────────────────────────────────────
// Runs only against a live deployment with a seeded user. Export:
//   E2E_BASE_URL, E2E_USERNAME, E2E_PASSWORD
// (a 2FA-enabled user can't be driven headlessly past the code, so use a
// non-admin test user: an admin without 2FA is sent to set it up instead).
const FULL = Boolean(
  process.env.E2E_BASE_URL && process.env.E2E_USERNAME && process.env.E2E_PASSWORD,
);

test.describe('authenticated core flow', () => {
  test.skip(
    !FULL,
    'Set E2E_BASE_URL, E2E_USERNAME, E2E_PASSWORD to run against a live deployment',
  );

  test('sign in reaches the application shell', async ({ page }) => {
    await page.goto('/');
    await page.getByLabel('Username').fill(process.env.E2E_USERNAME);
    await page.getByLabel('Password', { exact: true }).fill(process.env.E2E_PASSWORD);
    await page.getByRole('button', { name: 'Sign in' }).click();

    // Land on either the 2FA challenge or Home, the default surface.
    await expect(
      page
        .getByRole('heading', { name: 'Verify' })
        .or(page.getByRole('heading', { name: 'Home', exact: true })),
    ).toBeVisible({ timeout: 15_000 });
  });
});

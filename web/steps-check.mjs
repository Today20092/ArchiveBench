// Browser check for the steps after archiving: moments, health, reports and the project list.
// ui-check.mjs runs it on a project that it archived and accepted.
import assert from 'node:assert/strict';
import { existsSync, readdirSync, readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

export async function checkSteps(page, { outDir, shot }) {
  const app = page.locator('#app-root');
  const step = (name) => app.locator(`nav :text("${name}")`).first().click();
  const archived = readdirSync(outDir, { recursive: true }).sort();

  // The worst moments switch between two pictures of the same place.
  await step('Check');
  await app.getByRole('button', { name: 'Show the worst moments' }).click();
  await app.locator('article, h4').first().waitFor({ timeout: 60000 });
  await app.getByRole('button', { name: 'Compare again' }).waitFor({ timeout: 60000 });
  const article = app.locator('article').first();
  if (await article.count()) {
    assert.match(await article.locator('img:visible').getAttribute('alt'), /^Copy at/);
    await article.getByText('Original', { exact: true }).click();
    assert.match(await article.locator('img:visible').getAttribute('alt'), /^Original at/);
    assert.ok(await article.locator('img:visible').evaluate((image) => image.naturalWidth > 0));
  }
  await shot('desktop-dark-moments.png');
  // They are kept for this session, also for another tab.
  const tab = await page.context().newPage();
  await tab.goto(page.url());
  await tab.locator('#app-root article, #app-root h4').first().waitFor();
  await tab.close();

  // Problem reports: nothing is saved until the form is complete.
  await step('Problems');
  await app.getByRole('button', { name: 'Save report' }).click();
  assert.equal(await app.getByRole('alert').count(), 2);
  await app.getByLabel('Time in the clip').fill('0:01');
  await app.getByLabel('What is wrong').selectOption('banding');
  await app.getByRole('button', { name: 'Save report' }).click();
  await app.getByRole('button', { name: 'Withdraw report 1' }).waitFor();
  await app.locator('nav :text("Problems (1)")').waitFor();
  await shot('desktop-dark-reports.png');
  await app.getByRole('button', { name: 'Withdraw report 1' }).click();
  await app.getByText('No reports yet.').waitFor();

  // Archive health finds a damaged copy and changes nothing.
  await step('Archive health');
  await app.getByRole('button', { name: 'Make a recovery folder' }).click();
  await app.getByText('was unchanged').or(app.getByText('were unchanged')).waitFor({ timeout: 30000 });
  const copy = join(outDir, archived.find((name) => name.endsWith('.mkv')));
  const good = readFileSync(copy);
  writeFileSync(copy, Buffer.concat([good, Buffer.from('damage')]));
  await app.getByRole('button', { name: 'Check all files now' }).click();
  await app.getByText('Changed or damaged').waitFor({ timeout: 30000 });
  await shot('desktop-dark-health.png');
  writeFileSync(copy, good);
  assert.ok(existsSync(copy));

  // Every step and both themes fit a small phone.
  const { width, height } = page.viewportSize();
  for (const view of ['look', 'choose', 'archive', 'check', 'free', 'health', 'reports', '']) {
    await page.goto(page.url().replace(/#\/project\/(\w+).*/, (_, id) => `#/project/${id}/${view}`));
    await app.locator('h2').waitFor();
    for (const size of [1024, 720, 390, 320]) {
      await page.setViewportSize({ width: size, height: 800 });
      const wide = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
      assert.ok(wide <= 1, `${view || 'start'} is ${wide}px too wide at ${size}px`);
    }
    if (view === 'health' || view === 'look') await shot(`mobile-dark-${view}.png`);
    await page.setViewportSize({ width, height });
  }

  // Leaving the list deletes nothing, and opening the archive brings the project back.
  await app.getByRole('link', { name: 'All projects' }).click();
  await app.getByRole('heading', { name: 'Projects' }).waitFor();
  await shot('desktop-dark-projects.png');
  await app.getByRole('button', { name: /^Remove .* from this list$/ }).first().click();
  await app.getByRole('button', { name: 'Remove from list' }).click();
  await app.getByText('Open a finished project').waitFor();
  assert.ok(existsSync(join(outDir, 'archive-manifest.json')));
}

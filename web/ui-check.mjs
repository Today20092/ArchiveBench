import { chromium } from '@playwright/test';
import assert from 'node:assert/strict';
import { spawn, execFileSync } from 'node:child_process';
import { existsSync, mkdtempSync, readFileSync, rmSync, mkdirSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { checkProject } from './project-check.mjs';
import { checkSteps } from './steps-check.mjs';

const scratch = mkdtempSync(join(tmpdir(), 'archivebench-ui-check-'));
const srcDir = join(scratch, 'footage');
const presetDir = join(scratch, 'presets');
const clipPath = join(srcDir, 'clip.mkv');
const shotDir = process.env.ARCHIVEBENCH_UI_SCREENSHOTS || '';
mkdirSync(srcDir, { recursive: true });
mkdirSync(presetDir, { recursive: true });
if (shotDir) mkdirSync(shotDir, { recursive: true });

let serverProc;
let serverUrl = '';
let csrfToken = '';
let browser;

try {
  execFileSync('ffmpeg', [
    '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=size=160x120:rate=12',
    '-t', '2.0', '-c:v', 'ffv1', '-level', '3', '-pix_fmt', 'yuv420p', clipPath,
  ]);

  serverProc = spawn(
    'uv',
    ['run', 'archivebench', 'ui', '--no-browser', '--host', '127.0.0.1', '--port', '0', '--preset-directory', presetDir],
    {
      stdio: ['ignore', 'pipe', 'pipe'],
      // Keep the calibration step from overwriting the developer's own eye profile.
      env: { ...process.env, LOCALAPPDATA: scratch, ARCHIVEBENCH_PROFILE_PATH: join(scratch, 'eye-profile.json') },
    },
  );

  const url = await new Promise((resolve, reject) => {
    let out = '';
    let err = '';
    const timer = setTimeout(() => reject(new Error(`Server did not start. stdout=${out} stderr=${err}`)), 20000);
    serverProc.stdout.on('data', (chunk) => {
      out += chunk.toString();
      const match = out.match(/http:\/\/127\.0\.0\.1:\d+\//);
      if (match) {
        clearTimeout(timer);
        resolve(match[0]);
      }
    });
    serverProc.stderr.on('data', (chunk) => { err += chunk.toString(); });
    serverProc.on('exit', (code) => {
      clearTimeout(timer);
      reject(new Error(`Server exited early (${code}): ${err}`));
    });
  });

  browser = await chromium.launch({
    headless: true,
    executablePath: process.env.ARCHIVEBENCH_BROWSER || undefined,
  });
  const context = await browser.newContext({ viewport: { width: 1440, height: 960 } });
  const page = await context.newPage();

  const consoleErrors = [];
  const pageErrors = [];
  const externalRequests = [];
  let staleResume = false;
  let refusedUrl = '';
  page.on('console', (msg) => {
    if (staleResume && msg.location().url.endsWith('/api/bench/resume') && /\b400\b/.test(msg.text())) return;
    if (refusedUrl && msg.location().url.endsWith(refusedUrl) && /\b400\b/.test(msg.text())) return;
    if (msg.type() === 'error') consoleErrors.push(msg.text());
  });
  page.on('pageerror', (err) => pageErrors.push(err.stack || err.message));
  page.on('request', (req) => {
    const reqUrl = req.url();
    if (/^https?:/.test(reqUrl) && !reqUrl.startsWith(url)) {
      externalRequests.push(reqUrl);
    }
  });

  await page.addInitScript(() => {
    window.EventSource = class extends EventSource {
      constructor(...args) {
        super(...args);
        window.benchEvents = this;
      }
    };
  });
  await page.goto(url, { waitUntil: 'domcontentloaded' });
  serverUrl = url;
  csrfToken = await page.evaluate(
    () => document.querySelector('meta[name="archivebench-csrf"]')?.getAttribute('content') || '',
  );
  await page.waitForSelector('#tab-bench');
  await page.waitForFunction(() => document.getElementById('hw-pill')?.textContent !== 'Inspecting hardware…');

  const shot = async (name) => {
    if (!shotDir) return;
    await page.waitForTimeout(300); // let colour transitions settle
    await page.screenshot({ path: join(shotDir, name), fullPage: false });
  };

  // A first start explains itself on the Projects page.
  assert.equal(await page.locator('#tab-projects').getAttribute('aria-selected'), 'true');
  await page.waitForSelector('#app-root :text("Open a finished project")');
  await shot('desktop-dark-projects-empty.png');

  // Verify keyboard tab navigation (ArrowRight, End, Home).
  const selected = (name) => page.waitForSelector(`#tab-${name}[aria-selected="true"]:focus`);
  await page.locator('#tab-projects').focus();
  await page.keyboard.press('ArrowRight');
  await selected('bench');
  await page.keyboard.press('End');
  await selected('library');
  await page.keyboard.press('Home');
  await selected('projects');

  await page.click('#tab-library');
  const starter = page.locator('#starter-presets-grid [data-check-preset]').first();
  const starterId = await starter.getAttribute('data-check-preset');
  await starter.click();
  assert.equal(await page.inputValue('#bench-goal'), 'check');
  assert.equal(await page.inputValue('#goal-preset'), starterId);
  assert.match(await page.innerText('#goal-policy'), /Q\d+.*resolution/);
  assert.equal(await page.inputValue('#bench-budget'), '45');
  assert.equal(await page.inputValue('#goal-purpose'), '');
  assert.equal(await page.isVisible('#depth-grid'), false);
  assert.equal(await page.isVisible('#goal-search'),false);
  await page.selectOption('#bench-goal','smallest');
  await page.check('#goal-bayesian');
  assert.equal(await page.inputValue('#goal-gain'),'0');
  await page.fill('#goal-gain','3.5');
  await page.selectOption('#bench-goal', '');
  assert.equal(await page.isVisible('#goal-search'),false);
  assert.equal(await page.inputValue('#bench-budget'), '3');
  assert.equal(await page.isVisible('#depth-grid'), true);

  // Workspace 1: Inspect footage -> Matrix -> Auto-scenes -> Scout benchmark.
  await page.route('**/api/scenes', async route => {
    const response = await route.fetch();
    const data = await response.json();
    Object.assign(data.scenes[0], {reason:'Fast <movement>', untested_sources:2, untested_groups:1,
      darkest:{scene:null, reason:'Not measured: no usable images'}});
    await route.fulfill({json:data});
  });
  await page.fill('#bench-path-input', clipPath);
  await page.click('#bench-load-btn');
  await page.waitForSelector('#matrix-container table');
  await page.waitForSelector('#bench-scenes .scene-card');
  assert.equal(await page.inputValue('#bench-scene-count'), '3');
  assert.match(await page.innerText('#bench-scenes'), /Fast <movement>/);
  assert.match(await page.innerText('#scene-coverage'), /1 group · 2 sources · Darkest section: Not measured: no usable images$/);
  await page.evaluate(() => window.scrollTo(0, 0));
  await shot('desktop-dark-matrix.png');

  // Only encoders that can encode the Match source lane start ticked.
  const tickedStatuses = await page.locator('[data-enc-toggle]:checked').evaluateAll((inputs) =>
    inputs.map((input) => {
      const enc = input.dataset.encToggle;
      const cell = document.querySelector(`[data-cell-lane="match-source"][data-cell-enc="${enc}"]`);
      return `${enc}: ${cell.dataset.cellStatus}`;
    }),
  );
  assert.ok(tickedStatuses.length > 0, 'Some encoders start ticked');
  assert.deepEqual(tickedStatuses.filter((s) => !/: (verified|candidate)$/.test(s)), []);

  // Verify matrix filter toggles cleanly (show all -> hide unsupported/unprobed), then keep only libx264 checked.
  await page.locator('#matrix-filter-btn').click();
  await page.locator('#matrix-filter-btn').click();
  const encoderChecks = page.locator('[data-enc-toggle]');
  const encCount = await encoderChecks.count();
  for (let i = 0; i < encCount; i += 1) {
    const cb = encoderChecks.nth(i);
    const enc = await cb.getAttribute('data-enc-toggle');
    const shouldCheck = enc === 'libx264';
    if ((await cb.isChecked()) !== shouldCheck) await cb.setChecked(shouldCheck);
  }

  const ordinary = page.waitForRequest('**/api/bench/start');
  await page.click('#bench-start-btn');
  assert.equal((await ordinary).postDataJSON().search,undefined);
  await page.waitForSelector('#pack-grid .pack-card', { timeout: 60000 });
  await page.waitForSelector('#live-time-chart svg', { timeout: 15000 });
  await page.waitForSelector('#live-quality-chart svg', { timeout: 15000 });
  await page.waitForFunction(() => !document.getElementById('bench-start-btn').disabled, null, { timeout: 60000 });

  if (shotDir) {
    await page.locator('#bench-results-section').scrollIntoViewIfNeeded();
    await shot('desktop-dark-bench.png');
    await page.locator('#bench-trials-body').scrollIntoViewIfNeeded();
    await shot('desktop-dark-trials.png');
    await page.locator('#bench-results-section').scrollIntoViewIfNeeded();
  }

  // A deeper pass uses the saved run, never the editable setup form.
  assert.match(await page.locator('#upgrade-quick-btn').innerText(), /10 min/);
  assert.match(await page.locator('#upgrade-standard-btn').innerText(), /20 min/);
  assert.match(await page.locator('#upgrade-thorough-btn').innerText(), /45 min/);
  await page.fill('#bench-budget', '7');
  assert.match(await page.locator('#upgrade-standard-btn').innerText(), /7 min/);
  const upgradeRequest = page.waitForRequest('**/api/bench/upgrade');
  await page.click('#upgrade-quick-btn');
  const upgrade = (await upgradeRequest).postDataJSON();
  assert.deepEqual(Object.keys(upgrade).sort(), ['budget_minutes', 'depth', 'run_dir']);
  assert.equal(upgrade.budget_minutes, 7);
  assert.equal(upgrade.depth, 'quick');
  await page.waitForFunction(() => document.querySelector('#bench-results-meta').textContent.includes('quick depth') &&
    !document.querySelector('#bench-start-btn').disabled, null, { timeout: 60000 });
  assert.match(await page.locator('#bench-results-meta').innerText(), /7 min budget/);

  // Personal preferences use this run only. Saving them never changes the pack.
  await page.waitForSelector('#optimization');
  await page.locator('#opt-controls > summary').press('Enter');
  const floor = page.locator('#opt-form [name=quality_floor]');
  await floor.fill('75');
  await page.selectOption('#opt-form [name=priority]', 'storage');
  await page.selectOption('#opt-purpose','edit');
  await page.click('#opt-save');
  await page.waitForFunction(() => document.querySelector('#opt-status').textContent.includes('Saved edit'));
  await page.locator('#optimization [data-choice="exploration"]').first().press('Enter');
  await page.waitForFunction(() => document.querySelector('#opt-status').textContent.includes('preset library'));
  assert.equal(await page.locator('#pack-grid input[type=checkbox]').count() > 0,true);
  const timeLimit = page.locator('#opt-form [name=max_hours_per_hour]');
  await timeLimit.fill('0.000001');
  await page.waitForSelector('#optimization:visible');
  assert.match(await page.innerText('#optimization'), /No setting meets the encoding time limit/);
  assert.equal(await page.locator('#optimization [data-choice]').count(),0);
  await page.click('#opt-load');
  await page.waitForSelector('#optimization [data-choice]');
  assert.equal(await timeLimit.inputValue(),'');
  assert.equal(await floor.inputValue(),'75');
  const held = Promise.withResolvers();
  const started = Promise.withResolvers();
  await page.route('**/api/bench/optimize', async route => {
    const response = await route.fetch();
    started.resolve();
    await held.promise;
    await route.fulfill({response});
  }, {times:1});
  await floor.fill('76');
  await started.promise;
  await floor.fill('0');
  const stale = page.waitForResponse('**/api/bench/optimize');
  held.resolve();
  await (await stale).finished();
  assert.equal(await page.isVisible('#optimization'),false);
  assert.match(await page.innerText('#opt-status'), /positive number/);
  await page.route('**/api/bench/optimize', route => route.fulfill({body:'invalid'}), {times:1});
  await floor.fill('75');
  await page.waitForSelector('#opt-retry');
  assert.equal(await page.isVisible('#optimization'),false);
  await page.click('#opt-retry');
  await page.waitForSelector('#optimization [data-choice]');
  await page.setViewportSize({width:320,height:850});
  await page.locator('#optimization summary').first().press('Space');
  assert.match(await page.innerText('#optimization'),/Quality vs. encoding time/);
  assert.equal(await page.locator('#opt-section').evaluate(el => el.scrollWidth <= el.clientWidth + 1),true);
  if (shotDir) {
    await page.locator('#optimization').evaluate(el => el.scrollIntoView({block:'start'}));
    await page.evaluate(() => window.scrollBy(0,-112));
    await shot('optimization.png');
  }

  // A failed refinement keeps the current personal limits and rechecks the active run.
  await page.selectOption('#opt-form [name=priority]', 'time');
  await page.route('**/api/bench/refine', route => route.fulfill({body:'invalid'}), {times:1});
  await page.click('#refine-btn');
  await page.waitForSelector('#optimization [data-choice]');
  assert.equal(await page.inputValue('#opt-form [name=priority]'), 'time');
  assert.equal(await floor.inputValue(), '75');
  await page.route('**/api/bench/pack-floor', route => route.fulfill({body:'invalid'}), {times:1});
  await page.click('#quality-floor-apply-btn');
  await page.waitForSelector('#optimization [data-choice]');
  assert.equal(await page.inputValue('#opt-form [name=priority]'), 'time');
  assert.equal(await floor.inputValue(), '75');

  const blind = page.locator('#blind-dialog');
  const tolerance = page.locator('#opt-form [name=tolerance]');
  const before = readFileSync(join(upgrade.run_dir, 'results.json'));
  const prefs = join(scratch, 'ArchiveBench', 'optimization-edit.json');
  const saved = readFileSync(prefs);
  const openBlind = async () => {
    await page.locator('#open-blind-btn').press('Enter');
    await page.waitForSelector('#blind-start');
  };
  const answer = async (choice, zoom = false) => {
    const preparing = page.waitForResponse(res => res.url().endsWith('/api/bench/blind') &&
      res.request().postDataJSON().action === 'start');
    await page.locator('#blind-start').press('Enter');
    const prep = await (await preparing).json();
    assert.deepEqual(Object.keys(prep).sort(), ['session','views'],JSON.stringify(prep));
    await page.waitForSelector('#blind-play:enabled');
    assert.doesNotMatch(await blind.innerText(), /VMAF|x264|GiB|Q\d|prefer (?:higher|lower)|balanced|sample-\d/i);
    assert.equal(await blind.evaluate(el => el.scrollWidth <= el.clientWidth + 1),true);
    assert.equal(await blind.getByRole('button', {name:'Close'}).evaluate(el => el.clientHeight <= 44),true);
    assert.equal(await blind.locator('[data-vote]:disabled').count(),3);
    const video = page.locator('#blind-video');
    if (await video.evaluate(v => v.paused)) await page.locator('#blind-play').press('Space');
    await page.waitForFunction(() => document.querySelector('#blind-status').textContent.includes('Play B'));
    assert.equal(await blind.locator('[data-vote]:disabled').count(),3);
    if (zoom) {
      await shot('blind-narrow.png');
      await page.locator('#blind-zoom').press('Enter');
      await page.waitForSelector('#blind-zoom[aria-pressed=true]:enabled');
      await page.locator('#blind-play').press('Enter');
      const pausedAt = await video.evaluate(v => v.currentTime);
      await page.locator('[data-show=B]').press('Space');
      assert.equal(await video.evaluate(v => v.currentTime),pausedAt);
      assert.equal(await blind.locator('[data-vote]:disabled').count(),3);
      await page.locator('#blind-play').press('Space');
    } else await page.locator('[data-show=B]').press('Space');
    await page.waitForSelector('[data-vote=tie]:enabled');
    assert.equal(await page.innerText('#blind-tag'), 'B');
    assert.equal(await video.evaluate(v => v.style.transform),'translateX(-50%)');
    await page.locator('[data-show=A]').press('Enter');
    assert.equal(await page.innerText('#blind-tag'), 'A');
    assert.equal(await video.evaluate(v => v.style.transform),'');
    const voting = page.waitForResponse(res => res.url().endsWith('/api/bench/blind') &&
      res.request().postDataJSON().action === 'vote');
    await page.locator(`[data-vote="${choice}"]`).press('Enter');
    const reply = await (await voting).json();
    await page.waitForSelector('#blind-reveal');
    assert.match(await blind.innerText(), /libx264.*VMAF/);
    assert.match(await blind.innerText(), /Gap .* VMAF/);
    assert.equal(await blind.evaluate(el => el.scrollWidth <= el.clientWidth + 1),true);
    return reply;
  };
  await openBlind();
  assert.match(await blind.innerText(), /No reliable tolerance/);
  for (let round = 1; round <= 4; round++) {
    const reply = await answer('tie', round === 1);
    assert.equal(reply.rounds, round);
    assert.equal(reply.ties, round);
    assert.equal(await page.isVisible('#blind-apply'), round === 4);
    if (round === 1) {
      await page.keyboard.press('Escape');
      await page.waitForSelector('#blind-dialog', {state:'hidden'});
      assert.equal(await page.evaluate(() => document.activeElement.id), 'open-blind-btn');
      await openBlind();
      assert.match(await blind.innerText(), /1 round · 1 distinct pair · 1 tie/);
    }
  }
  assert.match(await blind.innerText(), /Tentative tolerance/);
  assert.equal(await tolerance.inputValue(),'0.5');
  const recalculated = page.waitForRequest('**/api/bench/optimize');
  await page.locator('#blind-apply').press('Enter');
  const applied = (await recalculated).postDataJSON();
  assert.equal(applied.action,'analyze');
  assert.equal(applied.preferences.tolerance, Number(await tolerance.inputValue()));
  assert.notEqual(applied.preferences.tolerance, 0.5);
  assert.equal(applied.preferences.quality_floor,75);
  assert.equal(applied.preferences.priority,'time');
  assert.deepEqual(readFileSync(prefs),saved);
  assert.equal(existsSync(join(scratch, 'eye-profile.json')),false);
  await page.selectOption('#opt-purpose','client');
  assert.equal(await tolerance.inputValue(),'0.5');
  await openBlind();
  assert.match(await blind.innerText(), /0 rounds/);
  await page.keyboard.press('Escape');
  await page.selectOption('#opt-purpose','edit');
  await page.setViewportSize({width:1440,height:960});
  // A rejected refinement keeps the applied value. Changed measurements restore the exact input.
  await tolerance.fill('0.123456789012');
  await openBlind();
  await page.click('#blind-apply');
  await page.waitForSelector('#blind-dialog', {state:'hidden'});
  await page.waitForSelector('#optimization [data-choice]');
  assert.equal(Number(await tolerance.inputValue()),applied.preferences.tolerance);
  await page.route('**/api/bench/refine', route => route.fulfill({body:'invalid'}), {times:1});
  await page.click('#refine-btn');
  await page.waitForSelector('#optimization [data-choice]');
  assert.equal(Number(await tolerance.inputValue()),applied.preferences.tolerance);
  const refined = JSON.parse(before.toString());
  refined.trials[0].vmaf += 0.01;
  await page.route('**/api/bench/refine', route => route.fulfill({json:{
    run_id:applied.run_id, result:refined, quality:24,
  }}), {times:1});
  const rechecked = page.waitForRequest('**/api/bench/optimize');
  await page.click('#refine-btn');
  const restored = (await rechecked).postDataJSON().preferences;
  assert.equal(await tolerance.inputValue(), '0.123456789012');
  assert.equal(restored.tolerance, 0.123456789012);
  assert.equal(restored.priority,'time');
  assert.equal(restored.quality_floor,75);

  // A same-ID upgrade can finish in another tab while Apply is in flight.
  await tolerance.fill('0.65');
  await openBlind();
  const releaseApply = Promise.withResolvers();
  await page.route('**/api/bench/blind', async route => {
    await releaseApply.promise;
    await route.fulfill({json:{tolerance:2}});
  }, {times:1});
  const applying = page.waitForRequest('**/api/bench/blind');
  await page.click('#blind-apply');
  await applying;
  await page.evaluate(event => window.benchEvents.dispatchEvent(
    new MessageEvent('message', {data:JSON.stringify(event)})),
    {type:'bench_finished', run_id:applied.run_id, result:JSON.parse(before.toString()), status:'completed'});
  const lateApply = page.waitForResponse('**/api/bench/blind');
  releaseApply.resolve();
  await (await lateApply).finished();
  await page.waitForSelector('#blind-dialog', {state:'hidden'});
  assert.equal(await tolerance.inputValue(), '0.65');
  await openBlind();
  assert.match(await blind.innerText(), /4 rounds/);
  await shot('blind-results.png');
  await page.click('#blind-reset');
  await page.getByRole('button',{name:'Confirm reset'}).click();
  await page.waitForFunction(() => document.querySelector('#blind-body').textContent.includes('0 rounds'));
  await answer('A');
  assert.match(await blind.innerText(), /You chose A/);
  await answer('B');
  assert.match(await blind.innerText(), /You chose B/);
  assert.equal((await answer('tie')).status, 'conflict');
  assert.match(await blind.innerText(), /choices conflict/);
  assert.equal(await page.isVisible('#blind-apply'), false);
  await page.keyboard.press('Escape');
  await page.emulateMedia({reducedMotion:'reduce'});
  await page.click('#theme-toggle');
  await openBlind();
  await page.locator('#blind-start').press('Enter');
  await page.waitForFunction(() => document.querySelector('#blind-video')?.readyState >= 2);
  assert.equal(await page.locator('#blind-video').evaluate(video => video.paused),true);
  await page.locator('[data-show=B]').press('Enter');
  assert.equal(await blind.locator('[data-vote]:disabled').count(),3);
  await blind.evaluate(el => el.style.fontSize = '200%');
  assert.equal(await blind.evaluate(el => el.scrollWidth <= el.clientWidth + 1),true);
  await shot('blind-light.png');
  await blind.evaluate(el => el.style.fontSize = '');
  const cancelled = page.waitForRequest(req => req.url().endsWith('/api/bench/blind') &&
    req.postDataJSON().action === 'cancel');
  await page.keyboard.press('Escape');
  await cancelled;
  await page.emulateMedia({reducedMotion:'no-preference'});
  await page.click('#theme-toggle');
  assert.deepEqual(readFileSync(join(upgrade.run_dir, 'results.json')),before);
  await page.locator('#opt-controls > summary').press('Enter');

  // TanStack Table: the filter narrows the trials and a heading click sorts them.
  const trialRows = page.locator('#bench-trials-body tr');
  const allTrials = await trialRows.count();
  await page.fill('#bench-trials-filter', 'no-such-encoder');
  assert.match(await page.locator('#bench-trials-count').textContent(), /^0 of /);
  await page.fill('#bench-trials-filter', 'x264');
  assert.equal(await trialRows.count(), allTrials);
  await page.fill('#bench-trials-filter', '');
  // Numbers sort highest first on the first click.
  await page.click('#bench-trials-head [data-sort="vmaf"]');
  const sortedVmaf = (await page.locator('#bench-trials-body td:nth-child(6)').allTextContents()).map(Number);
  assert.deepEqual(sortedVmaf, [...sortedVmaf].sort((x, y) => x - y).reverse());
  assert.equal(await page.locator('#bench-trials-head th[aria-sort]').getAttribute('aria-sort'), 'descending');

  // Save Preset Pack to Library.
  await page.click('#save-pack-btn');
  await page.waitForFunction(() => document.getElementById('toast')?.textContent.includes('Saved '));

  // Verify Pareto knee callout, quality floor slider, and the slider with moving clips.
  await page.waitForSelector('#pareto-knee-callout:not([hidden])');
  await page.waitForSelector('#floor-bar:not([hidden])');
  await page.locator('#quality-floor-range').fill('90');
  await page.locator('#quality-floor-range').dispatchEvent('input');
  assert.equal(await page.locator('#quality-floor-value').textContent(), '90.0');
  await page.click('#quality-floor-apply-btn');
  await page.waitForSelector('#quality-floor-reset-btn:not([hidden])');

  await page.click('#open-calibrate-btn');
  await page.waitForSelector('#calibrate-dialog[open]');
  await page.waitForFunction(() => document.getElementById('eye-video')?.readyState >= 3, null, { timeout: 30000 });
  assert.equal(await page.locator('#eye-tag').textContent(), 'Original', 'The slider starts on the original');
  const lastStop = Number(await page.locator('#eye-range').getAttribute('max'));
  assert.ok(lastStop >= 1, 'The slider offers at least one tested setting');
  const eyePlace = () => page.locator('#eye-video').evaluate((video) => video.style.transform);
  const originalPlace = await eyePlace();
  await page.keyboard.press('ArrowLeft');
  const testedName = await page.locator('#eye-tag').textContent();
  assert.match(testedName, /smaller$|^Size \d of \d$/);
  assert.match(await page.locator('#eye-range').getAttribute('aria-valuetext'), /GB per hour$/);
  assert.notEqual(await eyePlace(), originalPlace, 'Moving the slider shows another picture');
  await page.locator('#eye-hold-btn').focus();
  await page.keyboard.down('Space');
  assert.equal(await page.locator('#eye-tag').textContent(), 'Original');
  assert.equal(await eyePlace(), originalPlace);
  await page.keyboard.up('Space');
  assert.equal(await page.locator('#eye-tag').textContent(), testedName);
  await page.click('#eye-zoom-btn');
  await page.waitForSelector('#eye-zoom-btn[aria-pressed="true"]:not([disabled])');
  await page.waitForFunction(() => document.getElementById('eye-play-btn').textContent === 'Pause');
  await page.click('#eye-play-btn');
  await page.waitForFunction(() => document.getElementById('eye-video').paused);
  await page.click('#eye-ok-btn');
  await page.click('[data-eye-purpose="keep"]');
  await page.waitForSelector('#eye-done-btn:not([hidden])', { timeout: 30000 });
  assert.match(await page.locator('#eye-saved').textContent(), /Footage to keep/);
  await page.click('#eye-done-btn');
  await page.waitForFunction(() => !document.getElementById('calibrate-dialog').open);

  // Light theme check + screenshot.
  await page.click('#theme-toggle');
  await page.waitForFunction(() => document.documentElement.classList.contains('light'));
  await shot('desktop-light-bench.png');
  if (shotDir) {
    await page.evaluate(() => window.scrollTo(0, 0));
    await shot('desktop-light-matrix.png');
    await page.locator('#depth-grid').scrollIntoViewIfNeeded();
    await shot('desktop-light-depth.png');
  }
  await page.click('#theme-toggle');

  // Workspace 2: Preset Library -> hand off to Archive.
  await page.click('#tab-library');
  await page.waitForSelector('#user-presets-grid .preset-card');
  await page.waitForFunction(() => document.getElementById('toast').hidden, null, { timeout: 10000 });
  await shot('desktop-dark-library.png');
  await page.locator('#user-presets-grid .preset-card button[data-use-preset]').first().click();
  await page.waitForSelector('#tab-projects[aria-selected="true"]');

  // Projects: open a folder -> pick clips -> job -> run -> accept -> deletion dialog.
  await page.click('#app-root :text("Archive single clips")');
  await page.fill('#archive-source-input', srcDir);
  await page.click('#archive-scan-btn');
  await page.waitForURL(/#\/project\/\w+\/choose$/);
  await page.waitForSelector('#proj-list-btn');
  await page.click('#proj-list-btn');
  await page.waitForSelector('#archive-files-wrap table');
  const outDir = join(scratch, 'archived');
  await page.fill('#archive-output-input', outDir);
  await page.selectOption('#archive-container', 'mkv');
  await page.selectOption('#archive-timecode', 'drop');
  await page.selectOption('#archive-data', 'drop');
  await page.click('#archive-preflight-btn');
  await page.waitForSelector('#archive-preflight-card:not([hidden])', { timeout: 30000 });
  await page.click('#archive-storage-summary');
  assert.match(await page.locator('#archive-storage-details').innerText(), /Already reclaimed\s+0 B/);
  await page.click('#archive-storage-summary');

  const acceptBox = page.locator('#archive-accept-suitability');
  if (await acceptBox.isVisible()) {
    assert.equal(await page.locator('#archive-run-btn').isDisabled(), true);
    await page.locator('#archive-preflight-card').scrollIntoViewIfNeeded();
    await shot('desktop-dark-archive-gate.png');
    await acceptBox.check();
    assert.equal(await page.locator('#archive-run-btn').isDisabled(), false);
  }
  await page.click('#archive-run-btn');
  await page.waitForFunction(
    () => document.getElementById('archive-progress-title')?.textContent.includes('completed'),
    null,
    { timeout: 60000 },
  );
  await page.evaluate(() => window.scrollTo(0, 0));
  // A finished job shows what it saved, not only a log.
  assert.match(await page.locator('#archive-result').innerText(), /→/);
  await shot('desktop-dark-archive.png');
  await page.locator('#archive-progress').scrollIntoViewIfNeeded();
  await shot('desktop-dark-archive-result.png');

  // Free up space waits until the copies are accepted in the Check step.
  await page.click('#app-root nav :text("Free up space")');
  await page.waitForSelector('#app-root :text("Check the copies first")');
  assert.equal(await page.isVisible('#cleanup-preview-btn'), false);
  await page.click('#app-root nav :text("Check")');
  await page.waitForSelector('#cleanup-subpanel:not([hidden])');
  await page.click('#cleanup-inspect-btn');
  await page.waitForSelector('#cleanup-accept-card:not([hidden])');
  await page.selectOption('#accept-kind', 'quality-tradeoff');
  await page.fill('#accept-reviewer', 'Playwright Check');
  await page.fill('#accept-note', 'Verified UI cleanup gate');
  await page.click('#accept-submit-btn');
  await page.waitForFunction(() => document.getElementById('toast')?.textContent.includes('Acceptance decision recorded'));

  await page.click('#app-root nav :text("Free up space")');
  await page.click('#cleanup-preview-btn');
  await page.waitForSelector('#cleanup-eligible-list table');
  // Nothing starts selected.
  assert.equal(await page.locator('#cleanup-open-dialog-btn').isDisabled(), true);
  await page.locator('#cleanup-eligible-list input[type="checkbox"]').first().check();
  await page.waitForFunction(() => document.getElementById('toast').hidden, null, { timeout: 10000 });
  await shot('desktop-dark-cleanup.png');
  await page.click('#cleanup-open-dialog-btn');
  await page.waitForSelector('#confirm-delete-dialog[open]');
  assert.equal(await page.evaluate(() => document.activeElement?.id), 'confirm-delete-cancel');
  assert.equal(await page.locator('#confirm-delete-execute').isDisabled(), true);
  await shot('desktop-dark-delete-dialog.png');
  await page.click('#confirm-delete-cancel');

  await checkSteps(page, { scratch, outDir, shot });

  await checkProject(page, {
    scratch,
    presetPath: await page.locator('#archive-preset-select optgroup[label^="Your"] option').first().getAttribute('value'),
    cli: (args) => execFileSync('uv', ['run', 'archivebench', ...args]).toString(),
    shot: (name) => shot(`desktop-dark-${name}`),
    expectRefusal: async (path, action) => {
      refusedUrl = path;
      await action();
      refusedUrl = '';
    },
  });

  // Responsive check: desktop (1440px), mobile (390px), and 200% zoom simulation (720px effective width).
  await page.click('#tab-bench');
  for (const width of [1440, 720, 390]) {
    await page.setViewportSize({ width, height: 900 });
    const wide = await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1 ? []
      : [...document.querySelectorAll('body *')].filter((node) => node.getBoundingClientRect().right > innerWidth + 1
          // Content that scrolls inside its own box does not widen the page.
          && !node.parentElement.closest('.table-wrap'))
        .slice(0, 8).map((node) => `${node.tagName}#${node.id}.${node.className} ${node.innerText?.slice(0, 40)}`));
    assert.deepEqual(wide, [], `Horizontal overflow detected at ${width}px`);
  }
  if (shotDir) {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.screenshot({ path: join(shotDir, 'mobile-dark-bench.png'), fullPage: false });
    await page.locator('#matrix-container').scrollIntoViewIfNeeded();
    await page.screenshot({ path: join(shotDir, 'mobile-dark-matrix.png'), fullPage: false });
    await page.locator('#pack-grid').scrollIntoViewIfNeeded();
    await page.screenshot({ path: join(shotDir, 'mobile-dark-results.png'), fullPage: false });
  }

  await page.selectOption('#bench-goal','fastest');
  await page.check('#goal-bayesian');
  await page.fill('#goal-gain','3.5');
  // Six independent clips can support a paired interval. Suggesting them must
  // not silently increase the number of sections the user agreed to encode.
  const scenes = Array.from({length:6}, (_,i) => ({
    path:`clip-${i}.mov`, label:`Clip ${i}`, role:'Typical', start:0, seconds:5, duration:30,
  }));
  await page.route('**/api/scenes', route => route.fulfill({json:{scenes}}), {times:1});
  await page.selectOption('#bench-scene-count','6');
  const requestedScenes = page.waitForRequest('**/api/scenes');
  await page.click('#bench-suggest-btn');
  const suggestion = (await requestedScenes).postDataJSON();
  assert.equal(suggestion.count,6);
  assert.equal(suggestion.reserve_validation,true);
  await page.waitForSelector('[data-scene-enable="5"]');
  assert.equal(await page.locator('[data-scene-enable]:checked').count(),1);
  for (const input of await page.locator('[data-scene-enable]').all()) await input.check();
  await page.route('**/api/bench/start', route => route.fulfill({json:{run_id:'pending',run_dir:'synthetic'}}));
  const bayesian = page.waitForRequest('**/api/bench/start');
  await page.click('#bench-start-btn');
  const settings = (await bayesian).postDataJSON();
  assert.deepEqual(settings.samples.map(s => s.path), scenes.map(s => s.path));
  assert.equal(settings.search,'bayesian');
  assert.equal(settings.min_improvement_pct,3.5);
  assert.equal(await page.isVisible('#optimization'),false);
  await page.fill('#bench-path-input', 'a-different-folder');
  assert.equal(await page.locator('[data-scene-enable]').count(),0);
  assert.equal(await page.isVisible('#bench-scenes-block'),false);
  assert.equal(await page.isVisible('#matrix-toolbar'),false);
  // Reopen a check that tried an alternative without a qualified winner.
  await page.route('**/api/bench/optimize', route => route.fulfill({json:{
    analysis:{quality_floor:93,frozen:true,preferences:{priority:'balanced',tolerance:0.5},
      scoring_notes:{source:'Scored every <fourth> frame & omitted 2 settings.'},
      uncertainty:{},variants:{source:Object.fromEntries(['exploration','validated'].map(key=>[key,{
        choices:{reason:'Fresh checks failed'},time:{frontier:[]},storage:{frontier:[]},
      }]))}},
  }}));
  await page.route('**/api/state', async route => {
    const response = await route.fetch();
    const data = await response.json();
    const attempt = {encoder:'libx265',effort:'fast',quality:24,scores:{'sample-1':88},status:'below floor'};
    const alternative = {...attempt,quality:23,scores:{'sample-1':95},status:'passed tuning'};
    data.last_result = {
      status:'completed', config:{goal:'check',depth:'thorough',quality_floor:93,samples:[{}],
        variants:[{id:'source',pixel_format:'yuv420p10le',resolution:'original'}]},
      trials:[{...alternative,variant:'source',sample:'validation-1',id:'fresh',vmaf:86,stage:'validation',bytes:1024,encode_seconds:1}],
      samples:[{id:'sample-1',label:'Night <scene>'},{id:'validation-1',label:'Fresh scene'}], preset_pack:{slots:[]},
      discovery:{status:'failed',winner:alternative,attempts:[attempt,alternative],search_complete:false},
      session_timing:{first_score_seconds:2,pack_seconds:4,qualified_seconds:null,phase_seconds:{tuning:3}},
    };
    await route.fulfill({json:data});
  });
  await page.reload();
  await page.waitForSelector('#goal-result');
  const resultText = await page.innerText('#goal-result');
  assert.match(resultText, /No preset selected. Fresh checks failed/);
  assert.match(resultText, /Search incomplete/);
  assert.match(resultText, /Below floor on Fresh scene/);
  assert.match(resultText, /Saved preset[\s\S]*Q24[\s\S]*Below floor on Night <scene>[\s\S]*Alternative[\s\S]*Q23/);
  assert.match(resultText, /First score 2.0s/);
  assert.equal(await page.isDisabled('#save-pack-btn'), true);
  await page.waitForSelector('#optimization');
  assert.equal(await page.locator('#optimization [data-choice]').count(),0);
  assert.match(await page.innerText('#optimization'),/No validated recommendation/);
  assert.match(await page.innerText('#optimization'),/Scored every <fourth> frame & omitted 2 settings\./);
  assert.equal(await page.locator('#payback-hours').count(),0);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), true);
  assert.equal(await page.isVisible('#bench-resume-btn'), false);

  // A stopped Thorough goal has no upgrade buttons. Resume it by keyboard without a real run.
  const resumes = [];
  await page.route('**/api/bench/resume', route => {
    resumes.push(route.request().postDataJSON());
    return route.fulfill({status:202,json:{run_id:'saved',run_dir:'synthetic'}});
  });
  const checkpointState = {
    active_run_id:'saved',active_run_dir:'synthetic',bench_running:false,
    last_result:{
      status:'running',bench_notice:'The benchmark stopped.',resume_checkpoint:'snapshot',
      config:{goal:'fastest',search:'bayesian',depth:'thorough',quality_floor:93,budget_minutes:7.25,
        samples:[{}],variants:[{id:'source',pixel_format:'source',resolution:'original'}]},
      trials:[],discovery:{frozen:true,winner:{encoder:'libx265',effort:'compact',quality:21}},
    },
  };
  await page.route('**/api/state', route => route.fulfill({json:checkpointState}));
  await page.reload();
  const resume = page.getByRole('button',{name:'Resume benchmark'});
  await resume.waitFor();
  assert.equal(await page.isVisible('#bench-followup'), false);
  await page.fill('#bench-budget','12');
  assert.match(await page.innerText('#bench-resume-note'),/7\.25 min at Thorough.*only verifies that choice/);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), true);
  assert.deepEqual(resumes, []);
  await resume.press('Enter');
  await page.waitForSelector('#bench-stop-btn');
  assert.deepEqual(resumes, [{run_id:'saved',checkpoint:'snapshot'}]);
  assert.equal(await resume.isVisible(), false);
  assert.match(await page.innerText('#global-status'), /7\.25 min budget/);

  // The worker failed before writing a checkpoint. Restore the full saved pack and allowance.
  const measured = {variant:'source',encoder:'libx265',effort:'balanced',quality:24,
    vmaf:94,stage:'validation',bytes:2048,encode_seconds:1};
  const interrupted = {
    run_id:'saved',status:'interrupted',resume_checkpoint:'interrupted',
    config:{depth:'quick',budget_minutes:9,variants:[{id:'source'}]},
    trials:[{...measured,id:'first',sample:'a'},{...measured,id:'second',sample:'b'}],
    preset_pack:{quality_floor:91,slots:[{...measured,id:'balanced',label:'Balanced'}]},
  };
  checkpointState.last_result = interrupted;
  const sendBenchEvent = event => page.evaluate(value => window.benchEvents.dispatchEvent(
    new MessageEvent('message', {data:JSON.stringify(value)})), event);
  await sendBenchEvent({type:'bench_error',run_id:'saved',error:'The source changed.'});
  await resume.waitFor();
  assert.match(await page.innerText('#global-status'), /The source changed/);
  assert.match(await page.innerText('#bench-resume-note'), /9 min at Quick/);
  assert.equal(await page.inputValue('#bench-budget'), '12');
  for (const id of ['save-pack-btn','open-calibrate-btn','quality-floor-apply-btn','refine-btn']) {
    assert.equal(await page.isEnabled('#' + id), true, id);
  }

  // Preparing a comparison changes the checkpoint even when the dialog is simply closed.
  await page.route('**/api/bench/review-prepare', route => {
    interrupted.resume_checkpoint = 'prepared';
    const still = 'data:image/svg+xml,%3Csvg xmlns="http://www.w3.org/2000/svg"/%3E';
    return route.fulfill({json:{run_id:'saved',moments:[{original_url:still,encoded_url:still}]}});
  });
  const compare = page.locator('[data-review-trial="first"]');
  await compare.click();
  await page.waitForSelector('#review-accept-btn');
  await page.click('#review-close-btn');
  // A conflicting edit after the review must be shown before a person can retry.
  await page.route('**/api/bench/resume', route => {
    resumes.push(route.request().postDataJSON());
    interrupted.resume_checkpoint = 'changed';
    interrupted.config.budget_minutes = 14;
    interrupted.preset_pack.quality_floor = 95;
    return route.fulfill({status:400,json:{error:'This checkpoint changed.'}});
  }, {times:1});
  staleResume = true;
  await resume.press('Enter');
  await page.waitForFunction(() => document.querySelector('#bench-resume-note').textContent.includes('14 min'));
  staleResume = false;
  assert.match(await page.innerText('#global-status'), /This checkpoint changed/);
  assert.equal(await page.inputValue('#quality-floor-range'), '95');
  assert.deepEqual(resumes.slice(1), [{run_id:'saved',checkpoint:'prepared'}]);

  await page.route('**/api/bench/review-record', route => {
    interrupted.resume_checkpoint = 'recorded';
    return route.fulfill({json:{record:{}}});
  });
  await compare.click();
  await page.click('#review-reject-btn');
  await page.waitForSelector('#review-dialog', {state:'hidden'});
  const balancedPick = page.locator('[data-slot-ids="balanced"]');
  await balancedPick.uncheck();
  await resume.press('Enter');
  await page.waitForSelector('#bench-stop-btn');
  assert.deepEqual(resumes.slice(2), [{run_id:'saved',checkpoint:'recorded'}]);
  const benchStarted = {type:'bench_started',run_id:'saved',run_dir:'synthetic',depth:'quick',budget_minutes:14};
  await sendBenchEvent(benchStarted);
  assert.equal(await balancedPick.isChecked(), false);
  await sendBenchEvent({type:'bench_finished',run_id:'saved',status:'interrupted',result:interrupted});
  await resume.waitFor();

  // This tab missed bench_started. Only progress with the new run's details can switch projects.
  const missedStart = {type:'bench_event',run_id:'late',event:{type:'progress',stage:'sampling'}};
  await sendBenchEvent(missedStart);
  await sendBenchEvent({type:'bench_error',run_id:'late',error:'Stale error.'});
  assert.equal(await resume.isVisible(), true);
  assert.doesNotMatch(await page.innerText('#global-status'), /Stale error/);
  Object.assign(checkpointState, {active_run_id:'late',active_run_dir:'late-folder',
    last_result:{...interrupted,run_id:'late'}});
  await sendBenchEvent({...benchStarted,...missedStart,run_dir:'late-folder'});
  assert.equal(await page.isVisible('#bench-results-section'), false);
  assert.equal(await page.isDisabled('#bench-start-btn'), true);
  assert.match(await page.innerText('#bench-progress-stage'), /sampling/);
  await sendBenchEvent({type:'bench_error',run_id:'late',error:'Sampling failed.'});
  await resume.waitFor();
  assert.match(await page.innerText('#global-status'), /Sampling failed/);
  assert.equal(await page.isEnabled('#bench-start-btn'), true);
  assert.match(await page.getAttribute('#bench-report-link','href'), /run=late&/);

  // Another tab starts a different project. Its worker fails before a checkpoint or POST reply.
  Object.assign(checkpointState, {active_run_id:'new',active_run_dir:'other',last_result:null});
  await sendBenchEvent({...benchStarted,run_id:'new',run_dir:'other'});
  assert.equal(await page.isVisible('#bench-results-section'), false);
  assert.equal(await page.isDisabled('#bench-start-btn'), true);
  const afterFailure = page.waitForResponse('**/api/state');
  await sendBenchEvent({type:'bench_error',run_id:'new',error:'Failed before the first trial.'});
  await (await afterFailure).finished();
  assert.match(await page.innerText('#global-status'), /Failed before the first trial/);
  assert.equal(await page.isEnabled('#bench-start-btn'), true);
  for (const id of ['bench-progress','bench-stop-btn','bench-results-section','bench-resume-btn','bench-report-link','save-pack-btn']) {
    assert.equal(await page.isVisible('#' + id), false, id);
  }

  // Project length is a local estimate, independent of saved limits and the run.
  const first = {encoder:'libx265',effort:'<compact>',quality:23,vmaf:96,bytes:2048,sample_seconds:8,encode_seconds:3};
  const winner = {...first,effort:'fast',quality:25,vmaf:94,encode_seconds:2,coverage:1,expected:1,
    validation_coverage:1,validation_expected:1,evidence_status:'validated'};
  const domain = {choices:{personal:winner},time:{frontier:[]},storage:{frontier:[]}};
  await page.route('**/api/state', async route => {
    const data = await (await route.fetch()).json();
    data.last_result = {
      status:'completed',config:{goal:'fastest',quality_floor:93,samples:[{}],variants:[{id:'source'}]},
      samples:[{id:'fresh',label:'Fresh scene'}],
      trials:[{...winner,id:'fresh',variant:'source',sample:'fresh',stage:'validation'}],
      preset_pack:{quality_floor:93,slots:[{...winner,id:'fastest',label:'Fastest'}]},
      discovery:{winner,search_complete:true},
    };
    await route.fulfill({json:data});
  });
  await page.route('**/api/bench/optimize', route => route.fulfill({json:{analysis:{
    quality_floor:93,frozen:true,preferences:{priority:'time',tolerance:0},uncertainty:{},
    variants:{source:{exploration:domain,validated:domain}},
    search_payback:{first,winner,extra_search_seconds:300,seconds_saved_per_hour:450,break_even_source_seconds:2400,includes_pack:false,
      change:{gib_change_per_hour:1.25,summary:'The winner was faster in 2 of 3 tuning sections.'}},
  }}}));
  await page.reload();
  const hours = page.getByRole('spinbutton',{name:/Project length in hours/});
  const estimate = page.locator('#optimization output');
  assert.equal(await hours.inputValue(),'4');
  assert.match(await page.innerText('#optimization'),/Break-even at 40 min[\s\S]*<compact>/);
  assert.match(await page.innerText('#optimization'),/faster in 2 of 3 tuning sections/);
  assert.match(await estimate.innerText(),/30 min saved on encoding.*25 min saved overall.*5 GiB more video/);
  await hours.fill('0.5');
  assert.match(await estimate.innerText(),/1.25 min lost overall.*0.625 GiB more video/);
  await hours.fill('8');
  assert.match(await estimate.innerText(),/55 min saved overall/);
  assert.equal(await floor.inputValue(),'93');
  if (!await floor.isVisible()) await page.locator('#opt-controls > summary').press('Enter');
  const beforeRefresh = await hours.elementHandle();
  await floor.fill('94');
  await page.waitForFunction(el => !el.isConnected, beforeRefresh);
  assert.equal(await hours.inputValue(),'8');
  assert.match(await estimate.innerText(),/55 min saved overall/);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), true);

  assert.deepEqual(consoleErrors, [], `Console errors: ${consoleErrors.join('; ')}`);
  assert.deepEqual(pageErrors, [], `Page errors: ${pageErrors.join('; ')}`);
  assert.deepEqual(externalRequests, [], `External requests: ${externalRequests.join('; ')}`);
  console.log('Web UI end-to-end, accessibility, theme, responsive, and offline checks passed');
} finally {
  if (serverUrl && csrfToken) {
    await fetch(`${serverUrl}api/shutdown`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-ArchiveBench-Token': csrfToken },
      body: '{}',
    }).catch(() => {});
  }
  if (browser) await browser.close();
  if (serverProc && serverProc.exitCode === null) {
    if (process.platform === 'win32' && serverProc.pid) {
      try {
        execFileSync('taskkill', ['/PID', String(serverProc.pid), '/T', '/F'], { stdio: 'ignore' });
      } catch {
        serverProc.kill();
      }
    } else {
      serverProc.kill();
    }
  }
  serverProc?.stdout?.destroy();
  serverProc?.stderr?.destroy();
  rmSync(scratch, { recursive: true, force: true });
}

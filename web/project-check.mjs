// Browser check for choosing what becomes smaller in a finished project. ui-check.mjs runs it.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { existsSync, mkdirSync, readdirSync, readFileSync, realpathSync, renameSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

// `cli(args)` runs `archivebench` and returns its text; `shot(name)` saves a picture when asked to.
export async function checkProject(page, { scratch, presetPath, cli, shot, expectRefusal }) {
  // The server reports full paths, but a Windows temp folder can have a short name (RUNNER~1).
  scratch = realpathSync.native(scratch);
  const project = join(scratch, 'Harbor Wedding');
  for (const folder of ['DCIM', 'Exports']) mkdirSync(join(project, folder), { recursive: true });
  const clips = ['DCIM/C0001.mov', 'DCIM/C0002.mov', 'Exports/Film_final.mov', 'holiday.mkv'];
  for (const [index, name] of clips.entries()) {
    execFileSync('ffmpeg', [
      '-v', 'error', '-y', '-f', 'lavfi', '-i', `testsrc2=size=1920x1080:rate=${10 + index}`,
      '-t', '0.5', '-c:v', 'mpeg2video', '-b:v', '40M', '-fflags', '+bitexact', '-flags', '+bitexact', join(project, name),
    ]);
  }
  writeFileSync(join(project, 'notes &amp;.srt'), '1\n');
  const before = readdirSync(project, { recursive: true }).sort();
  const settled = () => page.waitForFunction(() => document.getElementById('proj-busy').hidden && !document.getElementById('proj-steps').hidden, null, { timeout: 20000 });
  const update = async (action) => {
    const answer = page.waitForResponse((response) => response.url().endsWith('/api/archive/contents'));
    await action();
    await answer;
    await settled();
    assert.equal(await page.isVisible('#proj-error'), false, await page.innerText('#proj-error-text'));
  };
  const pickOption = (option) => update(() => page.locator(`.proj-pick input[value="${option}"]`).check({ force: true }));

  const step = (name) => page.click(`#app-root nav :text("${name}")`);
  // The fields of the clip list are the same ones that the project uses.
  await page.goto(page.url().replace(/#.*/, '#/clips'));
  await page.waitForSelector('#archive-policy-step:not([hidden])');
  await page.selectOption('#archive-container', 'mkv');
  await page.selectOption('#archive-preset-select', presetPath);
  await page.fill('#archive-source-input', project);
  await page.selectOption('#archive-timecode', 'drop');
  await page.selectOption('#archive-data', 'preserve');
  // Settings that cannot work together: the page says so and keeps the field that fixes it.
  await expectRefusal('/api/archive/contents', async () => {
    await page.click('#archive-scan-btn');
    await page.waitForURL(/\/choose$/);
    await page.waitForSelector('#proj-error:not([hidden])');
    await settled();
  });
  assert.match(await page.innerText('#proj-error-text'), /requires MOV/);
  assert.equal(await page.isVisible('#proj-create-btn'), false);
  await update(() => page.selectOption('#archive-data', 'drop'));
  // The folder shows one video that nobody can classify, so the page asks about it.
  assert.match(await page.innerText('#proj-unclear-text'), /1 video .*holiday\.mkv/);
  const whole = await page.locator('.proj-card').first().innerText();
  await update(() => page.locator('input[name="proj-unclear"][value="include"]').check());
  assert.match(whole, /3 files, as they are/);
  assert.match(await page.locator('.proj-card').first().innerText(), /4 files, as they are/);
  assert.match(await page.innerText('#proj-exceptions'), /No exceptions/);
  await update(() => page.locator('input[name="proj-unclear"][value="keep"]').check());
  assert.equal(await page.locator('.proj-card').first().innerText(), whole);
  // Nothing is chosen for the user, and an unmeasured size is never a number.
  assert.equal(await page.locator('.proj-pick input:checked').inputValue(), 'keep');
  assert.equal(await page.isDisabled('#proj-create-btn'), true);
  assert.match(await page.innerText('#proj-result'), /Nothing becomes smaller yet/);
  assert.match(await page.locator('.proj-card').nth(2).innerText(), /Unknown[\s\S]*You lose/);
  assert.equal(await page.inputValue('#archive-output-input'), join(project, 'Archived Footage'));

  await update(() => page.selectOption('#proj-fewer-select', '720p'));
  await pickOption('smaller');
  // The keyboard stays on the option after the result is redrawn.
  assert.equal(await page.evaluate(() => document.activeElement.dataset.key), 'project-smaller');

  await page.click('#proj-add-btn');
  await page.selectOption('#proj-pick-list [data-name="finished_exports"]', 'keep');
  await page.fill('#proj-pick-filter', 'c0002');
  assert.equal(await page.locator('#proj-pick-list select').count(), 1);
  await page.selectOption('#proj-pick-list [data-name="DCIM/C0002.mov"]', 'fewer-pixels');
  await update(() => page.locator('#proj-pick-dialog button').click());
  assert.equal(await page.locator('#proj-exceptions select').count(), 2);
  await shot('project-exceptions.png');

  // A playback result belongs to one device, format and size.
  await page.fill('#proj-device-name', 'Living-room TV');
  await update(() => page.locator('#proj-device-name').blur());
  assert.equal(await page.isChecked('#proj-device-known'), true);
  assert.match(await page.locator('.proj-card').nth(1).innerText(), /Not checked on Living-room TV/);
  await page.click('[data-check="fewer-pixels"]');
  await page.locator('#proj-play-list input[value="fails"]').first().check();
  await page.fill('#proj-play-note', 'Black screen');
  await update(() => page.locator('#proj-play-dialog button').click());
  assert.match(await page.locator('.proj-card').nth(2).innerText(), /Does not play on Living-room TV/);
  assert.match(await page.locator('.proj-card').nth(1).innerText(), /Not checked on Living-room TV/);
  assert.match(await page.innerText('#proj-exceptions'), /Stays unchanged: .*does not play on Living-room TV: Black screen/);
  await update(() => page.locator('input[name="proj-device"][value="unknown"]').check());
  await update(() => page.locator('input[name="proj-use"][value="watch"]').check());

  // The page shows the same bytes as the command line for the same choices.
  const shown = JSON.parse(cli([
    '--json', 'contents', project, '--preset', presetPath, '--fewer-pixels', '720p', '--container', 'mkv',
    '--timecode', await page.inputValue('#archive-timecode'), '--data', await page.inputValue('#archive-data'),
    '--audio', await page.inputValue('#archive-audio'), '--use', 'watch', '--prefer', 'smaller',
    '--group', 'finished_exports=keep', '--pick', 'DCIM/C0002.mov=fewer-pixels', '--files',
  ]));
  assert.equal(shown.storage.copied_files, 2);
  const size = (bytes) => (bytes === null ? 'Unknown' : bytes >= 1024 ** 2 ? `${(bytes / 1024 ** 2).toFixed(2)} MiB` : `${(bytes / 1024).toFixed(1)} KiB`);
  assert.equal(await page.innerText('#proj-now'), size(shown.project_bytes));
  assert.equal(await page.innerText('#proj-later'), size(shown.storage.replacement.projected_project_bytes));
  const result = await page.innerText('#proj-result');
  assert.ok(result.includes(`${shown.storage.untouched_files} files unchanged: ${size(shown.storage.untouched_bytes)}`), result);
  for (const row of shown.files.filter((item) => item.in_copy)) assert.ok(result.includes(size(row.bytes)), result);
  await page.click('#proj-unchanged-count');
  const why = await page.innerText('#proj-unchanged-list');
  assert.match(why, /You chose to keep[\s\S]*unknown file[\s\S]*subtitles/);

  // Creating the job encodes nothing; a later choice removes the old plan.
  const output = join(scratch, 'project-archive');
  await update(async () => {
    await page.fill('#archive-output-input', output);
    await page.locator('#archive-output-input').blur();
  });
  await shot('project-choices.png');
  assert.match(await page.innerText('.proj-final'), /No originals are deleted/);
  await page.click('#proj-create-btn');
  await page.waitForURL(/\/archive$/, { timeout: 60000 });
  await page.waitForSelector('#archive-preflight-card:not([hidden])');
  assert.equal(await page.isVisible('#project-flow'), false);
  assert.match(await page.innerText('#archive-preflight-summary'), /2 to encode, 0 kept as original/);
  assert.match(await page.innerText('#archive-preflight-summary'), /tested one frame.*No copy/);
  const planned = await page.innerText('#archive-preflight-body');
  assert.match(planned, /C0001\.mov[\s\S]*1920×1080, same size/);
  assert.match(planned, /C0002\.mov[\s\S]*1920×1080 → 1280×720/);
  assert.doesNotMatch(await page.innerText('#panel-archive'), /nothing (has been|is) encoded|without encoding|encodes nothing/i);
  await shot('project-job.png');
  const job = () => JSON.parse(readFileSync(`${output}.job.json`, 'utf8'));
  assert.deepEqual(job().choices.files, { 'DCIM/C0002.mov': 'fewer-pixels' });
  assert.equal(existsSync(join(output, 'archive-manifest.json')), false);
  await step('Choose');
  await update(() => page.click('[data-remove="files"]'));
  // The saved job still has the earlier choice, and the page says so.
  await step('Archive');
  await page.waitForSelector('#archive-stale:not([hidden])', { timeout: 60000 });
  await step('Choose');
  await page.click('#proj-create-btn');
  await page.waitForURL(/\/archive$/, { timeout: 60000 });
  assert.equal(await page.isVisible('#archive-stale'), false);
  assert.deepEqual(job().choices.files, {});
  assert.deepEqual(readdirSync(project, { recursive: true }).sort(), before);

  // Another window replaced the job: this one must not run it.
  const other = JSON.parse(readFileSync(`${output}.job.json`, 'utf8'));
  const own = readFileSync(`${output}.job.json`);
  writeFileSync(`${output}.job.json`, JSON.stringify({ ...other, choices: { ...other.choices, use: 'edit' } }));
  if (await page.isVisible('#archive-accept-suitability')) await page.check('#archive-accept-suitability');
  await expectRefusal('/api/archive/run', async () => {
    await page.click('#archive-run-btn');
    await page.waitForFunction(() => document.getElementById('global-status').textContent.includes('not the job shown here'));
  });
  assert.equal(existsSync(join(output, 'archive-manifest.json')), false);
  writeFileSync(`${output}.job.json`, own);

  // A file with an exception is renamed: the page names it, and its exception can be removed.
  await step('Choose');
  await page.click('#proj-add-btn');
  await page.selectOption('#proj-pick-list [data-name="holiday.mkv"]', 'smaller');
  renameSync(join(project, 'holiday.mkv'), join(project, 'trip.mkv'));
  await expectRefusal('/api/archive/contents', async () => {
    await page.locator('#proj-pick-dialog button').click();
    await page.waitForSelector('#proj-error:not([hidden])');
  });
  assert.match(await page.innerText('#proj-error-text'), /holiday\.mkv.*Remove its exception/);
  await update(() => page.click('[data-remove="files"][data-name="holiday.mkv"]'));
  await page.click('#proj-add-btn');
  assert.equal(await page.locator('#proj-pick-list [data-name="trip.mkv"]').count(), 1);
  await page.locator('#proj-pick-dialog button').click();

  // Every size and theme: nothing is wider than the window.
  for (const width of [1440, 1024, 720, 390]) {
    await page.setViewportSize({ width, height: 900 });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), true, `Project choices overflow at ${width}px`);
  }
  await page.setViewportSize({ width: 1440, height: 960 });

  // The plain clip list still works for a folder, with the shared fields back in place.
  await page.click('#proj-list-btn');
  await page.waitForSelector('#archive-files-wrap table');
  assert.equal(await page.isVisible('#project-flow'), false);
  assert.equal(await page.isVisible('#archive-policy-step #archive-preset-select'), true);
  assert.equal(await page.isVisible('#archive-policy-step #archive-output-input'), true);
}

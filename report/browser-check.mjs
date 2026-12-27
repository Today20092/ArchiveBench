import { chromium } from '@playwright/test';
import assert from 'node:assert/strict';
import { readFile, mkdir } from 'node:fs/promises';
import { execFileSync } from 'node:child_process';

// Load trusted report bytes into an isolated document, never grant browser file-system access.
const html = await readFile(process.argv[2] || 'runs/demo/benchmark-final/report.html', 'utf8');
const browser = await chromium.launch({headless:true, executablePath:process.env.ARCHIVEBENCH_BROWSER});
const context = await browser.newContext({offline:true, acceptDownloads:true});
const page = await context.newPage(), failures = [], requests = [];
page.on('pageerror', error => failures.push(error.message));
page.on('request', request => {if (/^https?:/.test(request.url())) requests.push(request.url());});
const payload = JSON.parse(html.match(/<script id="data" type="application\/json">([\s\S]*?)<\/script>/)[1]);
const load = async data => {
  const document = html.replace(/(<script id="data" type="application\/json">)[\s\S]*?(<\/script>)/, (_, start, end) => start + JSON.stringify(data).replaceAll('<','\\u003c') + end);
  await page.goto('about:blank');
  await page.setContent(document);
  await page.waitForFunction(() => window.__archivebench);
};
const downloadJSON = async id => {
  const event = page.waitForEvent('download'); await page.locator(id).click();
  const file = await event;
  return {name:file.suggestedFilename(), data:JSON.parse(await readFile(await file.path(), 'utf8'))};
};
const assertTooltipClear = async point => {
  // Dense quality sweeps can overlap markers; exercise the chart's nearest-point hit test.
  await point.hover({force:true});
  const tip = page.locator('.benchmark-tooltip:visible');
  await tip.waitFor();
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  const marker = await point.boundingBox(), box = await tip.boundingBox();
  assert.ok(box.x + box.width <= marker.x || box.x >= marker.x + marker.width || box.y + box.height <= marker.y || box.y >= marker.y + marker.height, `tooltip must leave the focused marker visible: ${JSON.stringify({marker,box})}`);
};
try {
  await mkdir('runs/demo', {recursive:true});
  await page.setViewportSize({width:1440, height:1100});
  await load(payload);
  const domains = Object.values(payload.optimization.variants)[0];
  const pick = domains.validated.choices.personal ?? domains.exploration.choices.personal;
  assert.match(await page.innerText('#optimization'), /All tuning sections/);
  if (pick) {
    const inspect = page.locator('#optimization button[data-choice]').first();
    await inspect.focus();
    await page.keyboard.press('Enter');
    assert.equal(await page.evaluate(() => document.activeElement.id),'selected-title');
    const exact = (await downloadJSON('#export-preset')).data.settings;
    assert.deepEqual([exact.encoder, exact.quality, exact.effort ?? 'balanced', exact.variant],
      [pick.encoder, pick.quality, pick.effort, pick.variant]);
    assert.equal(exact.evidence_status,pick.evidence_status);
  }
  await load(payload);
  const qualityLevels = payload.config.target_vmafs ?? [payload.config.target_vmaf];
  assert.equal(await page.locator('[data-quality-target]').count(), qualityLevels.length);
  await page.locator('[data-quality-target]').first().click();
  assert.equal(Number(await page.locator('#target').inputValue()), qualityLevels[0]);
  await page.locator('#reset').evaluate(button => button.click());
  await page.screenshot({path:'runs/demo/chart-first-default.png', fullPage:true});
  assert.equal(await page.locator('.plots .chart svg').count(), 2);
  assert.equal(await page.locator('#rows tr').count() > 0, true);
  assert.equal(await page.locator('.configuration-table').count(), 1);
  assert.equal(await page.locator('#ranking').count(), 0);
  assert.equal(await page.locator('#results').getAttribute('open'), null);
  assert.equal(await page.locator('.chart-goal').count(), 0);
  const checkCorners = async () => {
    for (const [id,lower] of [['time-chart',true],['quality-chart',false]]) {
      const corner = page.locator(`#${id} rect[data-ts-key="preferred-corner"]`);
      assert.equal(await corner.count(),1);
      const rect = await corner.boundingBox(), svg = await page.locator(`#${id} svg`).boundingBox();
      assert.ok(rect.width > svg.width * .3 && rect.width < svg.width * .5);
      assert.ok(rect.height > svg.height * .3 && rect.height < svg.height * .5);
      assert.equal(rect.y - svg.y > svg.height * .3,lower);
      assert.ok(rect.x >= svg.x && rect.x + rect.width < svg.x + svg.width * .65);
    }
  };
  await checkCorners();
  assert.equal(await page.locator('#custom-duration').isVisible(), false);
  assert.equal(await page.locator('#duration').inputValue(), 'source');
  const positions = await page.evaluate(() => [document.querySelector('.plots').offsetTop, document.querySelector('#selection').offsetTop, document.querySelector('#handoff').offsetTop]);
  assert.ok(positions[0] < positions[1] && positions[1] < positions[2], 'tradeoff charts must precede decisions and details');
  assert.equal(await page.locator('#evidence').getAttribute('open'), null);
  const saved = await page.locator('#saved-conclusion').textContent();
  assert.equal(await page.locator('#evidence').evaluate(el => getComputedStyle(el).borderTopWidth), '0px');
  assert.equal(await page.locator('#pin').count(), 0);
  await page.locator('#results > summary').click();
  await page.locator('#compare-a').selectOption(await page.locator('#compare-b').inputValue());
  const baseline = await page.locator('#selected-title').textContent();
  assert.equal(await page.locator('.plots [data-ts-key*="pinned-point"]').count() > 0, true);
  await page.locator('#rows .pick[aria-pressed="false"]').first().click();
  assert.match(await page.locator('#comparison').innerText(), /encoding time/);
  assert.ok((await page.locator('#comparison').innerText()).includes(baseline));
  assert.equal(await page.locator('#rows .selected .pick').getAttribute('aria-pressed'), 'true');
  assert.equal(await page.locator('#rows .pinned').count(), 1);
  assert.equal(await page.locator('#comparison svg').count(), 2);
  assert.match(await page.locator('#comparison-summary').innerText(), /compared with.*VMAF points/);
  assert.ok((await page.locator('#comparison-summary').innerText()).includes(baseline));
  assert.doesNotMatch(await page.locator('#comparison').innerText(), /Result [AB]/);
  const a = await page.locator('#compare-a').inputValue(), b = await page.locator('#compare-b').inputValue();
  await page.locator('#compare-b').selectOption(a);
  assert.match(await page.locator('#comparison-details').innerText(), /same settings/);
  await page.locator('#compare-b').selectOption(b);
  const qualityDifference = await page.locator('#compare-b').evaluate(el => {
    const values = [...document.querySelectorAll('.compare-identities .note')].map(n => Number(n.textContent.match(/quality ([\d.]+)/)[1]));
    return Math.abs(values[1] - values[0]).toFixed(2);
  });
  const reportedDifference = Number((await page.locator('#comparison-summary').innerText()).match(/([\d.]+) VMAF points/)[1]);
  assert.ok(Math.abs(reportedDifference - Number(qualityDifference)) <= 0.011, 'quality difference agrees with rounded displayed scores');
  const bars = await page.locator('#compare-size svg rect').evaluateAll(nodes => nodes.filter(n => Number(n.getAttribute('width')) > 0 && ['none', null].includes(n.getAttribute('fill')) === false).map(n => n.getAttribute('width')));
  assert.ok(bars.length > 0);
  await page.locator('#comparison').screenshot({path:'runs/demo/comparison-dark.png'});
  await page.locator('#quality-chart circle').first().hover();
  await page.waitForFunction(() => [...document.querySelectorAll('.benchmark-tooltip')].some(el => el.textContent.includes('Estimated video size')));
  assert.equal(await page.locator('.benchmark-tooltip:visible .ts-chart-tooltip__row').count(), 6);
  await assertTooltipClear(page.locator('#quality-chart circle').first());
  await page.locator('#quality-chart circle').first().click();
  assert.equal(await page.locator('#rows .pick[aria-pressed="true"]').count(), 1);
  await page.locator('#quality-chart svg').focus();
  await page.keyboard.press('Home');
  await page.keyboard.press('ArrowRight');
  await page.locator('.benchmark-tooltip:visible').waitFor();
  const focusedTitle = await page.locator('.benchmark-tooltip:visible .ts-chart-tooltip__title').textContent();
  await page.keyboard.press('Enter');
  assert.equal(await page.locator('#selected-title').textContent(), focusedTitle);
  await page.keyboard.press('Escape');
  await page.locator('.limits > summary').click();
  await page.locator('#color-mode').selectOption('hardware');
  assert.match(await page.locator('#color-key').innerText(), /CPU \/ GPU/);
  const legend = page.locator('.chart-legend').first().locator('button').first();
  await legend.click(); assert.equal(await legend.getAttribute('aria-pressed'), 'false');
  await legend.click();
  await page.locator('#duration').selectOption('10');
  assert.match(await page.locator('#metrics').innerText(), /10 min of footage/);
  await page.locator('#duration').selectOption('custom');
  await page.locator('#minutes').fill('0.5171833333');
  assert.equal(await page.evaluate(() => window.__archivebench.current().minutes), 0.5171833333);
  assert.match(await page.locator('#duration-note').innerText(), /31 sec/);
  await page.locator('#low-target').fill('100');
  assert.equal(await page.isVisible('#optimization'),false);
  assert.match(await page.locator('#recommendation').innerText(), /No validated project recommendation/);
  await page.locator('#low-target').fill('');
  await page.locator('#minutes').fill('10000');
  await page.locator('#max-time').fill('0.1');
  assert.match(await page.locator('#recommendation').innerText(), /No validated project recommendation/);
  await page.locator('#reset').click();
  assert.equal(await page.locator('#saved-conclusion').textContent(), saved);
  await page.locator('#target').fill('100');
  assert.equal(await page.isVisible('#optimization'),false);
  assert.match(await page.innerText('#opt-scope'), /Reset exploration/);
  assert.match(await page.locator('#recommendation').innerText(), /No validated project recommendation/);
  await page.locator('#reset').click();
  await page.locator('#sort-by').selectOption('minutes');
  assert.equal(await page.locator('#rows .pick').first().getAttribute('data-id'), await page.evaluate(() => [...window.__archivebench.current().rows].sort((a,b) => a.minutes-b.minutes)[0].id));
  await page.locator('#evidence > summary').click();
  assert.match(await page.locator('#format-summary').innerText(), /Source:.*Output:/);
  assert.match(await page.locator('#frame-note').innerText(), /not saved|scored frames/);
  await page.locator('#first-frame-review > summary').click();
  await page.locator('#divider').fill('25');
  assert.match(await page.locator('#wipe-original').getAttribute('style'), /75%/);
  await page.locator('#reviewed').check();
  assert.match(await page.locator('#selection-status').innerText(), /1\/1 samples marked visually reviewed/);
  const settings = await downloadJSON('#export');
  assert.equal(settings.name, 'archive-settings.json');
  assert.equal(settings.data.version, 2); assert.equal(settings.data.audio_mode, payload.config.audio_mode ?? 'copy');
  const preset = await downloadJSON('#export-preset');
  assert.equal(preset.name, 'archive-preset.json');
  assert.equal(preset.data.type, 'archive-preset');
  assert.deepEqual(preset.data.settings, settings.data);
  assert.equal(preset.data.evidence.visual_status, 'unreviewed');
  assert.ok(preset.data.encoder_options.includes('-c:v'));
  const decision = await downloadJSON('#export-decision');
  assert.equal(decision.name, 'archive-decision.json');
  assert.equal(decision.data.selected.samples[0].visually_reviewed, true);
  assert.deepEqual(decision.data.outstanding_review, []);
  assert.equal(decision.data.saved_mean_target, payload.config.target_vmaf);
  const handoff = await page.locator('#handoff-message').inputValue();
  assert.ok(handoff.includes(settings.data.encoder));
  assert.ok(handoff.includes(`quality ${settings.data.quality}`));
  assert.ok(handoff.includes('Keep originals intact'));
  assert.deepEqual(JSON.parse(await page.locator('#handoff-settings').textContent()), settings.data);
  await page.locator('#copy-handoff').click();
  assert.match(await page.locator('#copy-status').innerText(), /copied|selected/);
  await page.locator('#evidence > summary').click();
  await page.locator('#results > summary').click();
  await page.locator('.limits > summary').click();
  await page.screenshot({path:'runs/demo/chart-first-dark.png', fullPage:true});
  await page.locator('#theme').click();
  await page.screenshot({path:'runs/demo/chart-first-light.png', fullPage:true});
  for (const width of [375, 760, 900, 1280]) {
    await page.setViewportSize({width, height:1000});
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true, `no page overflow at ${width}px`);
  }
  await page.setViewportSize({width:375, height:900});
  const summary = page.locator('#optimization summary').filter({hasText:'quality curves'}).first();
  await summary.focus();
  await page.keyboard.press('Space');
  assert.match(await page.innerText('#optimization'), /Time knee[\s\S]*Storage knee/);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),true);
  await page.keyboard.press('Space');
  await page.screenshot({path:'runs/demo/chart-first-mobile.png', fullPage:true});
  await checkCorners();
  await page.locator('#quality-chart circle').first().hover();
  await page.locator('.benchmark-tooltip:visible').waitFor();
  const tipBounds = await page.locator('.benchmark-tooltip:visible').boundingBox();
  assert.ok(tipBounds.x >= 0 && tipBounds.x + tipBounds.width <= 375, 'tooltip fits a narrow viewport');
  for (const chart of ['time-chart','quality-chart']) for (const point of await page.locator(`#${chart} circle`).all()) await assertTooltipClear(point);
  await page.evaluate(() => {document.documentElement.style.fontSize = '200%';});
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await page.evaluate(() => {document.documentElement.style.fontSize = '';});
  await page.keyboard.press('Tab');
  await page.locator('#theme').focus();
  assert.equal(await page.locator('#theme').evaluate(el => el.matches(':focus-visible')), true);

  // Deliberately uneven sample lengths, a failing mean, and missing coverage.
  const multi = structuredClone(payload), first = {...payload.trials[0], review_media:undefined, review_stills:undefined};
  multi.config.samples = [{label:'First'},{label:'Second'}];
  multi.samples = [{...payload.samples[0], id:'one', label:'First', seconds:10}, {...payload.samples[0], id:'two', label:'Second', seconds:30}];
  multi.trials = [
    {...first,id:'a-one',sample:'one',encoder:'libx265',quality:24,vmaf:99,vmaf_p5:94,bytes:100,encode_seconds:10,vmaf_frames:[{seconds:0,vmaf:99},{seconds:1,vmaf:90}]},
    {...first,id:'a-two',sample:'two',encoder:'libx265',quality:24,vmaf:91,vmaf_p5:80,bytes:600,encode_seconds:90,vmaf_frames:[{seconds:0,vmaf:93},{seconds:1,vmaf:89}]},
    {...first,id:'b-one',sample:'one',encoder:'libx265',quality:28,vmaf:95,vmaf_p5:92,bytes:50,encode_seconds:5},
  ];
  multi.config.target_vmaf = 93;
  await load(multi);
  assert.match(await page.locator('#recommendation').innerText(), /No validated project recommendation/);
  assert.match(await page.locator('#rows').textContent(), /Incomplete: 1\/2 samples/);
  await page.locator('#compare-a').selectOption(await page.locator('#compare-b').inputValue());
  await page.locator('#results > summary').click();
  await page.locator('#rows .pick[aria-pressed="false"]').first().click();
  assert.match(await page.locator('#comparison').innerText(), /different samples/);
  await page.locator('#rows .pick').filter({hasText:'CRF 24'}).click();
  await page.locator('#evidence > summary').click();
  await page.locator('#frame-chart svg').waitFor();
  assert.equal(await page.locator('#frame-chart svg').count(), 1);
  await page.locator('#weak-moments button').first().click();
  assert.match(await page.locator('#cursor-time').innerText(), /1.00 seconds/);
  await page.locator('#review-sample').selectOption('two');
  assert.match(await page.locator('#detail-title').innerText(), /Second/);
  assert.equal(await page.locator('#reviewed').isChecked(), false);
  await page.getByText('Play original and encoded sample clips together', {exact:true}).click();
  const clip = execFileSync('ffmpeg', ['-v','error','-f','lavfi','-i','testsrc2=size=160x90:rate=30','-t','2','-c:v','libvpx','-deadline','realtime','-an','-f','webm','pipe:1']);
  for (const kind of ['original','encoded']) await page.locator(`#${kind}-file`).setInputFiles({name:'synthetic-sample.webm',mimeType:'video/webm',buffer:clip});
  await page.waitForFunction(() => [...document.querySelectorAll('video')].every(video => video.readyState >= 2));
  await page.locator('#weak-moments button').first().click();
  await page.waitForFunction(() => [...document.querySelectorAll('video')].every(video => !video.seeking && video.readyState >= 3 && Math.abs(video.currentTime-1) < .1));
  await page.locator('#play-pair').click();
  await page.waitForFunction(() => [...document.querySelectorAll('video')].every(video => !video.paused));
  await page.locator('#pause-pair').click();
  await page.waitForFunction(() => [...document.querySelectorAll('video')].every(video => video.paused));
  await page.locator('#seek-pair').fill('0.4');
  await page.waitForFunction(() => [...document.querySelectorAll('video')].every(video => Math.abs(video.currentTime-.4) < .1));
  await page.locator('#sample').selectOption('one');
  assert.equal(await page.isVisible('#optimization'),false);
  assert.match(await page.locator('#recommendation').innerText(), /No validated project recommendation/);
  assert.match(await page.locator('#scope-note').innerText(), /does not qualify/);
  assert.equal(await page.locator('#original-video').getAttribute('src'), null);

  const variants = structuredClone(multi);
  variants.config.variants = [{id:'match-source',label:'Match source',pixel_format:'source',resolution:'original'},{id:'420',label:'4:2:0 comparison',pixel_format:'yuv420p',resolution:'original'}];
  variants.trials = [{...multi.trials[0],variant:'match-source'}, {...multi.trials[1],variant:'420',pixel_format:'yuv420p'}];
  await load(variants);
  await page.locator('#results > summary').click();
  assert.equal(await page.locator('#rows tr').count(), 2);
  assert.match(await page.locator('#rows').innerText(), /Match source/);
  assert.match(await page.locator('#rows').innerText(), /4:2:0 comparison/);
  assert.match(await page.locator('#recommendation').innerText(), /No validated project recommendation/);
  await page.locator('#rows .pick').filter({hasText:'4:2:0 comparison'}).click();
  await page.locator('#evidence > summary').click();
  const variantExport = await downloadJSON('#export');
  assert.equal(variantExport.data.evidence_status, 'provisional');
  assert.equal(variantExport.data.validated, false);
  assert.equal(variantExport.data.variant, '420');
  assert.equal(variantExport.data.pixel_format, 'yuv420p');
  assert.equal(variantExport.data.audio_mode, variants.config.audio_mode ?? 'copy');

  const weighted = structuredClone(multi);
  weighted.config.samples.push({label:'Another section'});
  weighted.samples = [{...multi.samples[0], source_id:'source-1', source_seconds:100}, {...multi.samples[1], source_id:'source-1', source_seconds:100}, {...multi.samples[0],id:'three',source_id:'source-2',source_seconds:1000}];
  weighted.trials = [multi.trials[0],multi.trials[1],{...multi.trials[0],id:'a-three',sample:'three',bytes:300,encode_seconds:20,vmaf:96}];
  weighted.config.target_vmaf = 90;
  await load(weighted);
  assert.equal(Number(await page.locator('#minutes').inputValue()), 1100/60);
  assert.equal(await page.evaluate(() => window.__archivebench.current().minutes), 1100/60);
  assert.match(await page.locator('#duration option').first().innerText(), /18 min 20 sec/);
  assert.match(await page.locator('#selection-details').textContent(), /Weakest scene: Second/);
  assert.match(await page.locator('#selection-details').textContent(), /selected-source video-only projection/);
  assert.match(await page.locator('#selection-details').textContent(), /3\/3 samples measured/);
  assert.match(await page.locator('#saved-conclusion').textContent(), /Provisional/);

  const heldout = structuredClone(payload);
  const tuning = {...payload.trials.find(trial => (trial.stage ?? 'tuning') === 'tuning'), id:'heldout-tuning', sample:'sample-1', stage:'tuning', vmaf:98};
  heldout.config.samples = [{}];heldout.config.validation_samples = [{}];heldout.config.target_vmaf = 93;
  heldout.samples = [{...payload.samples[0], id:'sample-1', stage:'tuning'}, {...payload.samples[0], id:'validation-1', stage:'validation'}];
  heldout.trials = [tuning, {...tuning,id:'heldout-check',stage:'validation',sample:'validation-1',vmaf:94}];
  heldout.validation_shortlist = [{variant:tuning.variant ?? 'legacy',encoder:tuning.encoder,quality:tuning.quality}];
  heldout.validation_target = 93;heldout.validation_required = 1;heldout.skipped = [];
  await load(heldout);
  assert.match(await page.locator('#saved-conclusion').textContent(), /Validated choices/);
  assert.equal(await page.locator('.recommendation-choice').count(),3);
  assert.match(await page.locator('#recommendation').innerText(), /Smallest file.*Fastest encode.*Highest measured quality/s);
  assert.doesNotMatch(await page.locator('#recommendation').innerText(), /libx265|libsvtav1|libvpx/);
  await page.locator('.limits > summary').click();
  await page.locator('#target').fill('96');await page.locator('#target').dispatchEvent('input');
  assert.match(await page.locator('#recommendation').innerText(), /No validated project recommendation/);
  const heldoutSettings = await downloadJSON('#export');
  assert.equal(heldoutSettings.data.validated,false);
  assert.equal(heldoutSettings.data.validation_target,93);
  assert.equal(heldoutSettings.data.validation_coverage,1);
  heldout.trials[1].vmaf = 92;
  await load(heldout);
  await page.locator('.limits > summary').click();
  await page.locator('#target').fill('90');await page.locator('#target').dispatchEvent('input');
  assert.match(await page.locator('#recommendation').innerText(), /No validated project recommendation/);
  assert.equal(await page.locator('.recommendation-choice').count(),0);
  assert.equal(await page.locator('#rows tr').count(),1);
  assert.equal((await downloadJSON('#export')).data.evidence_status,'failed');

  heldout.trials[1].vmaf = 94;
  heldout.trials[1].vmaf_p5 = 70;
  heldout.trials[0].vmaf_p5 = 95;
  await load(heldout);
  await page.locator('.limits > summary').click();
  await page.locator('#low-target').fill('90');
  assert.match(await page.locator('#selection-status').innerText(), /Fresh footage weakest 5% is below minimum score/);
  assert.equal(await page.locator('.recommendation-choice').count(),0);

  const choices = structuredClone(heldout);
  choices.trials = [];
  choices.validation_shortlist = [];
  for (const [encoder,score,bytes,seconds] of [['libvpx-vp9',95,100,20],['libx265',96,200,10],['libsvtav1',98,300,30]]) {
    choices.validation_shortlist.push({variant:tuning.variant ?? 'legacy',encoder,quality:tuning.quality});
    choices.trials.push({...tuning,id:`${encoder}-tuning`,encoder,vmaf:score,vmaf_p5:score,bytes,encode_seconds:seconds}, {...tuning,id:`${encoder}-fresh`,sample:'validation-1',stage:'validation',encoder,vmaf:score,vmaf_p5:score});
  }
  await load(choices);
  for (const [goal,encoder] of [['Smallest file','libvpx-vp9'],['Fastest encode','libx265'],['Highest measured quality','libsvtav1']]) {
    const card = page.locator('.recommendation-choice').filter({hasText:goal});
    await card.click();
    assert.equal(JSON.parse(await page.locator('#handoff-settings').textContent()).encoder,encoder);
    assert.ok((await page.locator('#handoff-message').inputValue()).includes(encoder));
    const codecColors = await page.evaluate(goal => {
      const card = [...document.querySelectorAll('.recommendation-choice')].find(el=>el.textContent.includes(goal));
      return [card.querySelector('.recommendation-label'),card.querySelector('strong'),document.getElementById('selected-title'),document.getElementById('handoff-title')].map(el=>getComputedStyle(el).color);
    },goal);
    assert.equal(new Set(codecColors).size,1,'codec accents match across the report');
  }

  const hostile = structuredClone(multi);
  hostile.samples[0].label = '<img src="https://invalid.example/leak" onerror="window.injected=true">';
  hostile.config.variants = [{id:'hostile',label:'<img src="https://invalid.example/variant" onerror="window.injected=true">'},{id:'other',label:'Other'}];
  hostile.trials = hostile.trials.map(trial => ({...trial,variant:'hostile'}));
  await load(hostile);
  await page.locator('#quality-chart circle').first().hover();
  await page.locator('.benchmark-tooltip:visible').waitFor();
  assert.equal(await page.locator('.benchmark-tooltip img').count(),0);
  assert.match(await page.locator('.benchmark-tooltip:visible').textContent(), /<img/);
  await page.locator('#evidence > summary').click();
  assert.equal(await page.locator('#sample-evidence img').count(), 0);
  assert.equal(await page.evaluate(() => window.injected), undefined);

  // Same encoder and control, different efforts. Inspect must select and pin the exact pair.
  const scoped = structuredClone(heldout);
  const variant = {id:'source',label:'Source <test>',pixel_format:'source',resolution:'original'};
  Object.assign(scoped.config,{strategy:'progressive',depth:'thorough',variants:[variant],quality_floor:93});
  const row = {...tuning,variant:'source',encoder:'libx265',quality:23,effort:'compact',vmaf:96,bytes:300,encode_seconds:2};
  const alt = {...row,effort:'fast',vmaf:95.8,encode_seconds:1,bytes:500};
  scoped.trials = [alt,row].flatMap(p=>[
    {...p,id:p.effort}, {...p,id:p.effort+'-check',stage:'validation',sample:'validation-1',vmaf:94},
  ]);
  scoped.validation_shortlist = [row,alt];
  const personal = {...row,evidence_status:'validated',coverage:1,expected:1,validation_coverage:1,validation_expected:1};
  const alternative = {...personal,...alt,delta_encode_seconds:-1,delta_bytes:200,delta_vmaf:-.2};
  const domain = {choices:{personal,alternative,best_vmaf:96,fastest:null,smallest:personal},time:{frontier:[]},storage:{frontier:[]}};
  scoped.optimization.variants = {source:{exploration:domain,validated:domain}};
  await load(scoped);
  assert.match(await page.innerText('#optimization'),/Source <test>[\s\S]*Fresh validation passed/);
  await page.locator('#optimization [data-choice=validated]').press('Enter');
  assert.match(await page.inputValue('#compare-a'),/fast/);
  assert.match(await page.inputValue('#compare-b'),/compact/);
  assert.equal((await downloadJSON('#export')).data.effort,'compact');
  await page.locator('.limits > summary').click();
  await page.fill('#target','95');
  assert.equal(await page.isVisible('#optimization'),false);
  assert.doesNotMatch(await page.innerText('#comparison'),/Passed fresh-footage checks/);
  assert.equal((await downloadJSON('#export')).data.validated,false);

  scoped.config.goal = 'fastest';
  scoped.config.search = 'bayesian';
  scoped.discovery = {winner:alt,stops:[{encoder:'libx265',effort:'fast',reason:'quality bound',untested:2}],
    attempts:[{...alt,scores:{'sample-1':95.8},prediction:{vmaf:{mean:95,sd:1.2}}}]};
  scoped.optimization.frozen = true;
  domain.choices = {personal:null,reason:'Fresh checks incomplete'};
  scoped.trials = [alt];
  await load(scoped);
  assert.equal(await page.locator('#optimization [data-choice]').count(),0);
  assert.match(await page.innerText('#search-trace'),/quality bound[\s\S]*2 untested/);
  await page.locator('#search-trace summary').press('Enter');
  assert.match(await page.innerText('#search-trace'),/95 ± 1.2/);
  assert.equal((await downloadJSON('#export')).data.validated,false);
  const empty = structuredClone(payload); empty.trials = []; empty.samples = [];
  await load(empty);
  assert.equal(await page.isVisible('#optimization'),false);
  assert.equal(await page.locator('#export').isVisible(), false);
  assert.equal(await page.locator('#rows tr').count(), 0);
  assert.match(await page.locator('#time-chart').innerText(), /No measurements/);
  assert.deepEqual(failures, []); assert.deepEqual(requests, []);
  console.log('PASS: offline charts, direction cues, marker states, keyboard selection, structured tooltips, collapsed result table, precise projections, saved conclusion, settings handoff and exports, review state, playback synchronization, hostile labels, empty data, both themes, narrow layouts; no network requests.');
} finally { await browser.close(); }

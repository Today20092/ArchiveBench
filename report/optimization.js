// The Python analysis owns all ranking, deltas and normalized curve coordinates.
export const esc = value => String(value ?? '').replace(/[&<>"']/g, ch =>
  ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[ch]));
export const qualityLabel = row => `${row.encoder.endsWith('_nvenc') ? 'CQ' : row.encoder === 'librav1e' || /_(amf|vaapi)$/.test(row.encoder) ? 'QP' : row.encoder.endsWith('_qsv') ? 'ICQ' : row.encoder.endsWith('_videotoolbox') ? 'q:v' : 'CRF'} ${row.quality}${row.effort ? ` · ${row.effort}` : ''}`;
const setting = row => esc(`${row.encoder} · ${qualityLabel(row)}`);
const num = n => Number.isFinite(n) ? String(Number(n.toPrecision(4))) : 'unavailable';
const signed = n => (n > 0 ? '+' : '') + num(n);
const mib = bytes => bytes / 2 ** 20;
const details = (title, body) => `<details><summary>${title}</summary>${body}</details>`;

function uncertainty(pair) {
  if (!pair) return '<p>No paired source comparison.</p>';
  if (pair.reason) return `<p>${esc(pair.reason)} (${num(pair.sources)} matched)</p>`;
  const intervals = [['weakest_vmaf', 'VMAF'], ['hours_per_source_hour', 'h/input h'], ['gib_per_source_hour', 'GiB/input h']];
  return `<p>Median changes across ${num(pair.sources)} sources with 95% intervals</p><ul>${intervals.map(([key, unit]) => {
    const metric = pair[key];
    if (!metric?.ci95) return `<li>${unit} unavailable</li>`;
    return `<li>${signed(metric.median)} ${unit} (${metric.ci95.map(signed).join(' to ')})${metric.inconclusive ? ' · inconclusive' : ''}</li>`;
  }).join('')}</ul>`;
}

function noise(point) {
  const timing = point.timing_noise;
  return Number.isFinite(timing?.median_cv_pct)
    ? `Timing variation ${num(timing.median_cv_pct)}% across ${num(timing.repeated_sections)} repeated sections (${num(timing.timings)} encodes)`
    : 'Timing variation unavailable without repeated encodes';
}

function curve(data, time) {
  const points = data.frontier;
  const first = points[0], last = points.at(-1);
  const title = time ? 'Quality vs. encoding time' : 'Quality vs. video size';
  const cost = p => time ? `${num(p.encode_seconds)} s` : `${num(mib(p.bytes))} MiB`;
  const axis = time ? 'Time' : 'Storage';
  const bend = data.knee ? setting(data.knee) : esc(data.reason || 'No confirmed bend.');
  if (!first) return `<p>${axis} knee · ${bend}</p>`;
  const coords = points.map(p => [10 + p.normalized_cost * 300, 105 - p.normalized_vmaf * 95]);
  const chart = `<figure>
    <figcaption>${title} · weakest VMAF</figcaption>
    <div class="opt-plot"><div><span>${first === last ? '' : num(last.vmaf)}</span><span>${num(first.vmaf)}</span></div>
      <svg viewBox="0 0 320 115" aria-hidden="true">
        <path d="M10 10V105H310" fill="none" stroke="currentColor"/>
        <polyline points="${coords.join(' ')}" fill="none" stroke="var(--accent)" stroke-width="2"/>
        ${coords.map(([x,y],i) => `<circle cx="${x}" cy="${y}" r="4" fill="var(--accent)"/>
          ${points[i].normalized_cost === data.knee?.normalized_cost ? `<circle cx="${x}" cy="${y}" r="8" fill="none" stroke="currentColor" stroke-width="2"/>` : ''}`).join('')}
      </svg><div><span>${cost(first)}</span><span>${first === last ? '' : cost(last)}</span></div>
    </div>
  </figure>`;
  const steps = points.map((p,i) => {
    const rate = time ? `${num(p.vmaf_per_second)} VMAF per extra second (${num(p.vmaf_per_10pct_time)} per 10% more time)` :
      `${num(p.vmaf_per_gib)} VMAF per extra GiB (${num(p.vmaf_per_10pct_size)} per 10% more video)`;
    const costOfSaving = Number.isFinite(p.minutes_per_gib_saved)
      ? `<p>${num(p.minutes_per_gib_saved)} extra encoding minutes per GiB saved.</p>` : '';
    return `<li><strong>${setting(p)}</strong> · ${esc(p.evidence_status)}<br>
      ${cost(p)} · ${num(p.vmaf)} VMAF${i ? ` · ${rate}
      ${details('Change from previous point', `<p>${signed(p.delta_vmaf)} VMAF · ${signed(p.delta_encode_seconds)} s · ${signed(mib(p.delta_bytes))} MiB</p>${costOfSaving}${uncertainty(p.uncertainty)}`)}` : ''}
      </li>`;
  }).join('');
  return `<div>${chart}<p><strong>${axis} knee</strong> · ${bend}</p><ol>${steps}</ol></div>`;
}

function comparison(pick, alt) {
  const rows = [
    ['Weakest VMAF', num(pick.vmaf), signed(alt?.delta_vmaf)],
    ['Encode seconds', num(pick.encode_seconds), signed(alt?.delta_encode_seconds)],
    ['Video MiB', num(mib(pick.bytes)), signed(mib(alt?.delta_bytes))],
  ];
  return `<table aria-label="Measured tuning samples"><thead><tr><th scope="col">Sample totals</th>
    <th scope="col">Personal choice</th>${alt ? '<th scope="col">Change with alternative</th>' : ''}</tr></thead>
    <tbody>${rows.map(([label, value, change]) => `<tr><th scope="row">${label}</th><td>${value}</td>${alt ? `<td>${change}</td>` : ''}</tr>`).join('')}</tbody></table>`;
}

function domainView(analysis, domain, key, action) {
  const {personal, alternative, fastest, smallest, baseline, best_vmaf, reason} = domain.choices;
  const {preferences: prefs, uncertainty: method} = analysis;
  const validated = key === 'validated';
  const why = {
    balanced: 'Quality, time and size carry equal weight across their measured ranges.',
    quality: 'Highest weakest-section score within your limits.',
    time: 'Fastest encode within your quality tolerance and limits.',
    storage: 'Smallest video within your quality tolerance and limits.',
  }[prefs.priority];
  const named = p => p ? `${setting(p)} (${esc(p.evidence_status)})` : 'No confirmed choice';
  const extremes = `<p>Fastest · ${named(fastest)}<br>Smallest · ${named(smallest)}</p>`;
  const curves = `<p>Each line joins efficient measurements. A circled point marks the knee, where further gains start to tail off. Rates compare consecutive points on that line.</p>
    <div class="opt-curves">${curve(domain.time, true)}${curve(domain.storage, false)}</div>`;
  const limits = [
    prefs.max_hours_per_hour != null && `At most ${num(prefs.max_hours_per_hour)} encoding h/input h`,
    prefs.min_saving_pct != null && `At least ${num(prefs.min_saving_pct)}% video savings`,
    prefs.max_minutes_per_gib != null && `At most ${num(prefs.max_minutes_per_gib)} extra minutes/GiB saved vs. the fastest eligible setting`,
  ].filter(Boolean);
  const explanation = details('Limits, sample rates and uncertainty', `
    ${limits.length ? `<p>${limits.join(' · ')}</p>` : ''}
    <p>${esc(analysis.basis)}</p>
    ${baseline ? `<p>Fastest before the extra time limit · ${named(baseline)}</p>` : ''}
    ${personal ? `<p>Estimated per input hour · ${num(personal.hours_per_source_hour)} encoding h · ${num(personal.gib_per_source_hour)} GiB of video.
      Video savings ${personal.saving_pct == null ? 'unavailable' : num(personal.saving_pct) + '%'}.
      ${personal.extra_minutes_per_gib != null ? `${num(personal.extra_minutes_per_gib)} extra minutes/GiB saved vs. fastest.` : ''}</p>
      <p>Personal choice · ${noise(personal)}.</p>
      ${alternative ? `<p>Alternative · ${noise(alternative)}.</p>${uncertainty(alternative.uncertainty)}` : '<p>No confirmed alternative for paired source intervals.</p>'}` : ''}
    <p>${esc(method.timing_noise)}</p><p>${esc(method.method)} ${esc(method.units)} ${esc(method.limits)}</p>`);
  const band = `Within ${num(prefs.tolerance)} VMAF of the best${best_vmaf == null ? '' : ' (' + num(best_vmaf) + ')'} after limits.`;
  const decision = personal ? `<div class="opt-decision"><div><strong class="opt-pick">${setting(personal)}</strong>
    <p>${validated ? 'Fresh validation passed' : 'Exploration only · ' + esc(personal.evidence_status)} · ${num(personal.coverage)}/${num(personal.expected)} tuning sections ·
    ${personal.validation_expected ? `${num(personal.validation_coverage)}/${num(personal.validation_expected)} fresh` : 'no fresh checks'}${Number.isFinite(personal.validation_vmaf) ? ' (weakest ' + num(personal.validation_vmaf) + ' VMAF)' : ''}</p>
    <p>${analysis.frozen ? 'Only the setting chosen during tuning can qualify for this goal.' : `${esc(why)} ${band}`}</p>
    </div><div><p>${alternative ? 'Alternative · ' + named(alternative) : 'No other confirmed choice within tolerance.'}</p>
    ${comparison(personal, alternative)}
    </div></div>${action ? `<button type="button" data-choice="${key}">${esc(action)}</button>` : ''}`
    : `<p><strong>${validated ? 'No validated recommendation.' : 'No tuning choice.'}</strong> ${esc(reason || 'No eligible measurement.')}</p>`;
  return `${decision}${details('Fastest, smallest and quality curves', `<p>${band}</p>${extremes}${personal && reason ? `<p>${esc(reason)}</p>` : ''}${curves}`)}${explanation}`;
}

const minutes = seconds => `${num(seconds / 60)} min`;

function paybackView(payback) {
  if (!payback) return '';
  const {first, winner, extra_search_seconds: cost, seconds_saved_per_hour: rate,
    break_even_source_seconds: threshold, includes_pack} = payback;
  if (![first, winner].every(row => typeof row?.encoder === 'string' && Number.isFinite(row.quality) && Number.isFinite(row.vmaf)) ||
      !Number.isFinite(cost) || cost < 0 || !Number.isFinite(rate) ||
      (rate > 0 && !(Number.isFinite(threshold) && threshold >= 0))) return '';
  const same = first.encoder === winner.encoder && first.effort === winner.effort && first.quality === winner.quality;
  const estimate = rate > 0
    ? `Estimated encoding savings of ${minutes(rate)} per source hour. Break-even at ${minutes(threshold)} of footage.`
    : `${same ? 'The first setting won. ' : ''}No measured encoding gain. No break-even point.`;
  return `<p><strong>Does extra testing save time?</strong></p>
    <div class="opt-decision"><div>
      <label>Project length in hours (example)
        <input id="payback-hours" type="number" inputmode="decimal" min="0" step="any" value="4">
      </label>
      <p><strong><output for="payback-hours"></output></strong></p>
      <p>${estimate}</p>
    </div><div>
      <p>Extra testing took ${minutes(cost)} after the first complete tuning pass${includes_pack ? ', including pack assembly' : ''}. This excludes the fresh check.</p>
      <p>Tuning baseline · ${setting(first)} · ${num(first.vmaf)} VMAF<br>
        Winner · ${setting(winner)} · ${num(winner.vmaf)} VMAF</p>
      ${payback.change?.summary ? `<p>${esc(payback.change.summary)}</p>` : ''}
      <p>Only the winner passed fresh validation. Both scores are from tuning. With one timing per setting, small differences may be noise.</p>
    </div></div>`;
}

function paybackResult(payback, hours) {
  const saved = hours * payback.seconds_saved_per_hour;
  const net = saved - payback.extra_search_seconds;
  if (!(hours > 0) || !Number.isFinite(net)) return 'Enter a positive project length in hours.';
  const encoding = saved < 0 ? `${minutes(-saved)} more encoding` : `${minutes(saved)} saved on encoding`;
  const gib = payback.change?.gib_change_per_hour * hours;
  const size = Number.isFinite(gib) && gib !== 0
    ? ` · ${num(Math.abs(gib))} GiB ${gib > 0 ? 'more' : 'less'} video` : '';
  return `${encoding} · ${net === 0 ? 'Break-even' : minutes(Math.abs(net)) + (net > 0 ? ' saved overall' : ' lost overall')}${size}`;
}

export function renderOptimization(root, analysis, config, action, choose) {
  const variants = Object.keys(analysis.variants);
  const previous = root.querySelector('select')?.value;
  root.innerHTML = '<label>Output format<select></select></label><div></div>';
  const selector = root.querySelector('select'), content = root.lastElementChild;
  for (const id of variants) {
    const v = config.variants?.find(v => v.id === id) ?? config;
    selector.add(new Option([v.label ?? id, v.pixel_format, v.resolution].filter(Boolean).join(' · '), id));
  }
  selector.parentElement.hidden = variants.length < 2;
  if (variants.includes(previous)) selector.value = previous;
  const draw = () => {
    const {validated, exploration} = analysis.variants[selector.value];
    const scoringNote = analysis.scoring_notes?.[selector.value];
    const hasPick = Boolean(validated.choices.personal);
    const tuning = domainView(analysis, exploration, 'exploration', analysis.frozen ? '' : action);
    const floor = analysis.quality_floor;
    const payback = config.goal === 'fastest' && variants.length === 1 && analysis.search_payback;
    content.innerHTML = `<p>${variants.length === 1 ? esc(selector.options[0].text) + ' · ' : ''}All tuning sections · ${floor ? 'minimum VMAF ' + esc(floor) : 'no minimum VMAF'}${analysis.max_gib_hour == null ? '' : ' · up to ' + num(analysis.max_gib_hour) + ' GiB/input h'} · ${esc(analysis.preferences.priority)} priority</p>
      ${scoringNote ? `<p>${esc(scoringNote)}</p>` : ''}
      ${paybackView(payback)}
      ${hasPick ? domainView(analysis, validated, 'validated', action) :
        '<p><strong>No validated recommendation.</strong></p>'}
      ${hasPick ? details('Explore tuning measurements separately', tuning) : tuning}
      ${!hasPick && (validated.choices.fastest || validated.choices.smallest || validated.time.knee || validated.storage.knee)
        ? details('Other fresh checks', domainView(analysis, validated, 'validated', '')) : ''}`;
    const hours = content.querySelector('#payback-hours');
    if (hours) {
      const result = content.querySelector('output');
      // A change to the limits can briefly hide the estimate. Retain the example for this run.
      if (root.dataset.paybackHours !== undefined) hours.value = root.dataset.paybackHours;
      hours.oninput = () => {
        root.dataset.paybackHours = hours.value;
        result.textContent = paybackResult(payback, hours.valueAsNumber);
      };
      hours.oninput();
    }
    for (const button of content.querySelectorAll('[data-choice]')) {
      const key = button.dataset.choice;
      button.onclick = () => choose(analysis.variants[selector.value][key].choices, key);
    }
  };
  selector.onchange = draw;
  draw();
}

export function searchTrace({config, discovery}, {showStatus = false} = {}) {
  const bayesian = config?.search === 'bayesian' || discovery?.search === 'bayesian';
  if (!bayesian && !discovery) return '';
  const {attempts = [], stops = [], unmeasured_sections} = discovery ?? {};
  const reasons = stops.map(stop => `<li>${esc(stop.encoder)} · ${esc(stop.effort)} · ${esc(stop.reason)}
    ${Number.isFinite(stop.best_expected_improvement_pct) ? `(best expected gain ${num(stop.best_expected_improvement_pct)}%)` : ''}
    · ${num(stop.untested)} untested controls</li>`);
  const status = showStatus && discovery?.search_complete === false
    ? '<p><strong>Search incomplete.</strong> Fresh checks can confirm a measured setting. Other settings may still be better.</p>' : '';
  const stopsList = reasons.length ? `<ul>${reasons.join('')}</ul>` : '';
  if (!bayesian) return status + stopsList;
  const limits = `Minimum expected gain ${num(config.min_improvement_pct ?? discovery?.min_improvement_pct ?? 0)}%. The actual gap to the best setting can be larger.`;
  const metrics = [['vmaf','Weakest VMAF'], ['bytes','Video MiB'], ['encode_seconds','Encode s'], ['evaluation_seconds','Encode + score s']];
  const trace = attempts.map(row => {
    const pred = row.prediction;
    const measured = Object.keys(row.scores ?? {}).length;
    const complete = measured && measured === config.samples.length;
    return `<li><strong>${setting(row)}</strong> · ${esc(row.reason)} · ${esc(row.status)} · ${measured}/${config.samples.length} sections
      ${!complete ? '<p>Partial attempt. No comparable total.</p>' : ''}
      <table aria-label="Tuning attempt"><thead><tr><th>Sample metric</th><th>Measured</th><th>Predicted ± SD</th></tr></thead>
      <tbody>${metrics.map(([key, name]) => {
        const fmt = n => num(key === 'bytes' ? mib(n) : n);
        return `<tr><th scope="row">${name}</th><td>${complete ? fmt(row[key]) : '—'}</td>
          <td>${pred?.[key] ? `${fmt(pred[key].mean)} ± ${fmt(pred[key].sd)}` : '—'}</td></tr>`;
      }).join('')}</tbody></table>
      ${pred ? `<p>Expected gain ${num(pred.expected_improvement_pct)}% · ${num(pred.expected_improvement_pct_per_second)}% per second · predicted chance of meeting limits ${num(100 * pred.feasibility)}%</p>` : ''}
    </li>`;
  });
  return `<p><strong>Bayesian search</strong> · ${limits}</p>
    ${status}${stopsList || '<p>Stop details unavailable.</p>'}
    ${unmeasured_sections == null ? '' : `<p>Unmeasured sections across attempts · ${num(unmeasured_sections)}</p>`}
    ${details('Predictions and measurements', `<p>SD is the model’s predicted spread (one standard deviation). A dash means no prediction or incomplete measurements. Cached times are historical observations. They do not measure time spent on this run.</p>
      ${trace.length ? `<ol>${trace.join('')}</ol>` : '<p>No attempts recorded.</p>'}`)}`;
}

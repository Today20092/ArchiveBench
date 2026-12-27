// Choose what becomes smaller in a finished project. Every number on this page comes from the
// server's contents preview, the same report as `archivebench contents`; nothing is decided here.
import { esc } from '../report/optimization.js';

const $ = (id) => document.getElementById(id);
const OPTIONS = {
  keep: 'Keep unchanged',
  smaller: 'Smaller file, same size in pixels',
  'fewer-pixels': 'Smaller file, fewer pixels',
};
const GROUPS = {
  camera_clips: 'Camera clips',
  finished_exports: 'Finished exports',
  unknown: 'Unknown files',
  proxies: 'proxies',
  audio: 'audio',
  subtitles: 'subtitles',
  project_files: 'project files',
  luts: 'LUTs',
};
const PROJECT_GROUPS = ['camera_clips', 'finished_exports'];
const UNCLEAR = 'unknown';
const FACTS = {
  audio: 'Audio',
  captions: 'Captions inside the video',
  color: 'Color',
  orientation: 'Rotation',
  timing: 'Frame timing',
  timecode: 'Timecode',
  camera_data: 'Camera data',
  metadata: 'Camera name and file details',
};
// The preview names command line flags; on this page the same fix is a field.
const FIXES = {
  camera_data_policy: 'Set Camera data to Preserve (in MOV) or Drop.',
  cover_art: 'Set Camera data to Drop.',
  container: 'Set Container to MOV.',
  crop_box: 'Set Container to MOV.',
  timecode_policy: 'Set Timecode to Preserve (in MOV or MP4) or Drop.',
  playback: 'Choose another preset or container.',
};
const CODECS = { hevc: 'H.265', h264: 'H.264', av1: 'AV1', vp9: 'VP9' };
const SIZES = ['1440p', '1080p', '720p'];
const MAX_ROWS = 100;

const scene = (side) => `<span class="frame" aria-hidden="true"><svg viewBox="0 0 160 90" style="width:${side}%">
  <rect width="160" height="90" fill="#f0b48a"/><rect y="34" width="160" height="20" fill="#e58f77"/>
  <circle cx="112" cy="46" r="12" fill="#ffe3ad"/><path d="M0 54h160v36H0z" fill="#28506a"/>
  <path d="M0 54h52l-12-12-9 6-13-16-18 18z" fill="#3b3f55"/><path d="M58 66h40l-7 9H65z" fill="#142330"/>
  <path d="M78 28v36h-16z" fill="#f7f1e6"/><path d="M81 34v30h12z" fill="#e6dccb"/>
  <path d="M100 62h24M104 70h16M20 74h22" stroke="#ffe3ad" stroke-width="2"/></svg></span>`;

const sum = (values) => values.reduce((total, value) => (total === null || value === null ? null : total + value), 0);

export function createProjectFlow({ apiPost, fmtBytes, plural, showToast, showPreflight, clearPreflight, policies, presets }) {
  const flow = { source: null, report: null, ticket: 0, checks: {}, evidence: '' };
  let choices = { project: 'keep', groups: {}, files: {} };
  // Unclear videos: null until answered, true when they follow the choice for the project.
  let include = null;
  let unsaved = false;
  const covered = () => (include ? [...PROJECT_GROUPS, UNCLEAR] : PROJECT_GROUPS);
  const size = (bytes) => (bytes === null || bytes === undefined ? 'Unknown' : fmtBytes(bytes));
  const files = (n) => plural(n, 'file');
  const device = () => ($('proj-device-known').checked ? $('proj-device-name').value.trim() : '');

  const usedPresets = () => `${$('archive-preset-select').value}|${$('proj-fewer-select').value}`;

  const body = () => ({
    source: flow.source,
    output_root: $('archive-output-input').value.trim(),
    preset_path: $('archive-preset-select').value,
    fewer_pixels: $('proj-fewer-select').value,
    policies: policies(),
    use: document.querySelector('input[name="proj-use"]:checked').value,
    device: device() || null,
    ...choices,
    ...(device() && Object.keys(flow.checks).length
      ? {
          playback_checks: Object.entries(flow.checks).map(([format, result]) => `${format}=${result}`),
          playback_evidence: flow.evidence || 'No note',
        }
      : {}),
  });

  // Redraw without losing the keyboard position.
  function swap(id, html) {
    const key = $(id).contains(document.activeElement) ? document.activeElement.dataset.key : null;
    $(id).innerHTML = html;
    if (key) [...$(id).querySelectorAll('[data-key]')].find((el) => el.dataset.key === key)?.focus();
  }

  function setBusy(text) {
    $('proj-busy').hidden = !text;
    $('proj-busy-stage').textContent = text;
    if (!text) $('proj-busy-count').textContent = '';
    $('proj-create-btn').disabled = Boolean(text) || !flow.report?.storage.copied_files;
  }

  function setError(message) {
    $('proj-error').hidden = !message;
    $('proj-error-text').textContent = message;
  }

  async function refresh() {
    if (!flow.source) return false;
    const ticket = ++flow.ticket;
    flow.sent = usedPresets();
    clearPreflight();
    setError('');
    setBusy(flow.report ? 'Updating…' : 'Looking through the folder…');
    try {
      const report = await apiPost('/api/archive/contents', body());
      if (ticket !== flow.ticket) return false;
      if (report.individual_clips) return 'clips';
      flow.report = report;
      if (!$('archive-output-input').value) {
        // The first look has no output folder yet; ask again for its drive.
        $('archive-output-input').value = report.default_output_root;
        return refresh();
      }
      render();
      setBusy('');
      return true;
    } catch (err) {
      if (ticket !== flow.ticket) return false;
      // An old result must not look like the answer to the new choice.
      // The settings stay, because one of them is often what must change.
      flow.report = null;
      $('proj-steps').hidden = false;
      $('proj-steps').classList.add('failed');
      $('proj-policy').open = true;
      renderExceptions();
      setBusy('');
      setError(err.message);
      return false;
    }
  }

  function playbackChip(items) {
    const name = device();
    if (!name) return '<span class="chip">? Playback not checked</span><span class="note">Name a device above to check it.</span>';
    if (!items.length) return '';
    const results = new Set(items.map((item) => item.result));
    const [cls, text] = results.has('fails')
      ? ['danger', '✕ Does not play on']
      : results.has('unknown')
        ? ['warn', '? Not checked on']
        : ['ok', '✓ Plays on'];
    return `<span class="chip ${cls}">${text} ${esc(name)}</span>`;
  }

  function renderCard(option) {
    const { report } = flow;
    const total = sum(covered().map((group) => report.groups[group].bytes));
    const count = sum(covered().map((group) => report.groups[group].files));
    const facts = report.options[option];
    const list = (title, items, cls, glyph) =>
      items.length
        ? `<li class="proj-lh">${title}</li>${items.map((item) => `<li class="${cls}"><b aria-hidden="true">${glyph}</b>${esc(item)}</li>`).join('')}`
        : '';
    let figure = fmtBytes(total);
    let note = `${files(count)}, as they are`;
    let lose = [];
    let keep = ['Everything stays the same'];
    let foot = '';
    if (facts) {
      const groups = covered().map((group) => facts.groups[group]);
      const changed = sum(groups.map((group) => group.source_bytes));
      const output = sum(groups.map((group) => group.output_bytes));
      const reduced = sum(groups.map((group) => group.fewer_pixels_files));
      const copies = sum(groups.map((group) => group.files));
      figure = size(output === null ? null : total - changed + output);
      note = !copies
        ? `No file can change${facts.excluded_because ? `: ${facts.excluded_because}` : ''}`
        : output === null
          ? `from ${fmtBytes(total)}. Nobody measured this size`
          : `from ${fmtBytes(total)}, about ${fmtBytes(changed - output)} less`;
      if (!copies) figure = fmtBytes(total);
      lose = [
        ...(reduced ? [`Pixels in ${files(reduced)}: at most ${facts.resolution}`] : []),
        reduced ? 'Some fine detail, less room to crop' : 'Some fine detail',
        ...facts.loses.map((name) => facts.keeps[name]),
      ];
      keep = [
        ...(option === 'smaller' ? ['Picture size in pixels'] : []),
        Object.keys(FACTS).filter((name) => !facts.loses.includes(name)).map((name, index) => (index ? FACTS[name].replace(/^./, (first) => first.toLowerCase()) : FACTS[name])).join(', '),
      ];
      foot = `${playbackChip(facts.playback)}
        <span class="row">
          ${device() && facts.playback.length ? `<button type="button" class="quiet small" data-check="${option}" data-key="check-${option}">How to check…</button>` : ''}
          <button type="button" class="quiet small" data-facts="${option}" data-key="facts-${option}">All details…</button>
        </span>`;
    }
    return `<div class="proj-card">
      <label class="proj-pick"><input type="radio" name="proj-project" value="${option}" data-key="project-${option}" ${choices.project === option ? 'checked' : ''}><strong>${OPTIONS[option]}</strong></label>
      ${scene(option === 'fewer-pixels' ? 50 : 100)}
      <div><span class="pack-big tabular">${figure}</span><span class="note">${esc(note)}</span></div>
      <ul>${list('You lose', lose, 'proj-lose', '−')}${list('You keep', keep, 'proj-keep', '✓')}</ul>
      <div class="proj-foot">${foot}</div>
    </div>`;
  }

  const optionList = (value, follow) =>
    `${follow ? `<option value="">${follow}</option>` : ''}${Object.entries(OPTIONS)
      .map(([name, label]) => `<option value="${name}" ${name === value ? 'selected' : ''}>${label}</option>`)
      .join('')}`;

  function outcome(row) {
    if (row.kept_because) return `Stays unchanged: ${row.kept_because}`;
    return row.in_copy ? `${fmtBytes(row.bytes)} → ${row.copy_bytes === null ? 'size unknown' : `about ${fmtBytes(row.copy_bytes)}`}` : 'Stays unchanged';
  }

  function groupOutcome(group, option) {
    if (option === 'keep') return 'Stays unchanged';
    const value = flow.report.options[option].groups[group];
    return `${files(value.files)}: ${fmtBytes(value.source_bytes)} → ${value.output_bytes === null ? 'size unknown' : `about ${fmtBytes(value.output_bytes)}`}`;
  }

  function renderExceptions() {
    // After a failed request the list still opens, so that an exception can be removed.
    const { report } = flow;
    const rows = new Map(report?.files.map((row) => [row.path, row]));
    const line = (kind, name, label, about, option, result) => `<div class="proj-exc">
      <div><strong>${esc(label)}</strong><span class="note">${about}</span></div>
      <div><select data-exc="${kind}" data-name="${esc(name)}" data-key="${kind}-${esc(name)}" aria-label="Choice for ${esc(label)}">${optionList(option)}</select><span class="note">${esc(result)}</span></div>
      <button type="button" class="quiet small" data-remove="${kind}" data-name="${esc(name)}" aria-label="Remove the exception for ${esc(label)}">Remove</button>
    </div>`;
    swap(
      'proj-exceptions',
      [
        ...Object.entries(choices.groups).filter(([group]) => !(include && group === UNCLEAR)).map(([group, option]) =>
          line('groups', group, GROUPS[group], report ? `Group · ${files(report.groups[group].files)} · ${fmtBytes(report.groups[group].bytes)}` : 'Group', option, report ? groupOutcome(group, option) : ''),
        ),
        ...Object.entries(choices.files).map(([name, option]) =>
          line('files', name, name, rows.has(name) ? `File · ${fmtBytes(rows.get(name).bytes)}` : 'File', option, rows.has(name) ? outcome(rows.get(name)) : ''),
        ),
      ].join('') || '<p>No exceptions.</p>',
    );
  }

  function renderUnchanged() {
    const { report } = flow;
    const kept = report.files.filter((row) => !row.in_copy && !row.kept_because);
    const add = (title, rows, why, button = '') =>
      rows.length
        ? [`<div><strong>${title}</strong><span class="tabular">${fmtBytes(sum(rows.filter((row) => !row.same_data_as).map((row) => row.bytes)))}</span><span>${why}</span>${button}</div>`]
        : [];
    const video = kept.filter((row) => covered().includes(row.group));
    const unknown = kept.filter((row) => row.group === UNCLEAR && !include);
    const other = kept.filter((row) => !covered().includes(row.group) && row.group !== UNCLEAR);
    const names = [...new Set(other.map((row) => GROUPS[row.group]))].join(', ');
    $('proj-unchanged-count').textContent = `${files(report.storage.untouched_files)} stay unchanged. See why`;
    $('proj-unchanged-list').innerHTML = [
      ...report.chosen_but_kept.map(
        (item) => `<div><strong>${files(item.files)}</strong><span class="tabular">${fmtBytes(item.bytes)}</span><span>${esc(item.example)}.${item.fix ? ` <b>${esc(FIXES[item.reason] ?? `To change this: ${item.fix}.`)}</b>` : ''}</span></div>`,
      ),
      ...add(files(video.length), video, 'You chose to keep these unchanged.'),
      ...add(
        `${plural(unknown.length, 'unknown file')}`,
        unknown,
        unknown.some((row) => row.chosen_by !== 'default')
          ? 'You chose to keep these unchanged.'
          : 'It is not clear what these are. They change only if you choose them.',
        '<button type="button" class="quiet small" data-review>Look at them…</button>',
      ),
      ...add(plural(other.length, 'other file'), other, `These never change: ${esc(names)}.`),
    ].join('');
  }

  function renderResult() {
    const { storage, status, project_bytes: whole, known_bytes: known, problems, files: rows } = flow.report;
    const copies = Object.keys(OPTIONS)
      .slice(1)
      .map((option) => {
        const chosen = rows.filter((row) => row.in_copy && row.choice === option);
        return { option, count: chosen.length, source: sum(chosen.map((row) => row.bytes)), output: sum(chosen.map((row) => row.copy_bytes)) };
      })
      .filter((part) => part.count);
    const width = (bytes) => `width:${((bytes / Math.max(known, 1)) * 100).toFixed(2)}%`;
    const later = storage.replacement;
    const drive = storage.drives.find((item) => item.holds.includes('copy'));
    const after = drive?.available_after_copy_bytes;
    const why =
      later.unavailable_because && copies.length
        ? later.unavailable_because.includes('--copy-gb')
          ? 'The total is unknown because nobody measured at least one of these sizes.'
          : `${later.unavailable_because}.`
        : '';
    $('proj-problems').hidden = status === 'complete';
    $('proj-problems').innerHTML = `<strong>The total is unknown</strong><p>${files(problems.length)} or folders could not be counted. The sizes below cover only what was found.</p>
      <ul>${problems.slice(0, 5).map((item) => `<li>${esc(item.path)}: ${esc(item.detail)}</li>`).join('')}</ul>${problems.length > 5 ? `<p>${problems.length - 5} more.</p>` : ''}`;
    $('proj-result').innerHTML = `<div class="proj-bars">
        <span>Now</span><div class="proj-bar" aria-hidden="true"><i class="old" style="${width(sum(copies.map((part) => part.source)))}"></i><i class="same" style="${width(storage.untouched_bytes)}"></i></div><strong class="tabular" id="proj-now">${whole === null ? `${fmtBytes(known)} found` : fmtBytes(whole)}</strong>
        <span>Later</span><div class="proj-bar" aria-hidden="true">${copies.map((part) => (part.output === null ? '<i class="unmeasured"></i>' : `<i class="new" style="${width(part.output)}"></i>`)).join('')}<i class="same" style="${width(storage.untouched_bytes)}"></i></div><strong class="tabular" id="proj-later">${copies.length ? size(later.projected_project_bytes) : size(whole)}</strong>
      </div>
      <div class="proj-key">
        ${copies.map((part) => `<span><i class="${part.output === null ? 'unmeasured' : 'new'}"></i>${files(part.count)}, ${part.option === 'smaller' ? 'same size in pixels' : 'fewer pixels'}: ${fmtBytes(part.source)} → ${part.output === null ? 'size unknown' : `about ${fmtBytes(part.output)}`}</span>`).join('')}
        <span><i class="same"></i>${files(storage.untouched_files)} unchanged: ${fmtBytes(storage.untouched_bytes)}</span>
      </div>
      ${copies.length ? '' : '<p><strong>Nothing becomes smaller yet.</strong> Choose an option or add an exception above.</p>'}
      ${why ? `<p>${esc(why)}</p>` : ''}
      ${after < 0 ? `<p class="danger-text"><strong>The copies do not fit.</strong> The drive has ${fmtBytes(drive.available_bytes)} free and the copies need about ${fmtBytes(storage.output_bytes)}.</p>` : ''}
      <p class="note">“Later” is after you approve deleting the originals. Until then the project and the copies together use ${storage.extra_copy.peak_bytes === null ? 'an unknown amount' : fmtBytes(storage.extra_copy.peak_bytes)}. Free on the drive for the copies: ${drive?.available_bytes === null || !drive ? 'unknown' : fmtBytes(drive.available_bytes)}.</p>`;
  }

  // Names and details of some videos disagree. Only the owner knows whether the choice covers them.
  function renderUnclear() {
    const videos = flow.report.files.filter((row) => row.group === UNCLEAR && row.format && !row.same_data_as);
    $('proj-unclear').hidden = !videos.length;
    if (!videos.length) return;
    $('proj-unclear-text').innerHTML = `<strong>${plural(videos.length, 'video')} (${fmtBytes(sum(videos.map((row) => row.bytes)))}) could be camera clips or exports.</strong> What should happen to ${videos.length === 1 ? 'it' : 'them'}? For example ${esc(videos[0].path)}.`;
    for (const input of $('proj-unclear').querySelectorAll('input')) input.checked = include !== null && (input.value === 'include') === include;
  }

  function render() {
    const { report } = flow;
    renderUnclear();
    $('proj-steps').hidden = false;
    $('proj-steps').classList.remove('failed');
    $('proj-total').textContent = `${files(report.files_seen)} · ${fmtBytes(report.known_bytes)}`;
    swap('proj-cards', Object.keys(OPTIONS).map(renderCard).join(''));
    const unmeasured = Math.max(
      ...Object.values(report.options).map((option) => sum(covered().map((group) => (option.groups[group].output_bytes === null ? 0 : option.groups[group].unmeasured_footage_files)))),
    );
    $('proj-basis').textContent = `Sizes are estimates from the preset’s own measurements. Unknown means that nobody measured it.${unmeasured > 0 ? ` ${files(unmeasured)} differ from the footage that the preset was measured on.` : ''}`;
    const notes = new Map(Object.values(report.options).flatMap((option) => option.editor_notes).map((note) => [note.title, note]));
    $('proj-notes').hidden = !notes.size;
    $('proj-notes-list').innerHTML = [...notes.values()].map((note) => `<div class="advisory-item"><strong>${esc(note.title)}</strong><span>${esc(note.message)} ${esc(note.action)}</span></div>`).join('');
    renderExceptions();
    renderUnchanged();
    renderResult();
  }

  // Add or change exceptions: groups first, then videos, narrowed by name.
  function renderPicker() {
    const query = $('proj-pick-filter').value.trim().toLowerCase();
    const only = $('proj-pick-group').value;
    const { report } = flow;
    const row = (kind, name, label, about, value, follow) => `<div class="proj-exc">
      <div><strong>${esc(label)}</strong><span class="note">${about}</span></div>
      <select data-exc="${kind}" data-name="${esc(name)}" aria-label="Choice for ${esc(label)}">${optionList(value, follow)}</select></div>`;
    const groups = Object.keys(report.options.smaller.groups).filter((group) => report.groups[group].files && (!only || group === only) && GROUPS[group].toLowerCase().includes(query));
    const videos = report.files.filter((item) => item.format && report.options.smaller.groups[item.group] && !item.same_data_as && (!only || item.group === only) && item.path.toLowerCase().includes(query));
    $('proj-pick-list').innerHTML =
      groups.map((group) => row('groups', group, `All ${GROUPS[group].toLowerCase()}`, `Group · ${files(report.groups[group].files)} · ${fmtBytes(report.groups[group].bytes)}`, choices.groups[group], group === 'unknown' ? 'Unchanged until you choose' : 'Same as the project')).join('') +
      videos.slice(0, MAX_ROWS).map((item) => row('files', item.path, item.path, `${GROUPS[item.group]} · ${fmtBytes(item.bytes)} · ${esc(item.reason)}`, choices.files[item.path], 'Same as its group')).join('') +
      (videos.length > MAX_ROWS ? `<p class="note">${videos.length - MAX_ROWS} more. Type part of a name to find them.</p>` : '') +
      (groups.length || videos.length ? '' : '<p>No group or video matches.</p>');
  }

  function openPicker(group = '') {
    $('proj-pick-filter').value = '';
    $('proj-pick-group').value = group;
    renderPicker();
    $('proj-pick-dialog').showModal();
  }

  function setException(select) {
    const { exc, name } = select.dataset;
    if (select.value) choices[exc][name] = select.value;
    else delete choices[exc][name];
    // Unclear files with their own choice no longer follow the project.
    if (exc === 'groups' && name === UNCLEAR) include = false;
  }

  function openPlayback(option) {
    const items = flow.report.options[option].playback;
    $('proj-play-title').textContent = `Does it play on ${device()}?`;
    $('proj-play-note').value = flow.evidence;
    $('proj-play-list').innerHTML = items
      .map((item) => {
        const [codec, pixels, container, dimensions] = item.format.split('/');
        const button = (result, label) => `<label class="proj-pill"><input type="radio" name="play-${esc(item.format)}" data-format="${esc(item.format)}" value="${result}" ${(flow.checks[item.format] ?? '') === result ? 'checked' : ''}>${label}</label>`;
        return `<fieldset class="proj-set"><legend>${esc(CODECS[codec] ?? codec)} · ${esc(dimensions)} · ${esc(container.toUpperCase())} <span class="note">${files(item.files)} · ${esc(pixels)}</span></legend>
          <p>${esc(item.short_check?.how ?? 'You recorded a result for this format.')}${item.other_sizes ? ` You reported: ${esc(item.other_sizes)}.` : ''}</p>
          <div class="proj-pills">${button('plays', 'It plays')}${button('fails', 'It does not play')}${button('', 'Not checked')}</div></fieldset>`;
      })
      .join('');
    $('proj-play-dialog').showModal();
  }

  function openFacts(option) {
    const facts = flow.report.options[option];
    $('proj-facts-title').textContent = facts.label;
    $('proj-facts-list').innerHTML = `<div class="proj-why"><div><strong>Preset</strong><span></span><span>${esc(facts.preset)}</span></div>${Object.entries(facts.keeps)
      .map(([name, text]) => `<div><strong>${FACTS[name]}</strong><span></span><span>${esc(text)}</span></div>`)
      .join('')}</div><p class="note">The job check can still keep more files unchanged.</p>`;
    $('proj-facts-dialog').showModal();
  }

  // The size options, then saved presets that already reduce the picture.
  function syncPresets() {
    const main = $('archive-preset-select');
    const fewer = $('proj-fewer-select');
    const reduced = presets().filter((preset) => preset.resolution !== 'original');
    const picked = reduced.find((preset) => preset.path === main.value)?.path ?? fewer.value;
    const chosen = [...SIZES, ...reduced.map((preset) => preset.path)].includes(picked) ? picked : '1080p';
    fewer.innerHTML = `<optgroup label="Same preset, smaller picture">${SIZES.map((name) => `<option value="${name}" ${name === chosen ? 'selected' : ''}>At most ${name}</option>`).join('')}</optgroup>${
      reduced.length ? `<optgroup label="Your presets with fewer pixels">${reduced.map((preset) => `<option value="${esc(preset.path)}" ${preset.path === chosen ? 'selected' : ''}>${esc(preset.name)}</option>`).join('')}</optgroup>` : ''
    }`;
    if (!flow.source) return;
    const paths = new Set(reduced.map((preset) => preset.path));
    for (const option of main.options) option.disabled = paths.has(option.value);
    if (paths.has(main.value)) main.value = [...main.options].find((option) => !option.disabled)?.value ?? '';
  }

  function setMode(project) {
    $('archive-scan-step').hidden = project;
    $('archive-policy-step').hidden = project;
    $('project-flow').hidden = !project;
    // One set of fields serves both ways to choose files.
    $(project ? 'proj-preset-slot' : 'archive-preset-slot').prepend($('archive-preset-field'));
    $(project ? 'proj-policy-slot' : 'archive-policy-slot').append($('archive-policy-fields'));
    $(project ? 'proj-output-slot' : 'archive-output-slot').prepend($('archive-output-field'));
    $('archive-run-step-num').textContent = project ? 'After creating the job' : 'Step 3 of 3';
  }

  function close() {
    ++flow.ticket;
    flow.source = null;
    flow.report = null;
    for (const option of $('archive-preset-select').options) option.disabled = false;
    setMode(false);
  }

  // True when `source` is a folder that this flow now shows; false sends the caller to the clip list.
  // `output` is the folder an earlier job used; without it the server suggests one.
  async function open(source, output = '') {
    if (source !== flow.last) {
      choices = { project: 'keep', groups: {}, files: {} };
      include = null;
      unsaved = false;
      flow.checks = {};
      $('archive-output-input').value = output;
    }
    flow.source = flow.last = source;
    flow.report = null;
    $('proj-steps').hidden = true;
    $('proj-name').textContent = source.split(/[\\/]/).filter(Boolean).pop() || source;
    $('proj-name').title = source;
    $('proj-total').textContent = '';
    syncPresets();
    setMode(true);
    const result = await refresh();
    if (result === 'clips') {
      close();
      return false;
    }
    return true;
  }

  async function create() {
    if (!flow.report) return;
    const ticket = ++flow.ticket;
    setError('');
    setBusy('Creating the job and testing one frame of each file…');
    try {
      const plan = await apiPost('/api/archive/contents-job', { ...body(), preview_id: flow.report.selection_id });
      if (ticket !== flow.ticket) return;
      setBusy('');
      unsaved = false;
      showPreflight(plan);
    } catch (err) {
      if (ticket !== flow.ticket) return;
      setBusy('');
      if (err.message.includes('changed since')) await refresh();
      setError(err.message);
    }
  }

  $('project-flow').addEventListener('change', (event) => {
    const { target } = event;
    unsaved = true;
    if (target.name === 'proj-unclear') include = target.value === 'include';
    if (target.name === 'proj-project') choices.project = target.value;
    else if (target.dataset.exc) setException(target);
    else if (target.name === 'proj-device' || target.id === 'proj-device-name') {
      if (target.id === 'proj-device-name' && target.value.trim()) $('proj-device-known').checked = true;
      // A result covers only the device it was seen on.
      flow.checks = {};
      if ($('proj-device-known').checked && !device()) {
        $('proj-device-name').focus();
        return;
      }
    }
    if (['proj-unclear', 'proj-project'].includes(target.name)) {
      if (include) choices.groups[UNCLEAR] = choices.project;
      else if (target.name === 'proj-unclear') delete choices.groups[UNCLEAR];
    }
    refresh();
  });
  $('project-flow').addEventListener('click', (event) => {
    const button = event.target.closest('button');
    if (!button) return;
    const { remove, name, check, facts } = button.dataset;
    if (remove) {
      delete choices[remove][name];
      unsaved = true;
      if (remove === 'groups' && name === UNCLEAR) include = null;
      $('proj-add-btn').focus();
      refresh();
    } else if (!flow.report && (check || facts || button.id === 'proj-add-btn' || 'review' in button.dataset)) showToast('Fix the problem above first.');
    else if (check) openPlayback(check);
    else if (facts) openFacts(facts);
    else if (button.id === 'proj-add-btn') openPicker();
    else if ('review' in button.dataset) openPicker('unknown');
  });
  $('proj-pick-filter').addEventListener('input', renderPicker);
  $('proj-pick-group').addEventListener('change', renderPicker);
  $('proj-pick-list').addEventListener('change', (event) => {
    setException(event.target);
    flow.dirty = true;
  });
  $('proj-pick-dialog').addEventListener('close', () => {
    if (flow.dirty) {
      unsaved = true;
      refresh();
    }
    flow.dirty = false;
  });
  $('proj-play-dialog').addEventListener('close', () => {
    const checks = Object.fromEntries(
      [...$('proj-play-list').querySelectorAll('input:checked')].filter((input) => input.value).map((input) => [input.dataset.format, input.value]),
    );
    const evidence = $('proj-play-note').value.trim();
    // Other options may hold results for formats that this dialog did not list.
    const listed = new Set([...$('proj-play-list').querySelectorAll('input')].map((input) => input.dataset.format));
    const others = Object.fromEntries(Object.entries(flow.checks).filter(([format]) => !listed.has(format)));
    const next = { ...others, ...checks };
    const same = JSON.stringify([next, evidence]) === JSON.stringify([flow.checks, flow.evidence]);
    flow.checks = next;
    flow.evidence = evidence;
    if (!same) refresh();
  });
  $('proj-create-btn').addEventListener('click', create);
  $('proj-retry-btn').addEventListener('click', refresh);

  return {
    open,
    close,
    syncPresets,
    active: () => Boolean(flow.source),
    source: () => flow.source,
    unsaved: () => unsaved,
    // "Use for Archive" can change the preset while a project is open.
    presetsChanged() {
      syncPresets();
      if (flow.source && usedPresets() !== flow.sent) refresh();
    },
    progress({ stage, done, total }) {
      if ($('proj-busy').hidden) return;
      if ($('proj-busy-stage').textContent !== stage) $('proj-busy-stage').textContent = stage;
      $('proj-busy-count').textContent = `${done} of ${total}`;
    },
  };
}

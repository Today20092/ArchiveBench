import { createMark, defineChart, dot, lineY, mountChart, ruleY, text } from '@tanstack/charts';
import {
  columnFilteringFeature,
  constructTable,
  createFilteredRowModel,
  createSortedRowModel,
  filterFn_includesString,
  globalFilteringFeature,
  rowSortingFeature,
  sortFn_alphanumeric,
  sortFn_text,
  tableFeatures,
} from '@tanstack/table-core';
import { storeReactivityBindings } from '@tanstack/table-core/store-reactivity-bindings';
import { tooltip } from '@tanstack/charts/tooltip';
import { portal } from '@tanstack/charts/tooltip/portal';
import { scaleLinear } from '@tanstack/charts/scales/linear';
import { pareto } from '../report/math.js';
import { esc, renderOptimization, searchTrace } from '../report/optimization.js';
import { blindEvidence, openBlind } from './blind.js';
import { createProjectFlow } from './project.js';
import { mountProjects } from './projects/main.tsx';

const $ = (id) => document.getElementById(id);
const csrfToken = document.querySelector('meta[name="archivebench-csrf"]')?.getAttribute('content') ?? '';
const boot = JSON.parse($('boot').textContent || '{}');

const fmtBytes = (bytes) => {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B';
  if (bytes >= 1024 ** 3) return `${(bytes / 1024 ** 3).toFixed(2)} GiB`;
  if (bytes >= 1024 ** 2) return `${(bytes / 1024 ** 2).toFixed(2)} MiB`;
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(1)} KiB`;
  return `${bytes} B`;
};

const fmtNum = (val, digits = 2) => (Number.isFinite(val) ? val.toFixed(digits) : 'n/a');
const fmtDur = (seconds) => {
  if (!Number.isFinite(seconds) || seconds < 0) return 'n/a';
  if (seconds < 60) return `${seconds.toFixed(1)}s`;
  const m = Math.floor(seconds / 60);
  const s = Math.round(seconds % 60);
  return `${m}m ${String(s).padStart(2, '0')}s`;
};

const codecOf = (encoder) => {
  if (encoder.includes('264')) return 'H.264';
  if (encoder.includes('265') || encoder.includes('hevc')) return 'H.265';
  if (encoder.includes('vp9')) return 'VP9';
  return 'AV1';
};

const seriesVar = (encoder) => `--series-${codecOf(encoder).toLowerCase().replace('.', '')}`;
const cssVar = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const seriesColor = (encoder) => cssVar(seriesVar(encoder)) || cssVar('--fg');

// Human names beside encoder IDs: "H.265 · NVIDIA NVENC" for hevc_nvenc.
const HW_NAMES = {
  nvenc: 'NVIDIA NVENC',
  qsv: 'Intel Quick Sync',
  amf: 'AMD AMF',
  videotoolbox: 'Apple VideoToolbox',
  vaapi: 'VA-API',
};
const SW_NAMES = {
  libx264: 'x264',
  libx265: 'x265',
  libsvtav1: 'SVT-AV1',
  'libaom-av1': 'libaom',
  librav1e: 'rav1e',
  'libvpx-vp9': 'libvpx',
};
const encoderEngine = (encoder) => HW_NAMES[encoder.split('_').pop()] || SW_NAMES[encoder] || encoder;
const encoderKind = (encoder) => (HW_NAMES[encoder.split('_').pop()] ? 'GPU' : 'CPU');
const encoderName = (encoder) => `${codecOf(encoder)} · ${encoderEngine(encoder)}`;

// "yuv420p10le" -> "4:2:0 10-bit"; unknown formats are shown as they are.
const chromaLabel = (pixFmt) => {
  const fmt = String(pixFmt ?? '');
  if (fmt === 'source') return 'source chroma and depth';
  if (fmt.startsWith('p010')) return '4:2:0 10-bit';
  if (fmt === 'nv12') return '4:2:0 8-bit';
  const sub = /4(20|22|44)/.exec(fmt);
  if (!sub) return fmt;
  const bits = /p(\d\d)/.exec(fmt)?.[1] || '8';
  return `4:${sub[1][0]}:${sub[1][1]} ${bits}-bit`;
};

const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;

// One loud button per state: the step the person is on carries the accent.
function setPrimary(id, on) {
  $(id).classList.toggle('primary', on);
}

function setStepState(id, text) {
  const el = $(id);
  el.textContent = text;
  el.hidden = !text;
}

const state = {
  depths: boot.depths || {},
  selectedDepth: 'scout',
  customBudget: false,
  matrix: null,
  matrixHideUnsupported: true,
  selectedLanes: new Set(['match-source']),
  selectedEncoders: new Set(),
  scenes: [],
  activeRunId: null,
  activeRunDir: null,
  result: null,
  benchRunning: false,
  selectedPackSlots: new Set(['max_quality', 'balanced', 'smallest', 'fastest']),
  library: { preset_directory: boot.preset_directory || '', user: [], starters: [] },
  archiveScan: null,
  archiveSelected: new Set(),
  archivePreflight: null,
  archiveRunning: false,
  cleanupInspection: null,
  cleanupPreview: null,
  cleanupSelected: new Set(),
  pendingDeletePreset: null,
  fsTargetCallback: null,
  fsParent: '',
  fsCurrent: '',
  charts: {},
  toastTimer: null,
  packSaved: false,
  floorPreview: null,
  hoverPack: null,
};

// Apply stored theme immediately.
const storedTheme = (() => {
  try {
    return localStorage.getItem('archivebench-theme');
  } catch {
    return null;
  }
})();
if (storedTheme === 'light') {
  document.documentElement.classList.add('light');
}
function syncThemeToggle() {
  const next = document.documentElement.classList.contains('light') ? 'Dark' : 'Light';
  $('theme-toggle').textContent = next;
  $('theme-toggle').setAttribute('aria-label', `Switch to ${next.toLowerCase()} theme`);
}
syncThemeToggle();

function showToast(message) {
  const el = $('toast');
  el.textContent = message;
  el.hidden = false;
  if (state.toastTimer) clearTimeout(state.toastTimer);
  state.toastTimer = setTimeout(() => {
    el.hidden = true;
  }, 4500);
}

function setStatus(message, isError = false) {
  const el = $('global-status');
  el.textContent = message;
  el.className = isError ? 'status-line danger-text' : 'status-line';
}

// Work of one screen reports there only; it may finish after the person moved on.
function setBenchStatus(message, isError = false) {
  if (!$('panel-bench').hidden) setStatus(message, isError);
}

async function apiGet(url) {
  const res = await fetch(url, { cache: 'no-store' });
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
  return data;
}

async function apiPost(url, body = {}) {
  const res = await fetch(url, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'X-ArchiveBench-Token': csrfToken,
    },
    body: JSON.stringify(body),
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
  return data;
}

// Accessible WAI-ARIA tabs with roving tabindex & Arrow/Home/End keys. The router in
// web/projects/ owns the address; it calls showTab() for the tab that belongs to it.
const tabs = ['projects', 'bench', 'library'];
function activateTab(name, focusTab = false) {
  projects.tab(name);
  if (focusTab) $(`tab-${name}`).focus();
}
function showTab(name) {
  if ($(`tab-${name}`).getAttribute('aria-selected') !== 'true') {
    // A new workspace starts at its top, without the previous one's status line.
    window.scrollTo(0, 0);
    setStatus('');
  }
  for (const id of tabs) {
    const selected = id === name;
    const tab = $(`tab-${id}`);
    tab.setAttribute('aria-selected', String(selected));
    tab.tabIndex = selected ? 0 : -1;
    $(`panel-${id}`).hidden = !selected;
  }
  if (name === 'library') {
    refreshLibrary().catch((err) => setStatus(err.message, true));
  }
  if (name === 'bench' && state.result) {
    renderLiveCharts();
  }
}

for (let i = 0; i < tabs.length; i += 1) {
  const id = tabs[i];
  const tab = $(`tab-${id}`);
  tab.addEventListener('click', () => activateTab(id));
  tab.addEventListener('keydown', (event) => {
    let next = i;
    if (event.key === 'ArrowRight') next = (i + 1) % tabs.length;
    else if (event.key === 'ArrowLeft') next = (i - 1 + tabs.length) % tabs.length;
    else if (event.key === 'Home') next = 0;
    else if (event.key === 'End') next = tabs.length - 1;
    else return;
    event.preventDefault();
    activateTab(tabs[next], true);
  });
}

const jobPath = (output) => `${output}.job.json`;

// The archive screen for one step of a project. It opens the project's own folders, so that
// nobody types a path twice. "clips" has no project: there the person picks clips from a list.
function showArchive(step, shown) {
  if (step !== archiveView.step) setStatus('');
  $('panel-archive').hidden = !step;
  archiveView.step = step;
  if (!step) return;
  $('panel-archive').dataset.step = step;
  const cleanup = step === 'check' || step === 'free';
  $('archive-subpanel').hidden = cleanup;
  $('cleanup-subpanel').hidden = !cleanup;
  $('archive-wait').hidden = true;
  if (step === 'clips') {
    if (project.active()) project.close();
    clearPreflight();
    return;
  }
  archiveView.project = shown;
  if (cleanup) showCleanup(shown);
  else if (step === 'choose') showChoices(shown);
  else showJob(shown);
}
const archiveView = { step: null, project: null };

function showChoices(shown) {
  if (project.source() === shown.source) return;
  $('archive-source-input').value = shown.source;
  // A folder that already holds an archive takes no second job.
  const output = shown.files === undefined ? shown.output : `${shown.output} 2`;
  project.open(shown.source, output || '').catch((err) => showToast(err.message));
}

const stateLoaded = Promise.withResolvers();
async function showJob(shown) {
  const card = $('archive-preflight-card');
  const wait = $('archive-wait');
  // After a reload the server first tells whether a job is running.
  await stateLoaded.promise;
  if (archiveView.step !== 'archive' || archiveView.project.id !== shown.id) return;
  const mine = state.archivePreflight?.job_path === jobPath(shown.output);
  $('archive-stale').hidden = !(mine && project.unsaved() && project.source() === shown.source);
  // A finished archive has nothing left to run; its result stays until the person moves on.
  const finished = shown.files !== undefined && !shown.counts.unfinished && !shown.counts.failed;
  card.hidden = !mine || (finished && $('archive-progress').hidden);
  if (mine) return;
  if (state.archiveRunning) {
    card.hidden = state.runningJob !== jobPath(shown.output);
    wait.hidden = !card.hidden;
    wait.textContent = 'Another project is being archived. This one can start when it is done.';
    return;
  }
  if (finished) return;
  wait.hidden = false;
  wait.textContent = 'Checking the saved job. This tests one frame of each clip…';
  try {
    const plan = await apiPost('/api/project/job', { id: shown.id });
    if (archiveView.step !== 'archive' || archiveView.project.id !== shown.id) return;
    showPreflight(plan);
    $('archive-stale').hidden = !(project.unsaved() && project.source() === shown.source);
    wait.hidden = true;
  } catch (err) {
    if (archiveView.project.id === shown.id) wait.textContent = `The saved job cannot run now: ${err.message}`;
  }
}

function showCleanup(shown) {
  if (state.cleanupRoot === shown.output) return;
  state.cleanupRoot = shown.output;
  state.cleanupInspection = null;
  state.cleanupPreview = null;
  state.cleanupSelected = new Set();
  $('cleanup-state-box').innerHTML = '';
  $('cleanup-accept-card').hidden = true;
  $('cleanup-preview-card').hidden = true;
  syncCleanup();
}

const projects = mountProjects($('app-root'), {
  apiGet,
  apiPost,
  browse: openFsDialog,
  toast: showToast,
  clip: openClip,
  showTab,
  showArchive,
});

async function openClip(path) {
  await projects.clips();
  $('archive-source-input').value = path;
  scanArchive(true);
}

$('theme-toggle').addEventListener('click', () => {
  const light = document.documentElement.classList.toggle('light');
  try {
    localStorage.setItem('archivebench-theme', light ? 'light' : 'dark');
  } catch {
    // Ignore storage quota errors in private browsing.
  }
  syncThemeToggle();
  if (state.result) renderLiveCharts();
});

// Folder / file picker dialog.
async function openFsDialog(onSelect, initialPath = '') {
  state.fsTargetCallback = onSelect;
  await loadFs(initialPath);
  $('fs-dialog').showModal();
}

async function loadFs(path = '') {
  try {
    const data = await apiGet(`/api/fs?path=${encodeURIComponent(path)}`);
    state.fsCurrent = data.path;
    state.fsParent = data.parent;
    $('fs-current-path').textContent = data.path || 'Available drives';
    $('fs-up-btn').disabled = !data.path;
    $('fs-select-current-btn').disabled = !data.path;
    const list = $('fs-list');
    if (!data.entries.length) {
      list.innerHTML = '<p class="note" style="padding:16px 0">No folders or video clips here.</p>';
      return;
    }
    list.innerHTML = data.entries
      .map((entry, idx) => {
        const meta = entry.type === 'file' ? `<span class="note tabular">${esc(fmtBytes(entry.size_bytes))}</span>` : '<span class="note">Folder</span>';
        return `<div class="fs-item">
          <button type="button" class="linkish" data-fs-idx="${idx}">${entry.type === 'dir' ? '▸ ' : ''}${esc(entry.name)}</button>
          <div class="row">${meta}${
          entry.type === 'file'
            ? `<button type="button" class="small" data-fs-pick="${idx}">Select</button>`
            : ''
        }</div>
        </div>`;
      })
      .join('');
    list.querySelectorAll('[data-fs-idx]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const entry = data.entries[Number(btn.dataset.fsIdx)];
        if (entry.type === 'dir') loadFs(entry.path);
        else {
          $('fs-dialog').close();
          state.fsTargetCallback?.(entry.path);
        }
      });
    });
    list.querySelectorAll('[data-fs-pick]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const entry = data.entries[Number(btn.dataset.fsPick)];
        $('fs-dialog').close();
        state.fsTargetCallback?.(entry.path);
      });
    });
  } catch (err) {
    setStatus(err.message, true);
  }
}

$('fs-close-btn').addEventListener('click', () => $('fs-dialog').close());
$('fs-up-btn').addEventListener('click', () => loadFs(state.fsParent));
$('fs-select-current-btn').addEventListener('click', () => {
  if (state.fsCurrent) {
    $('fs-dialog').close();
    state.fsTargetCallback?.(state.fsCurrent);
  }
});

// Depth selector: four steps of rising cost, drawn as a filling meter.
function renderDepthGrid() {
  const descriptions = {
    scout: 'A fast first look. Two anchor encodes per encoder on one scene.',
    quick: 'Adds a fitted quality curve, so each goal gets a closer setting.',
    standard: 'Adds fast and compact effort levels, on up to three scenes.',
    thorough: 'Full VMAF and SSIM, checked on fresh footage it has not seen.',
  };
  const order = ['scout', 'quick', 'standard', 'thorough'];
  $('depth-grid').innerHTML = order
    .map((key, idx) => {
      const cfg = state.depths[key] || { label: key, budget_minutes: 5 };
      const meter = order.map((_, i) => `<i class="${i <= idx ? 'on' : ''}"></i>`).join('');
      return `<button type="button" class="depth-card" data-depth="${esc(key)}" aria-pressed="${state.selectedDepth === key}">
        <span class="depth-meter" aria-hidden="true">${meter}</span>
        <span class="depth-title">${esc(cfg.label)} <span>${esc(cfg.budget_minutes)} min default</span></span>
        <span class="depth-desc">${esc(descriptions[key] || '')}</span>
      </button>`;
    })
    .join('');
  $('depth-grid').querySelectorAll('[data-depth]').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.selectedDepth = btn.dataset.depth;
      const cfg = state.depths[state.selectedDepth];
      if (cfg && !state.customBudget) $('bench-budget').value = String(cfg.budget_minutes);
      renderDepthGrid();
      syncBench();
    });
  });
}

function selectedGoalPreset() {
  return $('bench-goal').value && [...state.library.user, ...state.library.starters]
    .find(p => p.id === $('goal-preset').value);
}

function syncGoal() {
  const goal = $('bench-goal').value;
  const preset = selectedGoalPreset();
  $('goal-options').hidden = $('goal-preset-field').hidden = !goal;
  $('goal-search').hidden = !['smallest', 'fastest'].includes(goal);
  $('goal-threshold').hidden = $('goal-search').hidden || !$('goal-bayesian').checked;
  $('goal-preset').required = goal === 'check';
  $('goal-preset').options[0].text = goal === 'check' ? 'Choose a preset' : 'Use selected encoders and format';
  $('matrix-choices').hidden = $('matrix-help').hidden = Boolean(preset);
  $('depth-grid').hidden = $('depth-help').hidden = $('scoring-field').hidden = Boolean(goal);
  $('goal-policy').textContent = preset
    ? `Uses ${preset.encoder} · ${preset.effort} · Q${preset.quality} · ${preset.resolution} resolution. ${preset.pixel_format === 'source' ? 'Keeps source chroma and depth.' : `Converts to ${chromaLabel(preset.pixel_format)} (${preset.pixel_format}).`} Your saved preset stays unchanged.`
    : goal === 'check' ? 'Choose a preset to see its exact settings.' : 'Choose one format and the encoders to test below.';
  if (!state.customBudget) $('bench-budget').value = state.depths[goal ? 'thorough' : state.selectedDepth].budget_minutes;
  syncBench();
}

$('bench-goal').addEventListener('change', syncGoal);
$('goal-bayesian').addEventListener('change', syncGoal);
$('goal-preset').addEventListener('change', syncGoal);
$('goal-size').addEventListener('input', event => {
  const size = event.target;
  size.setCustomValidity(size.value && size.valueAsNumber <= 0 ? 'Enter a positive size limit.' : '');
});

function readOnlyRun() {
  return state.benchRunning || state.result?.status === 'running' || Boolean(state.result?.bench_notice);
}

// Which button is loud, and the quiet one-line summary each finished step settles into.
function syncBench() {
  const ready = Boolean(state.matrix);
  const first = state.result?.preset_pack?.slots?.[0];
  const readOnly = readOnlyRun();
  const hasPack = !readOnly && Boolean(first && (!state.result.config?.goal || first.evidence_status === 'validated'));
  for (const id of ['open-calibrate-btn', 'quality-floor-apply-btn', 'quality-floor-reset-btn', 'refine-btn']) {
    $(id).disabled = readOnly;
  }
  $('save-pack-btn').disabled = !hasPack;
  syncUpgrades();
  setPrimary('bench-load-btn', !ready && !hasPack);
  setPrimary('bench-start-btn', ready && !hasPack);
  setPrimary('save-pack-btn', hasPack && !state.packSaved);
  $('pack-open-library-btn').hidden = !state.packSaved;

  const scenes = state.scenes.filter((sc) => sc.enabled).length;
  const preset = selectedGoalPreset();
  const lanes = state.matrix ? state.matrix.lanes.filter((l) => state.selectedLanes.has(l.id)).length : 0;
  const encoders = state.selectedEncoders.size;
  setStepState(
    'bench-state-footage',
    ready ? `✓ ${plural(state.matrix.clips.length, 'clip')} · ${scenes} of ${plural(state.scenes.length, 'scene')} ticked` : '',
  );
  setStepState('bench-state-matrix', preset ? preset.name : ready ? `✓ ${plural(lanes, 'lane')} × ${plural(encoders, 'encoder')}` : '');
  const depth = state.depths[state.selectedDepth]?.label || state.selectedDepth;
  $('bench-plan-note').textContent = ready
    ? `Will run ${plural(scenes, 'scene')} × ${plural(lanes, 'lane')} × ${plural(encoders, 'encoder')} at ${depth} depth, with a ${$('bench-budget').value} min budget.`
    : 'Inspect footage first; the benchmark needs at least one scene, lane and encoder.';
  if ($('bench-goal').value) {
    $('bench-plan-note').textContent = `Thorough checks score every frame and reserve fresh footage when available. ${plural(scenes, 'scene')} selected. The ${$('bench-budget').value} min budget may leave checks unfinished.`;
  }
  $('matrix-container').querySelectorAll('td[data-cell-lane]').forEach((td) => {
    td.classList.toggle(
      'will-run',
      td.dataset.cellStatus !== 'unsupported' &&
        state.selectedLanes.has(td.dataset.cellLane) &&
        state.selectedEncoders.has(td.dataset.cellEnc),
    );
  });
  const optIn = $('matrix-422-optin');
  optIn.checked = state.selectedLanes.has('420-10-original');
}

// Workspace 1: Find Presets.
function parsePaths(raw) {
  return raw
    .split(/\r?\n/)
    .map((line) => line.trim().replace(/^"(.*)"$/, '$1'))
    .filter(Boolean);
}

// A different clip needs its own matrix and scenes. A late reply for the
// previous selection must never put those samples back into a new benchmark.
let footagePath = '', inspection = 0, sceneRequest = 0;
function syncFootagePath() {
  const path = $('bench-path-input').value.trim();
  if (footagePath === path) return;
  footagePath = path;
  inspection++;
  sceneRequest++;
  if (!state.matrix) return;
  state.matrix = null;
  state.scenes = [];
  state.selectedEncoders.clear();
  state.selectedLanes = new Set(['match-source']);
  $('matrix-container').replaceChildren();
  for (const id of ['matrix-422-banner', 'matrix-toolbar', 'matrix-advisories']) $(id).hidden = true;
  renderClipsSummary();
  renderScenes();
}
$('bench-path-input').addEventListener('input', syncFootagePath);

async function inspectFootage(probe = false) {
  syncFootagePath();
  const request = ++inspection;
  const paths = parsePaths($('bench-path-input').value);
  if (!paths.length) {
    showToast('Choose a clip or folder first.');
    return;
  }
  setStatus(probe ? 'Running bounded synthetic encode probes…' : 'Inspecting footage and hardware matrix…');
  try {
    const matrix = await apiPost('/api/matrix', { paths, probe });
    if (request !== inspection) return;
    state.matrix = matrix;
    if (!state.selectedEncoders.size) {
      for (const enc of matrix.default_encoders) state.selectedEncoders.add(enc);
    }
    renderMatrix();
    renderClipsSummary();
    setBenchStatus(`Inspected ${plural(matrix.clips.length, 'clip')}.`);
    if (!state.scenes.length) {
      await loadSuggestedScenes();
    }
  } catch (err) {
    if (request !== inspection) return;
    setStatus(err.message, true);
    showToast(err.message);
  }
}

async function loadSuggestedScenes() {
  syncFootagePath();
  const paths = parsePaths($('bench-path-input').value);
  if (!paths.length || !state.matrix) return;
  const request = ++sceneRequest;
  const count = Number($('bench-scene-count').value);
  setBenchStatus('Suggesting distinct sample scenes…');
  try {
    const data = await apiPost('/api/scenes', { paths, count, sample_seconds: 5.0,
      reserve_validation: Boolean($('bench-goal').value) });
    if (request !== sceneRequest) return;
    state.scenes = data.scenes.map((scene, idx) => ({
      ...scene,
      enabled: idx === 0,
    }));
    renderScenes();
    setBenchStatus(`Suggested ${plural(state.scenes.length, 'scene')}. Tick the ones to include.`);
  } catch (err) {
    if (request !== sceneRequest) return;
    setStatus(err.message, true);
  }
}

function renderClipsSummary() {
  const box = $('bench-clips-summary');
  const clips = state.matrix?.clips || [];
  box.hidden = !clips.length;
  if (!clips.length) return;
  const shown = clips.slice(0, 6);
  box.innerHTML = `<div class="clip-list">${shown
    .map(
      (c) => `<div class="clip-row">
        <strong class="grow">${esc(c.name)}</strong>
        <span class="tabular">${esc(c.width)}×${esc(c.height)}</span>
        <span class="tabular">${esc(fmtDur(c.duration))}</span>
        <span class="chip">${esc(String(c.codec).toUpperCase())}</span>
        <span class="chip ${c.is_422 ? 'warn' : ''}">${esc(chromaLabel(c.pix_fmt))}</span>
      </div>`,
    )
    .join('')}</div>${
    clips.length > shown.length ? `<p class="note" style="margin-top:8px">and ${clips.length - shown.length} more clips</p>` : ''
  }`;
}

function renderScenes() {
  const grid = $('bench-scenes');
  $('bench-scenes-block').hidden = !state.scenes.length;
  const first = state.scenes[0];
  const gaps = [['untested_groups', 'group'], ['untested_sources', 'source']]
    .filter(([key]) => Number.isInteger(first?.[key])).map(([key, noun]) => plural(first[key], noun));
  const unmet = first?.darkest && !first.darkest.scene ? [`Darkest section: ${first.darkest.reason}`] : [];
  $('scene-coverage').hidden = !gaps.length && !unmet.length;
  $('scene-coverage').textContent = [...(gaps.length ? ['Outside these suggestions', ...gaps] : []), ...unmet].join(' · ');
  grid.innerHTML = state.scenes
    .map(
      (scene, idx) => `<article class="scene-card ${scene.enabled ? 'selected' : ''}">
        ${
          scene.thumbnail
            ? `<img class="scene-thumb" src="${esc(scene.thumbnail)}" alt="Frame from ${esc(scene.label)}">`
            : '<div class="scene-thumb none">No preview</div>'
        }
        <div class="scene-body">
          <label class="check scene-pick">
            <span><input type="checkbox" data-scene-enable="${idx}" ${scene.enabled ? 'checked' : ''}>Include</span>
            <span class="chip">${esc(scene.role)}</span>
          </label>
          <p class="note scene-file">${esc(String(scene.path).split(/[\\/]/).pop())}</p>
          ${scene.reason ? `<p class="note">${esc(scene.reason)}</p>` : ''}
          <div class="scene-inputs">
            <label class="field">Start (s)
              <input type="number" min="0" step="0.1" data-scene-start="${idx}" value="${esc(scene.start)}">
            </label>
            <label class="field">Length (s)
              <input type="number" min="0.2" max="60" step="0.1" data-scene-len="${idx}" value="${esc(scene.seconds)}">
            </label>
          </div>
        </div>
      </article>`,
    )
    .join('');

  grid.querySelectorAll('[data-scene-enable]').forEach((input) => {
    input.addEventListener('change', () => {
      state.scenes[Number(input.dataset.sceneEnable)].enabled = input.checked;
      input.closest('.scene-card').classList.toggle('selected', input.checked);
      syncBench();
    });
  });
  grid.querySelectorAll('[data-scene-start]').forEach((input) => {
    input.addEventListener('change', () => {
      state.scenes[Number(input.dataset.sceneStart)].start = Math.max(0, Number(input.value) || 0);
    });
  });
  grid.querySelectorAll('[data-scene-len]').forEach((input) => {
    input.addEventListener('change', () => {
      state.scenes[Number(input.dataset.sceneLen)].seconds = Math.max(0.2, Math.min(60, Number(input.value) || 5));
    });
  });
  syncBench();
}

const CELL_STATUS = {
  verified: ['✓', 'Verified'],
  candidate: ['○', 'Candidate'],
  unsupported: ['–', 'Unsupported'],
  unknown: ['?', 'Needs probe'],
};

function renderMatrix() {
  const m = state.matrix;
  if (!m) return;
  $('matrix-422-banner').hidden = !m.has_422;
  $('matrix-toolbar').hidden = false;

  // GPU columns first, then CPU, each under its own group heading.
  const allEncoders = [...m.encoders].sort((a, b) => Number(b.hardware) - Number(a.hardware));
  const cellMap = new Map(m.cells.map((c) => [`${c.lane}::${c.encoder}`, c]));
  const encoders = state.matrixHideUnsupported
    ? allEncoders.filter((enc) => {
        if (state.selectedEncoders.has(enc.encoder)) return true;
        return m.lanes.some((lane) => {
          const st = cellMap.get(`${lane.id}::${enc.encoder}`)?.status;
          return st === 'verified' || st === 'candidate';
        });
      })
    : allEncoders;
  const hiddenCount = allEncoders.length - encoders.length;
  const filterBtn = $('matrix-filter-btn');
  filterBtn.setAttribute('aria-pressed', String(state.matrixHideUnsupported));
  filterBtn.textContent = state.matrixHideUnsupported
    ? `Show all ${allEncoders.length} encoders${hiddenCount > 0 ? ` (${hiddenCount} hidden)` : ''}`
    : 'Show compatible encoders only';

  const gpuCount = encoders.filter((enc) => enc.hardware).length;
  const cpuCount = encoders.length - gpuCount;
  const groupStart = (idx) => (gpuCount && idx === gpuCount ? 'group-start' : '');

  $('matrix-container').innerHTML = `<div class="table-wrap">
    <table class="matrix-table">
      <thead>
        <tr>
          <th class="lane-col" scope="col" rowspan="2">Format lane</th>
          ${gpuCount ? `<th class="group-head" scope="colgroup" colspan="${gpuCount}"><span class="group-label">GPU · hardware encoders</span></th>` : ''}
          ${cpuCount ? `<th class="group-head ${groupStart(gpuCount)}" scope="colgroup" colspan="${cpuCount}"><span class="group-label">CPU · software encoders</span></th>` : ''}
        </tr>
        <tr>
          ${encoders
            .map(
              (enc, idx) => `<th scope="col" class="${groupStart(idx)}">
                <label class="enc-head">
                  <input type="checkbox" data-enc-toggle="${esc(enc.encoder)}" ${state.selectedEncoders.has(enc.encoder) ? 'checked' : ''}>
                  <span>${esc(encoderName(enc.encoder))}<code class="enc-id">${esc(enc.encoder)}</code></span>
                </label>
              </th>`,
            )
            .join('')}
        </tr>
      </thead>
      <tbody>
        ${m.lanes
          .map(
            (lane) => `<tr>
              <th class="lane-col" scope="row">
                <label class="check">
                  <input type="checkbox" data-lane-toggle="${esc(lane.id)}" ${state.selectedLanes.has(lane.id) ? 'checked' : ''}>
                  <span>
                    <span class="lane-name">${esc(lane.label)}${lane.recommended_opt_in ? ' <span class="chip warn">Opt-in</span>' : ''}</span>
                    <span class="lane-note">${esc(lane.note)}</span>
                  </span>
                </label>
              </th>
              ${encoders
                .map((enc, idx) => {
                  const cell = cellMap.get(`${lane.id}::${enc.encoder}`);
                  const status = CELL_STATUS[cell?.status] ? cell.status : 'unknown';
                  const [glyph, label] = CELL_STATUS[status];
                  return `<td class="${groupStart(idx)}" data-cell-lane="${esc(lane.id)}" data-cell-enc="${esc(enc.encoder)}" data-cell-status="${status}" title="${esc(cell?.reason || '')}"><span class="st ${status}"><b aria-hidden="true">${glyph}</b>${label}</span></td>`;
                })
                .join('')}
            </tr>`,
          )
          .join('')}
      </tbody>
    </table>
  </div>
  <p class="note" style="margin-top:16px">Tinted cells are what the benchmark will run; unsupported pairs are skipped. Candidate means the driver tables say it should work; a quick probe turns it into Verified or Unsupported.</p>`;

  $('matrix-container').querySelectorAll('[data-lane-toggle]').forEach((input) => {
    input.addEventListener('change', () => {
      if (input.checked) state.selectedLanes.add(input.dataset.laneToggle);
      else state.selectedLanes.delete(input.dataset.laneToggle);
      syncBench();
    });
  });
  $('matrix-container').querySelectorAll('[data-enc-toggle]').forEach((input) => {
    input.addEventListener('change', () => {
      if (input.checked) state.selectedEncoders.add(input.dataset.encToggle);
      else state.selectedEncoders.delete(input.dataset.encToggle);
      syncBench();
    });
  });
  renderAdvisories('matrix-advisories', m.advisories || [], 'Things to know before encoding');
  syncBench();
}

function renderAdvisories(panelId, items, heading) {
  const panel = $(panelId);
  const summary = $(`${panelId}-summary`);
  const list = $(`${panelId}-list`);
  if (!panel || !summary || !list) return;
  if (!items.length) {
    panel.hidden = true;
    panel.open = false;
    list.innerHTML = '';
    return;
  }
  const warns = items.filter((a) => a.severity === 'warning').length;
  summary.textContent = `${heading} (${items.length}${warns ? ` · ${plural(warns, 'warning')}` : ''})`;
  list.innerHTML = items
    .map(
      (a) => `<div class="advisory-item">
        <div class="advisory-head">
          <span class="chip ${a.severity === 'warning' ? 'warn' : 'info'}">${a.severity === 'warning' ? '! Warning' : 'Note'}</span>
          <strong>${esc(a.title)}</strong>
        </div>
        <p>${esc(a.message)}</p>
        <p class="note">${esc(a.action)}</p>
      </div>`,
    )
    .join('');
  panel.open = warns > 0;
  panel.hidden = false;
}

// The 4:2:2 callout carries its own opt-in, mirrored onto the lane row.
$('matrix-422-optin').addEventListener('change', (event) => {
  const lane = '420-10-original';
  if (event.target.checked) state.selectedLanes.add(lane);
  else state.selectedLanes.delete(lane);
  const rowBox = $('matrix-container').querySelector(`[data-lane-toggle="${lane}"]`);
  if (rowBox) rowBox.checked = event.target.checked;
  syncBench();
});

$('bench-browse-btn').addEventListener('click', () =>
  openFsDialog((picked) => {
    $('bench-path-input').value = picked;
    inspectFootage(false);
  }),
);
$('bench-native-btn').addEventListener('click', async () => {
  try {
    const res = await apiPost('/api/pick-dialog', { mode: 'files' });
    if (!res.supported) {
      showToast('Native picker unavailable; use Browse files / folders.');
      return;
    }
    if (res.paths?.length) {
      $('bench-path-input').value = res.paths[0];
      inspectFootage(false);
    }
  } catch (err) {
    showToast(err.message);
  }
});
$('bench-load-btn').addEventListener('click', () => inspectFootage(false));
$('matrix-filter-btn').addEventListener('click', () => {
  state.matrixHideUnsupported = !state.matrixHideUnsupported;
  renderMatrix();
});
$('matrix-probe-btn').addEventListener('click', () => inspectFootage(true));
$('bench-suggest-btn').addEventListener('click', () => loadSuggestedScenes());

function selectedVariantsPayload() {
  const lanes = state.matrix?.lanes || [];
  return lanes
    .filter((l) => state.selectedLanes.has(l.id))
    .map(({ id, label, pixel_format, resolution }) => ({ id, label, pixel_format, resolution }));
}

function selectedSamplesPayload() {
  return state.scenes
    .filter((s) => s.enabled)
    .map(({ path, label, start, seconds, group, reason, selection_method, untested_groups, untested_sources }) =>
      ({ path, label, start, seconds, group, reason, selection_method, untested_groups, untested_sources }));
}

$('bench-budget').addEventListener('input', () => {
  state.customBudget = true;
  syncBench();
});

function upgradeBudget(depth) {
  return state.customBudget ? $('bench-budget').valueAsNumber : state.depths[depth].budget_minutes;
}

let pendingReviews = 0;

function syncUpgrades() {
  if (!state.result) return;
  const resume = state.result.resume_checkpoint && !state.benchRunning && !pendingReviews;
  $('bench-resume').hidden = !resume;
  if (resume) {
    const {depth, budget_minutes} = state.result.config;
    const frozen = state.result.discovery?.frozen
      ? ' The choice is frozen. Resume only verifies that choice. Start a new run to try other settings.'
      : '';
    $('bench-resume-note').textContent = `New allowance of ${budget_minutes} min at ${state.depths[depth].label} depth. Uses the same folder and saved settings.${frozen}`;
  }
  const current = DEPTH_ORDER.indexOf(state.result.config?.depth || 'quick');
  const checks = {quick: 'target estimates', standard: 'effort checks on saved scenes', thorough: 'fresh footage checks'};
  for (const key of DEPTH_ORDER.slice(1)) {
    const btn = $(`upgrade-${key}-btn`);
    btn.hidden = DEPTH_ORDER.indexOf(key) <= current;
    btn.disabled = state.benchRunning || (state.customBudget && !$('bench-budget').checkValidity());
    btn.textContent = `${state.depths[key].label} · ${checks[key]} · ${upgradeBudget(key) || '—'} min`;
  }
  $('upgrade-note').textContent = current >= DEPTH_ORDER.length - 1
    ? 'This run is already at the deepest level.'
    : 'Each level includes earlier checks and reuses matching encodes. Saved scenes, formats and encoders stay selected. The time shown is a new budget. Edit Time budget to change it. Some checks may remain unfinished.';
}

function startBenchmark(depthOverride = null, upgrade = false) {
  const goal = upgrade ? '' : $('bench-goal').value;
  const preset = selectedGoalPreset();
  const depth = depthOverride || (goal ? 'thorough' : state.selectedDepth);
  if ((!upgrade || state.customBudget) && !$('bench-budget').reportValidity()) return;
  const body = {depth, budget_minutes: upgrade ? upgradeBudget(depth) : $('bench-budget').valueAsNumber};
  if (upgrade) {
    body.run_dir = state.activeRunDir;
  } else {
    syncFootagePath();
    if (goal) {
      if (!['goal-preset', 'goal-floor', 'goal-size'].every(id => $(id).reportValidity())) return;
      body.goal = goal;
      if (!$('goal-threshold').hidden) {
        if (!$('goal-gain').reportValidity()) return;
        body.search = 'bayesian';
        body.min_improvement_pct = $('goal-gain').valueAsNumber;
      }
      body.quality_floor = $('goal-floor').valueAsNumber;
      body.purpose = $('goal-purpose').value || undefined;
      body.max_gib_hour = $('goal-size').value ? $('goal-size').valueAsNumber : undefined;
      body.preset_id = preset?.id;
    }
    body.variants = preset ? [] : selectedVariantsPayload();
    body.samples = selectedSamplesPayload();
    if (goal && !preset && (body.variants.length !== 1 || !state.selectedEncoders.size)) {
      showToast('Select one format and at least one encoder.');
      return;
    }
    if ((!preset && !body.variants.length) || !body.samples.length) {
      showToast('Select at least one scene and one format lane first.');
      return;
    }
    body.scoring = goal ? 'vmaf' : $('bench-scoring')?.value || 'auto';
    if (!preset && state.selectedEncoders.size) body.encoders = [...state.selectedEncoders];
  }
  return launchBenchmark(upgrade ? 'upgrade' : 'start', body);
}

// Either the start event or the POST reply can arrive first. Only the latter has the full plan.
function benchmarkStarted({run_id, run_dir}, config) {
  const sameRun = run_id === state.activeRunId;
  const alreadyRunning = sameRun && state.benchRunning && $('bench-start-btn').disabled;
  state.activeRunId = run_id;
  state.activeRunDir = run_dir;
  state.benchRunning = true;
  state.packSaved = false;
  if (!sameRun || !state.result) {
    state.result = {status:'running', config, trials:[]};
    state.selectedPackSlots = new Set(['max_quality', 'balanced', 'smallest', 'fastest']);
    $('bench-results-section').hidden = true;
    $('review-dialog').close();
    $('calibrate-dialog').close();
  } else {
    state.result = {...state.result, config:{...state.result.config, ...config},
      status:'running', bench_notice:null, resume_checkpoint:null};
    if (!$('bench-results-section').hidden) renderResults();
    if (alreadyRunning) return;
  }
  syncBench();
  $('bench-start-btn').disabled = true;
  $('bench-stop-btn').hidden = false;
  $('bench-progress').hidden = false;
  $('bench-progress-stage').textContent = `Running ${config.depth} benchmark…`;
  $('bench-progress-meta').textContent = '';
  if (!$('panel-bench').hidden) {
    setStatus(`Benchmark (${config.depth}) started with a ${config.budget_minutes} min budget.`);
  }
}

async function launchBenchmark(action, body, {depth, budget_minutes} = body) {
  const ticket = beginBenchAction();
  $('bench-resume-btn').disabled = true;
  try {
    const data = await apiPost(`/api/bench/${action}`, body);
    // The worker may already have sent its terminal event before the POST reply arrives.
    if (ticket !== benchAction) return;
    benchmarkStarted(data, action === 'start' ? body : {depth, budget_minutes});
    if (action === 'resume' && !$('panel-bench').hidden) $('bench-stop-btn').focus();
  } catch (err) {
    if (ticket !== benchAction) return;
    setBenchStatus(err.message, true);
    showToast(err.message);
    await refreshRun(state.activeRunId, ticket);
  } finally {
    $('bench-resume-btn').disabled = false;
  }
}

$('bench-start-btn').addEventListener('click', () => startBenchmark(null, false));
$('bench-resume-btn').addEventListener('click', () => {
  const checkpoint = state.result?.resume_checkpoint;
  if (checkpoint && !state.benchRunning && !pendingReviews) {
    launchBenchmark('resume', {run_id: state.activeRunId, checkpoint}, state.result.config);
  }
});
$('bench-stop-btn').addEventListener('click', async () => {
  try {
    await apiPost('/api/bench/stop');
    showToast('Stop requested; finishing current encode cleanly.');
  } catch (err) {
    showToast(err.message);
  }
});
$('upgrade-quick-btn').addEventListener('click', () => startBenchmark('quick', true));
$('upgrade-standard-btn').addEventListener('click', () => startBenchmark('standard', true));
$('upgrade-thorough-btn').addEventListener('click', () => startBenchmark('thorough', true));

function renderLiveCharts() {
  const result = state.result;
  if (result?.config?.goal) return;
  const rows = (result?.trials || []).filter((t) => (t.stage || 'tuning') === 'tuning').map((t) => ({
    ...t,
    mib: t.bytes / 1024 ** 2,
  }));
  $('bench-plots').hidden = !rows.length;
  if (!rows.length) return;
  const theme = {
    foreground: cssVar('--fg'),
    background: cssVar('--bg'),
    muted: cssVar('--muted'),
    grid: cssVar('--line'),
  };

  const floor = shownFloor();
  const groups = packGroups();
  const pickOf = new Map(groups.map((g) => [g.key, g]));
  const xMid = (Math.min(...rows.map((r) => r.mib)) + Math.max(...rows.map((r) => r.mib))) / 2;
  // One label per pack preset, on its weakest scene, so it matches the card's figure.
  // shortcut: labels of presets that sit close together can overlap, add collision handling if packs grow past four slots.
  const labelRows = groups
    .map((g) => {
      const mine = rows.filter((r) => configKey(r) === g.key && r.vmaf != null);
      const at = mine.sort((a, b) => a.vmaf - b.vmaf)[0];
      return at && { ...at, label: g.slots.map((slot) => slot.label.split(' ')[0]).join(' + ') };
    })
    .filter(Boolean);

  // Individual trial sizes and times are comparable only within one scene.
  const comparable = rows.every(r => r.sample === rows[0].sample)
    ? rows.filter(r => Number.isFinite(r.vmaf)) : [];

  // One legend for both plots: a swatch per codec, naming the encoders drawn in it.
  const byCodec = new Map();
  for (const enc of new Set(rows.map((r) => r.encoder))) {
    byCodec.set(codecOf(enc), [...(byCodec.get(codecOf(enc)) || []), enc]);
  }
  $('live-legend').innerHTML =
    [...byCodec]
      .map(
        ([codec, encs]) =>
          `<span><i style="--swatch:var(${seriesVar(encs[0])})"></i>${esc(codec)} <code>${esc(encs.join(', '))}</code></span>`,
      )
      .join('') +
    '<span><i class="ring"></i>In your pack</span>' +
    (comparable.length ? '<span><i class="line"></i>Best tradeoff line</span>' : '') +
    '<span><i class="line dashed"></i>Your quality floor</span><span><i class="faded"></i>Below your floor</span>';

  for (const [id, xKey, yKey, xLabel, yLabel] of [
    ['live-quality-chart', 'mib', 'vmaf', 'Size (MiB)', 'VMAF'],
    ['live-time-chart', 'mib', 'encode_seconds', 'Size (MiB)', 'Encode time (s)'],
  ]) {
    const frontier = pareto(
      comparable,
      yKey === 'vmaf' ? [[xKey, 1], [yKey, -1]] : [[xKey, 1], [yKey, 1]],
    ).sort((a, b) => a[xKey] - b[xKey]);
    const marks = [];
    if (yKey === 'vmaf') {
      marks.push(
        // Everything under the floor line sits in a darker band.
        createMark(() => ({
          id: 'below-floor',
          channels: {},
          render: ({ chart, scales }) => {
            const top = Math.max(chart.y, Math.min(chart.y + chart.height, scales.y.map(floor)));
            return {
              nodes: [
                {
                  kind: 'rect',
                  key: 'below-floor',
                  x: chart.x,
                  y: top,
                  width: chart.width,
                  height: chart.y + chart.height - top,
                  style: { fill: 'var(--fg)', fillOpacity: 0.06 },
                },
              ],
            };
          },
        })),
        ruleY([floor], { stroke: theme.foreground, strokeWidth: 1.5, strokeDasharray: '5 4' }),
      );
    }
    if (frontier.length > 1) {
      marks.push(lineY(frontier, { x: xKey, y: yKey, stroke: theme.muted, strokeWidth: 1.5 }));
    }
    const encs = [...new Set(rows.map((r) => r.encoder))];
    for (const enc of encs) {
      for (const below of [false, true]) {
        const part = rows.filter((r) => r.encoder === enc && (r.vmaf != null && r.vmaf < floor) === below);
        if (!part.length) continue;
        marks.push(
          dot(part, {
            x: xKey,
            y: yKey,
            r: 6,
            fill: seriesColor(enc),
            fillOpacity: below ? 0.35 : 1,
            stroke: theme.background,
            strokeWidth: 2,
          }),
        );
      }
    }
    // Rings mark every scene of a pack preset; the hovered card's ring is heavier.
    for (const hot of [false, true]) {
      const ringed = rows.filter((r) => pickOf.has(configKey(r)) && (configKey(r) === state.hoverPack) === hot);
      if (ringed.length) {
        marks.push(
          dot(ringed, { x: xKey, y: yKey, r: hot ? 12 : 10, fill: 'none', stroke: theme.foreground, strokeWidth: hot ? 3 : 1.5 }),
        );
      }
    }
    for (const anchor of ['start', 'end']) {
      const part = labelRows.filter((r) => (r.mib > xMid ? 'end' : 'start') === anchor && r[yKey] != null);
      if (part.length) {
        marks.push(
          // On the quality chart the tradeoff line climbs to the right, so labels sit off it: below-right or above-left.
          text(part, { x: xKey, y: yKey, text: 'label', anchor, dx: anchor === 'start' ? 15 : -15, dy: yKey !== 'vmaf' ? 0 : anchor === 'start' ? 13 : -13, fill: theme.foreground, fontSize: 12, fontWeight: 600 }),
        );
      }
    }
    if (yKey === 'vmaf') {
      marks.push(
        text([{ x: Math.max(...rows.map((r) => r.mib)), y: floor, label: `Your floor ${fmtNum(floor, 1)}` }], {
          x: 'x', y: 'y', text: 'label', anchor: 'end', dy: 11, fill: theme.foreground, fontSize: 12, fontWeight: 600,
        }),
      );
    }
    const def = defineChart({
      marks,
      theme,
      focus: 'nearest',
      maxFocusDistance: 24,
      tooltip: {
        use: tooltip,
        portal,
        anchor: 'point',
        placement: ['top', 'bottom'],
        offset: 18,
        content: (pts) => {
          const d = pts.find((pt) => pt.datum?.encoder)?.datum;
          if (!d) return { title: '', rows: [] };
          const pick = pickOf.get(configKey(d));
          return {
            title: `${pick ? `${pick.slots.map((slot) => slot.label).join(' + ')} · ` : ''}${encoderName(d.encoder)} · ${d.effort || 'balanced'} · Q${d.quality}`,
            color: seriesColor(d.encoder),
            rows: [
              { label: 'Lane', value: d.variant_label || d.variant },
              { label: 'VMAF', value: fmtNum(d.vmaf) },
              { label: 'Size', value: `${fmtNum(d.mib)} MiB` },
              { label: 'Encode', value: `${fmtNum(d.encode_seconds)} s` },
            ],
          };
        },
      },
      scales: {
        x: { scale: scaleLinear, nice: true, grid: true, axis: { label: xLabel } },
        y: { scale: scaleLinear, nice: true, grid: true, axis: { label: yLabel } },
      },
    });
    const chartOptions = {
      definition: def,
      height: 288,
      ariaLabel: `${yLabel} against ${xLabel} for ${plural(rows.length, 'measured trial')}. Select a point to refine it.`,
      // Pointing at a pack preset on the chart lights up its card.
      onFocusChange: (pt) => {
        const key = pt?.datum?.encoder ? configKey(pt.datum) : null;
        for (const card of $('pack-grid').querySelectorAll('.pack-card')) {
          card.classList.toggle('is-focus', card.dataset.packKey === key);
        }
      },
      onSelect: (pt) => {
        const d = pt?.datum;
        if (!d?.encoder) return;
        $('refine-variant').value = d.variant;
        $('refine-encoder').value = d.encoder;
        $('refine-effort').value = d.effort || 'balanced';
      },
    };
    const host = $(id);
    if (state.charts[id]) {
      state.charts[id].update(chartOptions);
    } else {
      state.charts[id] = mountChart(host, chartOptions);
    }
  }
}

const DEPTH_ORDER = ['scout', 'quick', 'standard', 'thorough'];
// TanStack Table owns sorting and the text filter; this file only draws the rows it returns.
const TRIAL_COLS = [
  ['encoder', 'Encoder', (t) => `${encoderName(t.encoder)} ${t.encoder}`],
  ['variant_label', 'Lane', (t) => t.variant_label || t.variant],
  ['sample', 'Scene', (t) => t.sample],
  ['effort', 'Effort', (t) => t.effort || 'balanced'],
  ['quality', 'Quality', (t) => t.quality, true],
  ['vmaf', 'VMAF', (t) => t.vmaf ?? undefined, true],
  ['ssim', 'SSIM', (t) => t.ssim ?? undefined, true],
  ['bytes', 'Size (MiB)', (t) => t.bytes / 1024 ** 2, true],
  ['encode_seconds', 'Encode (s)', (t) => t.encode_seconds, true],
];
const trialTable = constructTable({
  features: tableFeatures({
    coreReactivityFeature: storeReactivityBindings(),
    rowSortingFeature,
    columnFilteringFeature,
    globalFilteringFeature,
    sortedRowModel: createSortedRowModel(),
    filteredRowModel: createFilteredRowModel(),
    sortFns: { alphanumeric: sortFn_alphanumeric, text: sortFn_text },
    filterFns: { includesString: filterFn_includesString },
  }),
  columns: TRIAL_COLS.map(([id, header, accessorFn, numeric]) => ({
    id,
    header,
    accessorFn,
    sortUndefined: 'last',
    meta: { numeric: Boolean(numeric) },
  })),
  data: [],
  getRowId: (trial) => trial.id,
  globalFilterFn: 'includesString',
  // The filter box searches the words, not the numbers.
  getColumnCanGlobalFilter: (column) => !column.columnDef.meta.numeric,
});
let trialData = null;

function renderTrials() {
  const data = state.result?.trials || [];
  // Hand over a new array only when the trials changed, so the table reuses its sorted rows.
  if (data !== trialData) {
    trialData = data;
    trialTable.setOptions((old) => ({ ...old, data: [...data] }));
  }
  const rows = trialTable.getRowModel().rows;
  $('bench-trials-count').textContent =
    rows.length === data.length ? plural(data.length, 'trial') : `${rows.length} of ${plural(data.length, 'trial')}`;
  $('bench-trials-head').innerHTML =
    trialTable
      .getAllLeafColumns()
      .map((column) => {
        const sorted = column.getIsSorted();
        return `<th scope="col" class="${column.columnDef.meta.numeric ? 'num' : ''}" ${sorted ? `aria-sort="${sorted === 'asc' ? 'ascending' : 'descending'}"` : ''}><button type="button" class="sort-btn" data-sort="${column.id}">${column.columnDef.header}${sorted ? (sorted === 'asc' ? ' ▲' : ' ▼') : ''}</button></th>`;
      })
      .join('') + '<th scope="col" aria-label="Stills"></th>';
  $('bench-trials-body').innerHTML = rows.length
    ? rows
        .map(({ original: t }) => `<tr>
        <td><strong>${esc(encoderName(t.encoder))}</strong><code class="cell-id">${esc(t.encoder)}</code></td>
        <td>${esc(t.variant_label || t.variant)}</td>
        <td class="wrap">${esc(t.sample)}</td>
        <td>${esc(t.effort || 'balanced')}</td>
        <td class="num">${esc(t.quality)}</td>
        <td class="num">${esc(fmtNum(t.vmaf))}</td>
        <td class="num">${t.ssim != null ? esc(fmtNum(t.ssim, 4)) : '<span class="absent">—</span>'}</td>
        <td class="num">${esc(fmtNum(t.bytes / 1024 ** 2))}</td>
        <td class="num">${esc(fmtNum(t.encode_seconds))}</td>
        <td><div class="row" style="flex-wrap:nowrap;justify-content:flex-end">${
          t.cache_hit && t.cache_hit !== 'miss' ? '<span class="chip">Reused</span>' : ''
        }${t.vmaf != null ? `<button type="button" class="small" data-review-trial="${esc(t.id)}">Compare stills</button>` : '<span class="chip">XPSNR</span>'}</div></td>
      </tr>`)
        .join('')
    : `<tr><td colspan="${TRIAL_COLS.length + 1}"><div class="empty">No trial matches this filter.</div></td></tr>`;
  $('bench-trials-body').querySelectorAll('[data-review-trial]').forEach((btn) => {
    btn.disabled = readOnlyRun();
    btn.addEventListener('click', () => openReviewDialog(btn.dataset.reviewTrial));
  });
}

// Click sorts by one column; Shift+click adds a second sort.
$('bench-trials-head').addEventListener('click', (event) => {
  const key = event.target.closest('[data-sort]')?.dataset.sort;
  if (!key) return;
  trialTable.getColumn(key).toggleSorting(undefined, event.shiftKey);
  renderTrials();
  $('bench-trials-head').querySelector(`[data-sort="${key}"]`)?.focus();
});
$('bench-trials-filter').addEventListener('input', (event) => {
  trialTable.setGlobalFilter(event.target.value.trim());
  renderTrials();
});

// A pack preset is one measured setting; two goals can land on the same one.
const configKey = (o) => `${o.variant}|${o.encoder}|${o.effort || 'balanced'}|${o.quality}`;
const shownFloor = () => state.floorPreview ?? Number(state.result?.preset_pack?.quality_floor ?? 93);

function packGroups() {
  const groups = new Map();
  for (const slot of state.result?.preset_pack?.slots || []) {
    const key = configKey(slot);
    if (!groups.has(key)) groups.set(key, { key, slots: [] });
    groups.get(key).slots.push(slot);
  }
  return [...groups.values()];
}

const icon = (paths) =>
  `<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${paths}</svg>`;
const ICONS = {
  quality: icon('<path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/>'),
  size: icon('<path d="M6 2h8l5 5v15H6z"/><path d="M14 2v5h5"/>'),
  speed: icon('<circle cx="12" cy="13" r="8"/><path d="M12 9v4l3 2M9 2h6"/>'),
  chip: icon('<rect x="6" y="6" width="12" height="12" rx="2"/><path d="M9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4"/>'),
  compare: icon('<path d="M12 3v18M3 6h6M3 18h6M15 6h6v12h-6"/>'),
};

// Size as a picture: the filled square is the encode, the dashed one the original, by area.
const shrinkPicture = (kept) =>
  `<span class="shrink" aria-hidden="true"><i style="--side:${Math.sqrt(Math.max(0, Math.min(1, kept))) * 100}%"></i></span>`;
const shrinkText = (kept) => {
  if (!(kept < 1)) return 'No saving';
  const ratio = 1 / Math.max(kept, 1e-9);
  return ratio >= 2 ? `${Number(ratio.toFixed(ratio >= 10 ? 0 : 1))}× smaller` : `${Math.round((1 - kept) * 100)}% smaller`;
};
const realtimeText = (rate) => `${fmtNum(1 / rate, 1 / rate >= 10 ? 0 : 1)}× real time`;
// One spec line for a recipe, shared by pack and library cards.
const specLine = (o) => `<div class="pack-spec">
    <strong>${esc(encoderName(o.encoder))}</strong>
    <span class="pack-hw">${ICONS.chip}${encoderKind(o.encoder)}</span>
    <code>${esc(o.encoder)}</code> · ${esc(o.effort)} effort · Q${esc(o.quality)} · ${esc(chromaLabel(o.pixel_format))}
  </div>`;

// Preset Pack cards: a frame, then quality, size and speed as figure plus picture.
function renderPack() {
  const groups = packGroups();
  const grid = $('pack-grid');
  if (!groups.length) {
    grid.innerHTML = state.benchRunning ? '<div class="empty">Waiting for measurements…</div>' : '<div class="empty">No measured presets available.</div>';
    return;
  }
  const floor = shownFloor();
  const trials = state.result?.trials || [];
  const low = Math.min(80, Math.floor(Math.min(floor, ...groups.map((g) => g.slots[0].vmaf))));
  const onTrack = (vmaf) => Math.max(0, Math.min(100, ((vmaf - low) / (100 - low)) * 100));
  const pace = (slot) =>
    slot.encode_seconds_per_second > 0 ? 1 / slot.encode_seconds_per_second : 1 / Math.max(0.001, slot.encode_seconds);
  const topPace = Math.max(...groups.map((g) => pace(g.slots[0])));

  grid.innerHTML = groups
    .map((g) => {
      const slot = g.slots[0];
      const ids = g.slots.map((each) => each.id);
      const name = g.slots.map((each) => each.label).join(' + ');
      const shot = trials
        .filter((t) => configKey(t) === g.key && t.vmaf != null && String(t.preview || '').startsWith('data:image/'))
        .sort((a, b) => a.vmaf - b.vmaf)[0];
      const kept = slot.estimated_saving_percent != null ? 1 - slot.estimated_saving_percent / 100 : null;
      const sizeText = kept == null ? '<span class="absent">unknown</span>' : shrinkText(kept);
      return `<article class="pack-card ${g.slots.every((each) => each.met_tier) ? '' : 'fallback'}" data-pack-key="${esc(g.key)}">
          ${
            shot
              ? `<button type="button" class="pack-thumb" data-review-trial="${esc(shot.id)}" aria-label="Compare ${esc(name)} with the original frame">
                  <img src="${esc(shot.preview)}" alt="">
                  <span>${ICONS.compare}Compare with original</span>
                </button>`
              : ''
          }
          <div class="stack-tight">
            <h3><label class="check pack-pick">
              <input type="checkbox" data-slot-ids="${esc(ids.join(','))}" ${ids.some((id) => state.selectedPackSlots.has(id)) ? 'checked' : ''}>
              <span>${esc(name)}</span>
            </label></h3>
            <p class="pack-goal">${g.slots.map((each) => esc(each.description || '')).join('<br>')}</p>
          </div>
          <dl class="pack-metrics">
            <div>
              <dt>${ICONS.quality}Weakest VMAF</dt>
              <dd><b class="pack-big">${esc(fmtNum(slot.vmaf))}</b>
                <span class="track" aria-hidden="true"><i class="tick" style="left:${onTrack(floor)}%"></i><i class="dot" style="left:${onTrack(slot.vmaf)}%"></i></span>
                <small>${slot.vmaf < floor ? 'Below' : 'At or above'} your floor of ${fmtNum(floor, 1)}</small>
              </dd>
            </div>
            <div>
              <dt>${ICONS.size}Size against the original</dt>
              <dd class="with-picture">
                ${kept == null ? '' : shrinkPicture(kept)}
                <span><b>${sizeText}</b>${kept == null ? '' : `<small>${esc(slot.estimated_saving_percent)}% saved</small>`}</span>
              </dd>
            </div>
            <div>
              <dt>${ICONS.speed}Encode speed</dt>
              <dd><b>${slot.encode_seconds_per_second > 0 ? realtimeText(slot.encode_seconds_per_second) : `${esc(fmtNum(slot.encode_seconds))} s`}</b>
                <span class="track" aria-hidden="true"><i class="fill" style="width:${(pace(slot) / topPace) * 100}%"></i></span>
                <small>${esc(fmtNum(slot.encode_seconds))} s for the sample scenes</small>
              </dd>
            </div>
          </dl>
          ${specLine(slot)}
          <div class="pack-foot chips">
            ${g.slots.map((each) => `<span class="chip ${each.met_tier ? 'ok' : 'warn'}">${each.met_tier ? '✓' : '!'} ${esc(each.label)} · ${esc(each.note)} · ${esc(each.evidence_status)}</span>`).join('')}

          </div>
        </article>`;
    })
    .join('');

  grid.querySelectorAll('[data-slot-ids]').forEach((input) => {
    input.addEventListener('change', () => {
      for (const id of input.dataset.slotIds.split(',')) {
        if (input.checked) state.selectedPackSlots.add(id);
        else state.selectedPackSlots.delete(id);
      }
      state.packSaved = false;
      syncPackNote();
      syncBench();
    });
  });
  grid.querySelectorAll('[data-review-trial]').forEach((btn) => {
    btn.disabled = readOnlyRun();
    btn.addEventListener('click', () => openReviewDialog(btn.dataset.reviewTrial));
  });
  // Pointing at or tabbing into a card finds its point on both charts.
  grid.querySelectorAll('.pack-card').forEach((card) => {
    const point = (key) => {
      if (state.hoverPack === key) return;
      state.hoverPack = key;
      renderLiveCharts();
    };
    card.addEventListener('pointerenter', () => point(card.dataset.packKey));
    card.addEventListener('pointerleave', () => point(null));
    card.addEventListener('focusin', () => point(card.dataset.packKey));
    card.addEventListener('focusout', () => point(null));
  });
}

function syncPackNote() {
  if (state.packSaved) return;
  const slots = state.result?.preset_pack?.slots || [];
  const ticked = slots.filter((slot) => state.selectedPackSlots.has(slot.id)).length;
  $('save-pack-note').textContent = state.result?.bench_notice || (slots.length ? `${ticked} of ${slots.length} ticked` : '');
}

function renderGoal(result, slot) {
  const {config, discovery, session_timing: timing} = result;
  const panel = $('goal-result');
  const goal = config?.goal;
  const check = goal === 'check';
  panel.hidden = !goal;
  $('bench-followup').hidden = $('bench-plots').hidden = Boolean(goal);
  $('pack-help').hidden = Boolean(goal || result.bench_notice);
  $('pack-grid').hidden = Boolean(goal && !slot);
  $('bench-h-results').textContent = !goal ? 'Your preset pack' : check ? 'Preset check' : goal === 'smallest' ? 'Smallest file' : 'Fastest encode';
  if (!goal) return;
  const attempts = discovery?.attempts || [];
  const floor = config.quality_floor;
  const variant = config.variants?.[0];
  const scene = id => result.samples?.find(s => s.id === id)?.label || id;
  const settings = a => `${a.encoder} · ${a.effort} · Q${a.quality}`;
  const describe = scores => {
    const measured = Object.entries(scores).filter(([, v]) => Number.isFinite(v)).sort((a, b) => a[1] - b[1]);
    if (!measured.length) return 'No scores yet';
    const failed = measured.filter(([, v]) => v < floor).map(([id]) => scene(id));
    return `Weakest ${scene(measured[0][0])} · ${fmtNum(measured[0][1])}${failed.length ? '. Below floor on ' + failed.join(', ') : ''}`;
  };
  const checked = slot || discovery?.winner;
  const rows = attempts.map((a, index) => {
    const role = check && !index ? 'Saved preset' : check ? 'Alternative' : 'Tested';
    const match = checked && settings(a) === settings(checked);
    return `<tr><th scope="row">${role}<br>${esc(settings(a))}</th>
      <td>${esc(describe(a.scores))}<br>${Object.keys(a.scores).length}/${config.samples.length} scenes</td>
      <td>${esc(a.status)}${match ? ' · selected for fresh checks' : ''}</td></tr>`;
  });
  const fresh = checked ? result.trials.filter(t => t.stage === 'validation' && t.variant === variant?.id &&
    t.encoder === checked.encoder && (t.effort ?? 'balanced') === checked.effort && t.quality === checked.quality) : [];
  const freshScores = Object.fromEntries(fresh.map(t => [t.sample, t.vmaf]));
  let summary = 'Checking settings…';
  if (result.bench_notice) {
    summary = 'Saved measurements only';
  } else if (slot) {
    summary = `${settings(slot)} · ${slot.evidence_status}. Fresh checks ${slot.validation_coverage ?? fresh.length}/${slot.validation_expected ?? result.validation_required ?? 0}.`;
  } else if (result.status !== 'running') {
    const reason = discovery?.status === 'failed' ? 'Fresh checks failed' : discovery?.winner ? 'Fresh checks incomplete' : discovery?.status || 'Incomplete';
    summary = `No preset selected. ${reason}.`;
  }
  const phases = Object.entries(timing?.phase_seconds || {}).map(([name, seconds]) => `${name.replaceAll('_', ' ')} ${fmtDur(seconds)}`);
  const alternative = discovery?.alternative;
  const delta = alternative?.bytes_delta;
  const flags = slot?.preset?.encoder_options;
  panel.innerHTML = `<h3>${esc(summary)}</h3>
    ${discovery?.search_complete === false ? '<p>Search incomplete. Some settings were not compared. A passing score applies only to the tested setting.</p>' : ''}
    ${fresh.length ? `<p>Fresh footage · ${esc(describe(freshScores))}</p>` : ''}
    <p>Minimum VMAF ${esc(floor)}${config.max_gib_hour ? ' · up to ' + esc(config.max_gib_hour) + ' GiB/hour' : ''} · ${esc(chromaLabel(variant?.pixel_format))} · ${esc(variant?.resolution)} resolution</p>
    ${check ? '<p>Your library preset stays unchanged. Save a tested alternative separately.</p>' : ''}
    ${discovery?.preferred_setting ? '<p>The first setting came from your matching camera and purpose profile. Scores use this project only.</p>' : ''}
    ${alternative ? `<p>Nearest tested alternative · Q${esc(alternative.quality)} · ${esc(alternative.status)} · ${Number.isFinite(delta) ? esc(Math.abs(delta).toLocaleString()) + ' bytes ' + (delta < 0 ? 'smaller' : 'larger') : 'partial measurement'}</p>` : ''}
    ${flags?.length ? `<details><summary>Encoder options</summary><code>${esc(flags.join(' '))}</code></details>` : ''}
    ${rows.length ? `<div class="table-wrap"><table aria-label="Tuning attempts"><thead><tr><th>Setting</th><th>Tuning scenes</th><th>Outcome</th></tr></thead><tbody>${rows.join('')}</tbody></table></div>` : ''}
    ${timing ? `<details><summary>First score ${fmtDur(timing.first_score_seconds)} · pack ${fmtDur(timing.pack_seconds)} · qualified ${fmtDur(timing.qualified_seconds)}</summary><p class="note">${esc(phases.join(' · '))}</p></details>` : ''}`;
}

const optForm = $('opt-form');
const output = $('optimization');
let optRequest = 0;
let optRun;
let optFloor;
let blindSnapshot;
let previousTolerance;

function resetBlind() {
  $('blind-dialog').close();
  if (previousTolerance !== undefined) optForm.elements.tolerance.value = previousTolerance;
  previousTolerance = undefined;
  blindSnapshot = undefined;
}

function checkBlindEvidence() {
  if (blindSnapshot && blindSnapshot !== blindEvidence(state.result)) resetBlind();
}

function clearOptimization() {
  ++optRequest;
  $('blind-dialog').close();
  output.replaceChildren();
  $('opt-section').hidden = true;
}

let benchAction = 0;
let runRefresh = 0;

function beginBenchAction() {
  clearOptimization();
  return ++benchAction;
}

async function refreshRun(runId, action = benchAction) {
  const result = state.result;
  const current = () => action === benchAction && runId === state.activeRunId &&
    result === state.result && !state.benchRunning;
  if (!runId || !current()) return;
  const request = ++runRefresh;
  const saved = await apiGet('/api/state').catch(() => null);
  if (request !== runRefresh || !current()) return;
  if (saved && (saved.active_run_id !== runId || saved.bench_running ||
      (saved.last_result?.run_id && saved.last_result.run_id !== runId))) return;
  if (saved?.active_run_dir) state.activeRunDir = saved.active_run_dir;
  if (saved && !saved.last_result) {
    // A new worker can fail before it writes its first checkpoint.
    state.result = null;
    $('bench-results-section').hidden = true;
    syncBench();
    return;
  }
  if (!saved?.last_result?.config) {
    if (result && !$('bench-results-section').hidden) {
      state.result = {...result, resume_checkpoint:null, bench_notice:'Reload to check the current benchmark results.'};
      renderResults();
    }
    return;
  }
  // A checkpoint describes the whole saved result, including its time allowance and choice.
  state.result = saved.last_result;
  renderResults();
}

async function optimize(action = 'analyze', selection = {}) {
  const ticket = ++optRequest;
  const run_id = state.activeRunId;
  const status = $('opt-status');
  const purpose = $('opt-purpose').value;
  const body = {run_id, action, ...selection};
  output.hidden = true;
  $('opt-retry').hidden = true;
  if (action === 'load' || action === 'save') body.purpose = purpose;
  if (action !== 'load') {
    const fields = [...optForm.elements];
    for (const field of fields) {
      const positive = ['quality_floor','max_hours_per_hour'].includes(field.name);
      field.setCustomValidity(positive && field.valueAsNumber === 0 ? 'Enter a positive number or leave blank.' : '');
      if (!field.validity.valid) {
        status.textContent = `${field.labels[0].textContent.trim()} — ${field.validationMessage}`;
        if (action === 'save') field.reportValidity();
        return;
      }
    }
    body.preferences = Object.fromEntries(fields.map(field =>
      [field.name, field.name === 'priority' ? field.value : field.value === '' ? null : field.valueAsNumber]));
  }
  status.textContent = action.startsWith('save') ? 'Saving…' : 'Checking measured settings…';
  try {
    const reply = await apiPost('/api/bench/optimize', body);
    if (ticket !== optRequest || run_id !== state.activeRunId) return;
    if (action === 'save-preset') {
      state.library = reply.library;
      renderLibrary();
      status.textContent = `Saved ${reply.saved[0].name} to the preset library. Choose “Check on footage” there to test it on fresh scenes. Visual review is still separate.`;
    } else {
      const {analysis} = reply;
      if (action === 'load') {
        previousTolerance = undefined;
        for (const field of optForm.elements) {
          field.setCustomValidity('');
          field.value = analysis.preferences[field.name] ?? '';
        }
      }
      status.textContent = action === 'load' ? `Loaded ${purpose} preferences.` :
        action === 'save' ? `Saved ${purpose} preferences on this computer.` : '';
      if (analysis.preferences.quality_floor != null && analysis.preferences.quality_floor < analysis.quality_floor) {
        status.textContent += ` The run requires at least ${analysis.quality_floor} VMAF.`;
      }
      renderOptimization(output, analysis, state.result.config, 'Save to preset library', ({personal}, domain) =>
        optimize('save-preset', {domain, personal, quality_floor:analysis.quality_floor, identity:state.result.identity ?? null}));
    }
    output.hidden = false;
  } catch (err) {
    if (ticket !== optRequest || run_id !== state.activeRunId) return;
    status.textContent = err.message;
    $('opt-retry').hidden = false;
  }
}

optForm.addEventListener('input', () => optimize());
optForm.addEventListener('submit', event => {event.preventDefault(); optimize();});
$('opt-save').onclick = () => optimize('save');
$('opt-load').onclick = () => optimize('load');
$('opt-retry').onclick = () => optimize();
optForm.elements.tolerance.oninput = () => { previousTolerance = undefined; };
$('opt-purpose').onchange = () => {
  resetBlind();
  optimize();
};
$('open-blind-btn').onclick = () => {
  const run_id = state.activeRunId;
  const purpose = $('opt-purpose').value;
  blindSnapshot = blindEvidence(state.result);
  openBlind({run_id, purpose}, apiPost, tolerance => {
    if (state.benchRunning || run_id !== state.activeRunId || purpose !== $('opt-purpose').value ||
        blindSnapshot !== blindEvidence(state.result)) return;
    previousTolerance ??= optForm.elements.tolerance.value;
    optForm.elements.tolerance.value = tolerance;
    optForm.elements.tolerance.focus();
    optimize();
  });
};

function renderResults() {
  const result = state.result;
  if (!result) return;
  $('bench-results-section').hidden = false;
  const runId = state.activeRunId || result.run_id;
  if (runId) {
    const link = $('bench-report-link');
    link.href = `/api/run-asset?run=${encodeURIComponent(runId)}&path=report.html`;
    link.hidden = false;
  }
  const trials = result.trials || [];
  const depth = result.config?.depth || 'quick';
  const tel = result.telemetry;
  let telNote = '';
  if (tel?.available) {
    const parts = [];
    if (tel.peak_gpu_temp_c != null) parts.push(`peak GPU ${tel.peak_gpu_temp_c}°C`);
    if (tel.peak_gpu_power_w != null) parts.push(`${tel.peak_gpu_power_w} W`);
    if (tel.peak_cpu_temp_c != null) parts.push(`peak CPU ${tel.peak_cpu_temp_c}°C`);
    parts.push(
      tel.throttled
        ? `throttled (${(tel.throttle_reasons || []).join(', ')})`
        : 'no throttling observed',
    );
    telNote = ` Telemetry: ${parts.join(' · ')}.`;
  }
  const status = result.bench_notice ? 'read-only checkpoint' : String(result.status).replaceAll('_', ' ');
  $('bench-results-meta').textContent = `${plural(trials.length, 'trial')} at ${depth} depth · ${status}. ${result.config?.budget_minutes ? `${result.config.budget_minutes} min budget. ` : ''}${result.config?.goal ? '' : 'See each preset for fresh footage checks.'}${telNote}`;

  // Refine selectors keep whatever the person already chose.
  const labels = new Map(trials.map((t) => [t.variant, t.variant_label || t.variant]));
  const encoders = [...new Set(trials.map((t) => t.encoder))];
  const keep = [$('refine-variant').value, $('refine-encoder').value];
  $('refine-variant').innerHTML = [...labels].map(([v, label]) => `<option value="${esc(v)}">${esc(label)}</option>`).join('');
  $('refine-encoder').innerHTML = encoders.map((e) => `<option value="${esc(e)}">${esc(encoderName(e))} (${esc(e)})</option>`).join('');
  if (labels.has(keep[0])) $('refine-variant').value = keep[0];
  if (encoders.includes(keep[1])) $('refine-encoder').value = keep[1];

  // Preset Pack cards: one large figure, two supporting rows, then the recipe.
  const pack = result.preset_pack || {};
  renderGoal(result, pack.slots?.[0]);
  const trace = $('search-trace');
  trace.innerHTML = searchTrace(result);
  trace.hidden = !trace.innerHTML;
  if (!runId || readOnlyRun()) clearOptimization();
  else {
    if (runId !== optRun) {
      resetBlind();
      optFloor = undefined;
      optForm.reset();
      optRun = runId;
      $('opt-purpose').value = result.config.purpose ?? 'keep';
      delete output.dataset.paybackHours;
      output.replaceChildren();
    } else checkBlindEvidence();
    const floor = pack.quality_floor ?? result.config.quality_floor ?? '';
    if (floor !== optFloor) optForm.elements.quality_floor.value = floor;
    optFloor = floor;
    $('opt-section').hidden = false;
    optimize();
  }
  const paretoInfo = !result.config?.goal && pack.pareto_analysis;
  const kneeBox = $('pareto-knee-callout');
  if (paretoInfo?.summary) {
    $('pareto-knee-text').textContent = 'Preset pack · ' + paretoInfo.summary;
    kneeBox.hidden = false;
  } else {
    kneeBox.hidden = true;
  }
  const scoredCount = trials.filter((t) => t.vmaf != null).length;
  const floorBar = $('floor-bar');
  if (!result.config?.goal && scoredCount >= 2) {
    floorBar.hidden = false;
    const activeFloor = pack.quality_floor;
    const shownFloor = activeFloor != null ? Number(activeFloor) : 93.0;
    $('quality-floor-range').value = String(shownFloor);
    $('quality-floor-value').textContent = shownFloor.toFixed(1);
    $('quality-floor-reset-btn').hidden = activeFloor == null;
    if (activeFloor != null) {
      const extra = pack.savings_vs_default_pct;
      const extraNote =
        extra != null && extra > 0
          ? ` Balanced saves ${extra.toFixed(1)}% more space vs. VMAF 93.`
          : extra != null && extra < 0
            ? ` Balanced uses ${Math.abs(extra).toFixed(1)}% more space vs. VMAF 93.`
            : extra === 0 ? ' Same Balanced size as default VMAF 93.' : ' No comparable default measurement.';
      $('floor-savings-note').textContent = `Custom floor active: VMAF ${shownFloor.toFixed(1)}.${extraNote}`;
    } else {
      $('floor-savings-note').textContent =
        'Default target is VMAF 93. Lower it to save more space, or choose with your eyes.';
    }
  } else {
    floorBar.hidden = true;
  }

  state.floorPreview = null;
  renderPack();

  renderTrials();
  syncPackNote();
  syncBench();
  if (!result.config?.goal) renderLiveCharts();
}

$('pack-open-library-btn').addEventListener('click', () => activateTab('library', true));

$('save-pack-btn').addEventListener('click', async () => {
  const slots = (state.result?.preset_pack?.slots || []).map(s => s.id).filter(id => state.selectedPackSlots.has(id));
  if (!slots.length) {
    showToast('Select at least one Preset Pack slot to save.');
    return;
  }
  try {
    const res = await apiPost('/api/presets/save-pack', {
      run_id: state.activeRunId,
      slots,
    });
    state.library = res.library;
    renderLibrary();
    state.packSaved = true;
    $('save-pack-note').textContent = `Saved ${plural(res.saved.length, 'preset')} to your library.`;
    syncBench();
    showToast(`Saved ${plural(res.saved.length, 'preset')} to library.`);
  } catch (err) {
    showToast(err.message);
  }
});

$('refine-btn').addEventListener('click', async () => {
  const variant = $('refine-variant').value;
  const encoder = $('refine-encoder').value;
  const effort = $('refine-effort').value;
  const qRaw = $('refine-quality').value.trim();
  const target = Number($('refine-target').value) || 94;
  if (!variant || !encoder) return;
  setStatus(`Refining ${encoder} (${effort})…`);
  const ticket = beginBenchAction();
  try {
    const res = await apiPost('/api/bench/refine', {
      run_dir: state.activeRunDir,
      variant,
      encoder,
      effort,
      quality: qRaw === '' ? null : Number(qRaw),
      target_vmaf: qRaw === '' ? target : null,
    });
    if (ticket !== benchAction || state.benchRunning || state.activeRunId !== res.run_id) return;
    state.result = res.result;
    state.packSaved = false;
    renderResults();
    showToast(res.note || `Added Q${res.quality} measurement.`);
  } catch (err) {
    if (ticket !== benchAction) return;
    setBenchStatus(err.message, true);
    showToast(err.message);
    await refreshRun(state.activeRunId, ticket);
  }
});

let reviewRequest = 0;

async function openReviewDialog(trialId) {
  const request = ++reviewRequest;
  const runId = state.activeRunId;
  const runDir = state.activeRunDir;
  const ticket = benchAction;
  const dialog = $('review-dialog');
  const current = () => request === reviewRequest && dialog.open && runId === state.activeRunId;
  async function review(action, fields = {}) {
    if (!current() || ticket !== benchAction || readOnlyRun()) throw new Error('The run changed. Reopen the comparison.');
    ++pendingReviews;
    syncUpgrades();
    try {
      return await apiPost(`/api/bench/review-${action}`, {trial_id:trialId, run_dir:runDir, ...fields});
    } finally {
      // Preparing stills can save the checkpoint even when writing the report then fails.
      await refreshRun(runId, ticket);
      --pendingReviews;
      syncUpgrades();
    }
  }
  $('review-dialog-meta').textContent = `Generating native comparison stills for ${trialId}…`;
  $('review-body').innerHTML = '<p class="note">Please wait…</p>';
  dialog.showModal();
  try {
    const data = await review('prepare');
    if (!current()) return;
    if (data.run_id !== runId || ticket !== benchAction || readOnlyRun()) throw new Error('The run changed. Reopen the comparison.');
    const moment = data.moments[0];
    if (!moment?.original_url || !moment?.encoded_url) {
      $('review-dialog-meta').textContent = trialId;
      $('review-body').innerHTML = '<p class="note">Stills unavailable for this trial.</p>';
      return;
    }
    $('review-dialog-meta').textContent = `${trialId} · frame ${moment.frame_index} (${fmtNum(moment.seconds)}s) · VMAF ${fmtNum(moment.vmaf)}`;
    $('review-body').innerHTML = `
      <div class="wipe-wrap">
        <img src="${esc(moment.encoded_url)}" alt="Encoded frame">
        <img class="wipe-orig" id="modal-wipe-orig" src="${esc(moment.original_url)}" alt="Original frame">
      </div>
      <label class="field">Drag to wipe between original (left) and encoded (right)
        <input id="modal-wipe-range" type="range" min="0" max="100" value="50">
      </label>
      <div class="dialog-actions">
        <button type="button" id="review-reject-btn">Record visual reject</button>
        <button type="button" id="review-accept-btn" class="primary">Record visual accept</button>
      </div>`;
    $('modal-wipe-range').addEventListener('input', (e) => {
      $('modal-wipe-orig').style.clipPath = `inset(0 ${100 - Number(e.target.value)}% 0 0)`;
    });
    const record = async (decision) => {
      const buttons = [$('review-accept-btn'), $('review-reject-btn')];
      buttons.forEach(btn => { btn.disabled = true; });
      try {
        await review('record', {
          decision,
          reviewer: 'User',
          note: `Recorded from Web UI stills review (${decision}).`,
          method: 'browser',
        });
        if (!current()) return;
        showToast(`Recorded visual ${decision} for ${trialId}.`);
        dialog.close();
      } catch (err) {
        if (current()) $('review-dialog-meta').textContent = err.message;
      } finally {
        buttons.forEach(btn => { btn.disabled = false; });
      }
    };
    $('review-accept-btn').addEventListener('click', () => record('accept'));
    $('review-reject-btn').addEventListener('click', () => record('reject'));
  } catch (err) {
    if (current()) $('review-body').innerHTML = `<p class="danger-text">${esc(err.message)}</p>`;
  }
}

$('review-close-btn').addEventListener('click', () => $('review-dialog').close());

// Quality floor slider.
$('quality-floor-range').addEventListener('input', (e) => {
  $('quality-floor-value').textContent = Number(e.target.value).toFixed(1);
  // Preview only: the line and the cards follow the slider, Apply re-picks the pack.
  state.floorPreview = Number(e.target.value);
  optForm.elements.quality_floor.value = e.target.value;
  if (!$('opt-section').hidden) optimize();
  renderPack();
  renderLiveCharts();
});

async function applyFloorValue(floor, saveProfile = false) {
  const ticket = beginBenchAction();
  try {
    const res = await apiPost('/api/bench/pack-floor', {
      run_dir: state.activeRunDir,
      quality_floor: floor,
      save_profile: saveProfile,
    });
    if (ticket !== benchAction || state.benchRunning || state.activeRunId !== res.run_id) return;
    state.result = res.result;
    state.packSaved = false;
    renderResults();
    showToast(
      floor == null
        ? 'Reset Preset Pack to default VMAF targets.'
        : `Updated Preset Pack for personal floor VMAF ${Number(floor).toFixed(1)}.`,
    );
  } catch (err) {
    if (ticket !== benchAction) return;
    showToast(err.message);
    await refreshRun(state.activeRunId, ticket);
  }
}

$('quality-floor-apply-btn').addEventListener('click', () => {
  applyFloorValue(Number($('quality-floor-range').value), true);
});
$('quality-floor-reset-btn').addEventListener('click', () => applyFloorValue(null, false));

// Quality slider: every tested setting plays in step, tiled inside one looping video.
const PURPOSES = [
  ['keep', 'Footage I just want to keep'],
  ['edit', 'Footage I might edit again'],
  ['client', 'Client work'],
];
const eye = { session: null, stop: 0, view: 'normal', clips: {}, opened: 0 };

const gbPerHour = (stop) => {
  const gb = (stop.bytes_per_second * 3600) / 1e9;
  return gb >= 10 ? gb.toFixed(0) : gb >= 0.1 ? gb.toFixed(1) : gb.toPrecision(1);
};
const eyeOriginal = () => eye.session.stops.at(-1);
function eyeName(stop) {
  if (stop.id === 'original') return 'Original';
  const rate = eyeOriginal().bytes_per_second;
  if (!rate) return `Size ${eye.session.stops.indexOf(stop) + 1} of ${eye.session.stops.length - 1}`;
  const times = rate / stop.bytes_per_second;
  return `${times.toFixed(times >= 10 ? 0 : 1)}× smaller`;
}

// The whole clip is fetched first: looping needs seeking, which the local server does not offer.
async function loadEyeClip(view) {
  if (!eye.clips[view]) {
    const res = await fetch(eye.session.views[view].url);
    if (!res.ok) throw new Error('The clip could not be loaded. Close this and try again.');
    eye.clips[view] = URL.createObjectURL(await res.blob());
  }
  return eye.clips[view];
}

function forgetEyeClips() {
  eye.opened += 1;
  Object.values(eye.clips).forEach((url) => URL.revokeObjectURL(url));
  eye.clips = {};
  eye.session = null;
  $('calibrate-body').innerHTML = '';
}

function showEyeStop(holdOriginal = false) {
  const { stops, columns, rows } = eye.session;
  const chosen = stops[eye.stop];
  const index = holdOriginal ? stops.length - 1 : eye.stop;
  const column = index % columns;
  const row = Math.floor(index / columns);
  $('eye-video').style.transform = `translate(${(-100 * column) / columns}%, ${(-100 * row) / rows}%)`;
  $('eye-tag').textContent = eyeName(stops[index]);
  const size = chosen.bytes_per_second ? `${gbPerHour(chosen)} GB` : '';
  $('eye-size').textContent = size || 'Original';
  $('eye-size-unit').textContent = size ? 'per hour of video' : '';
  $('eye-range').setAttribute('aria-valuetext', [eyeName(chosen), size && `${size} per hour`].filter(Boolean).join(', '));
  $('eye-hold-btn').classList.toggle('held', holdOriginal);
}

async function showEyeView(view) {
  const opened = eye.opened;
  const button = $('eye-zoom-btn');
  button.disabled = true;
  try {
    const url = await loadEyeClip(view);
    const video = $('eye-video');
    if (opened !== eye.opened || !video) return;
    const at = video.currentTime;
    const playing = video.src ? !video.paused : !matchMedia('(prefers-reduced-motion: reduce)').matches;
    video.src = url;
    video.currentTime = at;
    eye.view = view;
    button.setAttribute('aria-pressed', String(view === 'zoom'));
    if (playing) await video.play().catch(() => {});
  } finally {
    button.disabled = false;
  }
}

function renderEyeSlider() {
  const { stops, columns, rows, views } = eye.session;
  $('calibrate-dialog-title').textContent = 'Slide left until it bothers you. Then go back one.';
  $('calibrate-dialog-meta').textContent = 'You may see a difference. The question is whether you mind it.';
  $('calibrate-body').innerHTML = `
    <div class="eye-stage" style="aspect-ratio:${views.normal.width} / ${views.normal.height};width:min(100%, 56vh * ${views.normal.width / views.normal.height})">
      <video id="eye-video" muted loop playsinline aria-label="Moving sample of your footage" style="width:${columns * 100}%;height:${rows * 100}%"></video>
      <span id="eye-tag" class="eye-tag"></span>
    </div>
    <div class="eye-tools">
      <button type="button" id="eye-hold-btn">Hold for original</button>
      <button type="button" id="eye-zoom-btn" aria-pressed="false">Zoom in</button>
      <button type="button" id="eye-play-btn">Play</button>
    </div>
    <div class="eye-pick">
      <p class="eye-price"><strong id="eye-size"></strong> <span id="eye-size-unit" class="note"></span></p>
      <input id="eye-range" type="range" min="0" max="${stops.length - 1}" step="1" value="${eye.stop}" aria-label="Picture quality, from smallest file to original">
      <div class="eye-ends" aria-hidden="true"><span>◀ Smaller file</span><span>Better picture ▶</span></div>
    </div>
    <button type="button" id="eye-ok-btn" class="primary eye-ok">I’m okay with this one</button>`;

  const video = $('eye-video');
  const play = $('eye-play-btn');
  video.addEventListener('play', () => { play.textContent = 'Pause'; });
  video.addEventListener('pause', () => { play.textContent = 'Play'; });
  play.addEventListener('click', () => (video.paused ? video.play().catch(() => {}) : video.pause()));
  $('eye-range').addEventListener('input', (e) => {
    eye.stop = Number(e.target.value);
    showEyeStop();
  });
  $('eye-zoom-btn').addEventListener('click', () => {
    showEyeView(eye.view === 'zoom' ? 'normal' : 'zoom').catch((err) => showToast(err.message));
  });

  const hold = $('eye-hold-btn');
  const release = () => showEyeStop();
  hold.addEventListener('pointerdown', () => showEyeStop(true));
  for (const type of ['pointerup', 'pointerleave', 'pointercancel', 'keyup', 'blur']) hold.addEventListener(type, release);
  hold.addEventListener('keydown', (e) => {
    if (e.key === ' ' || e.key === 'Enter') {
      e.preventDefault();
      showEyeStop(true);
    }
  });
  hold.addEventListener('contextmenu', (e) => e.preventDefault());
  $('eye-ok-btn').addEventListener('click', renderEyePurpose);

  showEyeStop();
  showEyeView(eye.view).catch((err) => {
    $('calibrate-body').innerHTML = `<p class="danger-text">${esc(err.message)}</p>`;
  });
}

function renderEyePurpose() {
  const stop = eye.session.stops[eye.stop];
  const original = eyeOriginal();
  if (stop.id === 'original') {
    $('calibrate-dialog-title').textContent = 'Keep the originals for this footage.';
    $('calibrate-dialog-meta').textContent = 'Nothing was changed or saved.';
    $('calibrate-body').innerHTML = `
      <div class="dialog-actions">
        <button type="button" id="eye-back-btn">Back to the slider</button>
        <button type="button" id="eye-done-btn" class="primary">Done</button>
      </div>`;
  } else {
    $('calibrate-dialog-title').textContent = 'What is this choice for?';
    $('calibrate-dialog-meta').textContent = original.bytes_per_second
      ? `One hour goes from ${gbPerHour(original)} GB to about ${gbPerHour(stop)} GB.`
      : `One hour takes about ${gbPerHour(stop)} GB.`;
    $('calibrate-body').innerHTML = `
      <div class="eye-purposes">
        ${PURPOSES.map(([id, label]) => `<button type="button" data-eye-purpose="${id}">${label}</button>`).join('')}
      </div>
      <p id="eye-saved" class="note" role="status">Saves this exact setting as a preset. Pick more than one if it fits.</p>
      <div class="dialog-actions">
        <button type="button" id="eye-back-btn">Back to the slider</button>
        <button type="button" id="eye-done-btn" class="primary" hidden>Done</button>
      </div>`;
    $('calibrate-body').querySelectorAll('[data-eye-purpose]').forEach((btn) => {
      btn.addEventListener('click', () => saveEyeChoice(btn, stop));
    });
  }
  $('eye-back-btn').addEventListener('click', renderEyeSlider);
  $('eye-done-btn').addEventListener('click', () => $('calibrate-dialog').close());
  ($('calibrate-body').querySelector('[data-eye-purpose]') || $('eye-done-btn')).focus();
}

async function saveEyeChoice(btn, stop) {
  const buttons = [...$('calibrate-body').querySelectorAll('[data-eye-purpose]')];
  const status = $('eye-saved');
  const done = $('eye-done-btn');
  buttons.forEach((b) => { b.disabled = true; });
  status.textContent = 'Saving…';
  const ticket = beginBenchAction();
  try {
    const res = await apiPost('/api/bench/calibrate-submit', {
      run_dir: state.activeRunDir,
      session_id: eye.session.session_id,
      stop: stop.id,
      purpose: btn.dataset.eyePurpose,
    });
    if (ticket !== benchAction || state.benchRunning || state.activeRunId !== res.run_id) return;
    state.result = res.result;
    state.library = res.library;
    state.packSaved = false;
    renderResults();
    renderLibrary();
    btn.dataset.saved = 'true';
    btn.textContent = `✓ ${btn.textContent}`;
    status.textContent = `Saved to your presets as “${res.saved.name}”. Your preset cards now aim for this quality (VMAF ${fmtNum(res.personal_vmaf_floor, 1)}).`;
    done.hidden = false;
    done.focus();
  } catch (err) {
    if (ticket !== benchAction) return;
    status.textContent = err.message;
    await refreshRun(state.activeRunId, ticket);
  } finally {
    buttons.forEach((b) => { b.disabled = b.dataset.saved === 'true'; });
  }
}

async function openEyeSlider() {
  forgetEyeClips();
  const { opened } = eye;
  $('calibrate-dialog-title').textContent = 'Getting your clips ready';
  $('calibrate-dialog-meta').textContent = '';
  $('calibrate-body').innerHTML = '<p role="status">Lining up the same few seconds at each tested size. 4K footage can take half a minute.</p>';
  $('calibrate-dialog').showModal();
  try {
    const session = await apiPost('/api/bench/calibrate-prepare', { run_dir: state.activeRunDir });
    if (opened !== eye.opened) return;
    eye.session = session;
    eye.stop = session.stops.length - 1;
    eye.view = 'normal';
    renderEyeSlider();
    $('eye-range').focus();
  } catch (err) {
    if (opened !== eye.opened) return;
    $('calibrate-dialog-title').textContent = 'The clips could not be made';
    $('calibrate-body').innerHTML = `<p class="danger-text">${esc(err.message)}</p>`;
  }
}

$('open-calibrate-btn').addEventListener('click', openEyeSlider);
$('calibrate-close-btn').addEventListener('click', () => $('calibrate-dialog').close());
$('calibrate-dialog').addEventListener('close', forgetEyeClips);

// Workspace 2: Preset Library.
async function refreshLibrary() {
  state.library = await apiGet('/api/presets');
  renderLibrary();
}

function renderPresetCard(preset, allowDelete) {
  const status = String(preset.measurement_status ?? 'unknown');
  const [statusClass, glyph] = status === 'validated' ? ['ok', '✓'] : status.startsWith('unmeasured') || status === 'unknown' ? ['warn', '?'] : ['info', '○'];
  // Measured presets show their figures; unmeasured starters keep their description.
  const vmaf = preset.preset?.settings?.vmaf;
  const bytesPerSecond = preset.preset?.evidence?.estimates?.video_bytes_per_second;
  const stats = [
    Number.isFinite(vmaf) && [ICONS.quality, 'weakest VMAF', fmtNum(vmaf)],
    bytesPerSecond > 0 && [ICONS.size, 'Mbit/s', fmtNum((bytesPerSecond * 8) / 1e6, 1)],
    preset.measured_rate > 0 && [ICONS.speed, 'real time', realtimeText(preset.measured_rate).split(' ')[0]],
  ].filter(Boolean);
  return `<article class="preset-card">
    <div>
      <h3>${esc(preset.name)}</h3>
      ${stats.length ? '' : `<p>${esc(preset.description)}</p>`}
    </div>
    ${
      stats.length
        ? `<dl class="preset-stats">${stats.map(([glyphSvg, label, value]) => `<div><dt>${glyphSvg}${label}</dt><dd>${esc(value)}</dd></div>`).join('')}</dl>`
        : ''
    }
    ${specLine(preset)}
    <div class="chips">
      <span class="chip ${statusClass}">${glyph} ${esc(status.replaceAll('-', ' '))}</span>
    </div>
    <div class="row">
      <button type="button" data-check-preset="${esc(preset.id)}">Check on footage</button>
      <button type="button" class="tonal" data-use-preset="${esc(preset.path)}">Use for Archive →</button>
      ${
        allowDelete
          ? `<button type="button" class="quiet" data-del-preset="${esc(preset.path)}" data-del-name="${esc(preset.name)}">Delete…</button>`
          : ''
      }
    </div>
  </article>`;
}

function renderLibrary() {
  $('library-dir-note').textContent = `Folder: ${state.library.preset_directory}`;
  $('user-presets-grid').innerHTML = state.library.user.length
    ? state.library.user.map((p) => renderPresetCard(p, true)).join('')
    : `<div class="empty stack" style="grid-column:1 / -1">
        <p>No saved presets yet. Measure your own footage to get a pack of four, or import a preset JSON file.</p>
        <div><button type="button" class="primary" data-go-bench>Find presets</button></div>
      </div>`;
  $('starter-presets-grid').innerHTML = state.library.starters
    .map((p) => renderPresetCard(p, false))
    .join('');

  $('user-presets-grid').querySelector('[data-go-bench]')?.addEventListener('click', () => activateTab('bench', true));
  const selected = $('goal-preset').value;
  $('goal-preset').replaceChildren(new Option('', ''), ...[...state.library.user, ...state.library.starters]
    .map(p => new Option(`${p.name} · ${p.encoder} Q${p.quality} (${p.source})`, p.id, false, p.id === selected)));
  syncGoal();
  document.querySelectorAll('[data-check-preset]').forEach(btn => {
    btn.addEventListener('click', () => {
      $('bench-goal').value = 'check';
      $('goal-preset').value = btn.dataset.checkPreset;
      syncGoal();
      activateTab('bench');
      $(state.scenes.length ? 'goal-preset' : 'bench-path-input').focus();
    });
  });
  document.querySelectorAll('[data-use-preset]').forEach((btn) => {
    btn.addEventListener('click', () => {
      syncArchivePresetDropdown(btn.dataset.usePreset);
      showToast('This preset is chosen for your next archive.');
      projects.choose();
    });
  });
  document.querySelectorAll('[data-del-preset]').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.pendingDeletePreset = btn.dataset.delPreset;
      $('confirm-preset-summary').textContent = `"${btn.dataset.delName}" will be removed from your preset library. Archives already made with it are not affected.`;
      $('confirm-preset-dialog').showModal();
    });
  });
  syncArchivePresetDropdown();
}

// What the finished job bought: total size before and after, as a picture and a figure.
function renderArchiveResult(records) {
  const done = records.filter((r) => r.source_bytes > 0 && r.output_bytes > 0);
  const box = $('archive-result');
  box.hidden = !done.length;
  if (!done.length) return;
  const before = done.reduce((sum, r) => sum + r.source_bytes, 0);
  const after = done.reduce((sum, r) => sum + r.output_bytes, 0);
  const kept = after / before;
  box.innerHTML = `${shrinkPicture(kept)}
    <div>
      <strong>${shrinkText(kept)}</strong>
      <span class="note">${plural(done.length, 'clip')}: ${esc(fmtBytes(before))} → ${esc(fmtBytes(after))}.${kept < 1 ? ` ${esc(fmtBytes(before - after))} is freed only when you delete the originals.` : ''}</span>
    </div>`;
}

function syncArchivePresetDropdown(selectedPath = null) {
  const select = $('archive-preset-select');
  const current = selectedPath || select.value;
  const group = (label, presets) =>
    presets.length
      ? `<optgroup label="${label}">${presets
          .map(
            (p) =>
              `<option value="${esc(p.path)}" ${p.path === current ? 'selected' : ''}>${esc(p.name)} (${esc(p.encoder)} Q${esc(p.quality)})</option>`,
          )
          .join('')}</optgroup>`
      : '';
  select.innerHTML =
    group('Your saved presets', state.library.user) + group('Built-in starters (unmeasured)', state.library.starters);
  project.presetsChanged();
}

$('library-refresh-btn').addEventListener('click', () => refreshLibrary().catch((e) => showToast(e.message)));
$('import-preset-file').addEventListener('change', async (event) => {
  const file = event.target.files?.[0];
  if (!file) return;
  try {
    const parsed = JSON.parse(await file.text());
    const res = await apiPost('/api/presets/import', { preset: parsed });
    state.library = res.library;
    renderLibrary();
    showToast('Imported preset into library.');
  } catch (err) {
    showToast(err.message);
  } finally {
    event.target.value = '';
  }
});

$('confirm-preset-cancel').addEventListener('click', () => $('confirm-preset-dialog').close());
$('confirm-preset-ok').addEventListener('click', async () => {
  if (!state.pendingDeletePreset) return;
  try {
    const res = await apiPost('/api/presets/delete', { path: state.pendingDeletePreset });
    state.library = res.library;
    renderLibrary();
    showToast('Preset deleted.');
  } catch (err) {
    showToast(err.message);
  } finally {
    state.pendingDeletePreset = null;
    $('confirm-preset-dialog').close();
  }
});

// The archive job, its check and the deletion of originals.
$('archive-browse-btn').addEventListener('click', () =>
  openFsDialog((picked) => {
    $('archive-source-input').value = picked;
    scanArchive();
  }),
);
$('archive-scan-btn').addEventListener('click', () => scanArchive());
$('proj-list-btn').addEventListener('click', () => {
  project.close();
  clearPreflight();
  scanArchive(true);
});

const archivePolicies = () => ({
  container: $('archive-container').value,
  timecode_mode: $('archive-timecode').value,
  data_mode: $('archive-data').value,
  audio_mode: $('archive-audio').value,
});

// A plan for earlier choices must not stay next to new ones. A running job keeps its progress.
function clearPreflight() {
  if (state.archiveRunning) return;
  state.archivePreflight = null;
  $('archive-preflight-card').hidden = true;
  syncArchive();
}

const project = createProjectFlow({
  apiPost,
  fmtBytes,
  plural,
  showToast,
  showPreflight,
  clearPreflight,
  policies: archivePolicies,
  presets: () => [...state.library.user, ...state.library.starters],
});

// One folder opens the guided choices; clips, or `asList`, use the plain clip list.
async function scanArchive(asList = false) {
  const paths = parsePaths($('archive-source-input').value);
  if (!paths.length) {
    showToast('Enter a source folder or clip path.');
    return;
  }
  try {
    if (!asList && paths.length === 1 && (await projects.open(paths[0], 'choose'))) return;
    const data = await apiPost('/api/archive/scan', {
      paths,
      preset_path: $('archive-preset-select').value || null,
    });
    state.archiveScan = data;
    state.archiveSelected = new Set(data.files.filter((f) => f.checked).map((f) => f.relative));
    $('archive-output-input').value = data.output_root;
    renderArchiveFiles();
  } catch (err) {
    showToast(err.message);
  }
}

// The accent follows the archive pipeline: scan, then preflight, then run.
function syncArchive() {
  const scanned = Boolean(state.archiveScan?.files?.length);
  const preflighted = Boolean(state.archivePreflight);
  setPrimary('archive-scan-btn', !scanned);
  setPrimary('archive-preflight-btn', scanned && !preflighted);
  setPrimary('proj-create-btn', !preflighted);
  const gated = !$('archive-suitability-box').hidden && !$('archive-accept-suitability').checked;
  $('archive-run-hint').hidden = !gated;
}

function renderArchiveFiles() {
  const scan = state.archiveScan;
  const wrap = $('archive-files-wrap');
  if (!scan?.files?.length) {
    wrap.innerHTML = '<div class="empty">No video clips found there. Check the path, or browse to the folder.</div>';
    setStepState('archive-state-scan', '');
    syncArchive();
    return;
  }
  setStepState('archive-state-scan', `✓ ${plural(scan.files.length, 'clip')} · ${fmtBytes(scan.total_bytes)}`);
  wrap.innerHTML = `<p class="note tabular">${plural(scan.files.length, 'clip')} · ${esc(fmtBytes(scan.total_bytes))} · ${esc(fmtDur(scan.total_duration))}${scan.estimated_label ? ` · estimated encode ${esc(scan.estimated_label)}` : ''}</p>
    <div class="table-wrap" style="margin-top:8px">
      <table>
        <thead><tr><th scope="col" class="col-pick">Include</th><th scope="col">Clip</th><th scope="col" class="num">Size</th><th scope="col" class="num">Duration</th></tr></thead>
        <tbody>
          ${scan.files
            .map(
              (f, idx) => `<tr>
                <td><input type="checkbox" data-arch-idx="${idx}" ${state.archiveSelected.has(f.relative) ? 'checked' : ''} aria-label="Include ${esc(f.relative)}"></td>
                <td class="wrap">${esc(f.relative)}</td>
                <td class="num">${esc(fmtBytes(f.size_bytes))}</td>
                <td class="num">${esc(fmtDur(f.duration))}</td>
              </tr>`,
            )
            .join('')}
        </tbody>
      </table>
    </div>`;
  wrap.querySelectorAll('[data-arch-idx]').forEach((input) => {
    input.addEventListener('change', () => {
      const rel = scan.files[Number(input.dataset.archIdx)].relative;
      if (input.checked) state.archiveSelected.add(rel);
      else state.archiveSelected.delete(rel);
    });
  });
  syncArchive();
}

const estimatedSize = bytes => Number.isFinite(bytes) ? fmtBytes(bytes) : 'Unknown';
function renderProjectPlan(project) {
  $('archive-storage').hidden = !project;
  if (!project) return;
  const size = key => estimatedSize(project[key]);
  const savings = project.potential_savings_bytes;
  $('archive-storage-summary').textContent = Number.isFinite(savings)
    ? `Project storage · ${fmtBytes(savings)} potential savings after approved cleanup`
    : 'Project storage · savings unknown';
  const rows = [
    ['Project now', size('project_bytes')],
    ['Selected clips', size('source_bytes')],
    ['Keep as originals', size('kept_original_bytes')],
    ['Unselected video', size('unselected_video_bytes')],
    [`Supporting assets (${project.asset_files})`, size('asset_bytes')],
    ['Estimated outputs', size('output_bytes')],
    ['Retained streams', `${size('known_retained_bytes')} known · ${project.unknown_streams} unknown`],
    ['Scratch allowance', size('scratch_bytes')],
    ['Available at destination', size('available_bytes')],
    ['Encoding', fmtDur(project.encode_seconds)],
    ['Verification', fmtDur(project.verification_seconds)],
    ['Projected after cleanup', size('projected_project_bytes')],
    ['Already reclaimed', size('actual_reclaimed_bytes')],
  ];
  $('archive-storage-details').innerHTML = `<table aria-label="Project space and time"><tbody>${rows.map(
    ([name, value]) => `<tr><th scope="row">${esc(name)}</th><td class="num">${esc(value)}</td></tr>`,
  ).join('')}</tbody></table>
    <p class="note">Includes recognized supporting files. Estimates exclude container overhead. Unknown rates and unmeasured verification time are left open. Original removal always requires separate approval.</p>`;
}

// The real picture size of a copy: an option with fewer pixels keeps a clip that is small enough.
function pictureSize({ action, footage, output_size: size }) {
  if (action !== 'encode' || !size || !footage) return '';
  const [from, to] = [`${footage.width}×${footage.height}`, size.join('×')];
  return `<span class="note" style="display:block;margin-top:4px">${from === to ? `${to}, same size` : `${from} → ${to}`}</span>`;
}

// The saved job after its one-frame check: what it will do, and the button that runs it.
function showPreflight(res) {
  state.archivePreflight = res;
  $('archive-preflight-card').hidden = false;
  $('archive-accept-suitability').checked = false;
  const needSuitability = res.suitability?.status === 'acceptance-required';
  $('archive-suitability-box').hidden = !needSuitability;
  $('archive-run-btn').disabled = needSuitability;
  $('archive-preflight-summary').textContent = `${res.summary?.encode?.files ?? 0} to encode, ${(res.summary?.keep ?? []).reduce((n, item) => n + item.files, 0)} kept as original. ArchiveBench tested one frame of each clip. No copy was made yet.`;
  $('archive-preflight-job').textContent = `Job saved at ${res.job_path}`;
  renderProjectPlan(res.summary?.project);
  $('archive-preflight-body').innerHTML = (res.files || [])
    .map(
      (f) => `<tr>
        <td class="wrap">${esc(f.relative)}</td>
        <td><span class="chip ${f.action === 'encode' ? '' : 'warn'}">${f.action === 'encode' ? '' : '! '}${esc(f.action)}</span>${pictureSize(f)}</td>
        <td class="wrap">${esc(f.compatibility || (f.gaps || []).join('; '))}</td>
        <td class="num">${f.action === 'encode' ? esc(estimatedSize(f.estimates?.output_bytes)) : '—'}${f.estimates?.likely_small_saving ? '<br><span class="chip warn">Low savings</span>' : ''}</td>
        <td class="num">${f.estimates?.encode_seconds != null ? esc(fmtDur(f.estimates.encode_seconds)) : '—'}</td>
      </tr>`,
    )
    .join('');
  renderAdvisories('archive-advisories', res.advisories || [], 'Things to know before archiving');
  $('archive-stale').hidden = true;
  $('archive-run-btn').hidden = false;
  if (!state.archiveRunning) $('archive-progress').hidden = true;
  syncArchive();
  projects.changed();
  if (archiveView.step !== 'archive') projects.step(res.project_id, 'archive');
}

$('archive-preflight-btn').addEventListener('click', async () => {
  if (!state.archiveScan) {
    showToast('Scan clips first.');
    return;
  }
  setStatus('Running preflight compatibility probes…');
  try {
    const res = await apiPost('/api/archive/preflight', {
      source_root: state.archiveScan.source_root,
      output_root: $('archive-output-input').value.trim(),
      preset_path: $('archive-preset-select').value,
      selected_files: [...state.archiveSelected],
      policies: archivePolicies(),
    });
    showPreflight(res);
    setStatus('Preflight complete.');
  } catch (err) {
    setStatus(err.message, true);
    showToast(err.message);
  }
});

$('archive-accept-suitability').addEventListener('change', (e) => {
  $('archive-run-btn').disabled = !e.target.checked;
  syncArchive();
});

$('archive-to-cleanup-btn').addEventListener('click', () => projects.step(archiveView.project.id, 'check'));

function showRunning(job) {
  state.archiveRunning = true;
  state.runningJob = job;
  $('archive-run-btn').disabled = true;
  $('archive-stop-btn').hidden = false;
  $('archive-progress').hidden = false;
  $('archive-to-cleanup-btn').hidden = true;
  $('archive-progress-title').textContent = 'Archiving verified copies…';
  $('archive-log-box').textContent = '';
  $('archive-result').hidden = true;
}

$('archive-run-btn').addEventListener('click', async () => {
  if (!state.archivePreflight?.job_path) return;
  try {
    await apiPost('/api/archive/run', {
      job_path: state.archivePreflight.job_path,
      job_id: state.archivePreflight.job_id,
      accept_uncertain_suitability: $('archive-accept-suitability').checked,
    });
    showRunning(state.archivePreflight.job_path);
  } catch (err) {
    setStatus(err.message, true);
    showToast(err.message);
  }
});

$('archive-stop-btn').addEventListener('click', async () => {
  await apiPost('/api/archive/stop');
  showToast('Stop requested after current file.');
});

// Cleanup sub-panel.
$('cleanup-inspect-btn').addEventListener('click', () => inspectCleanup());
$('cleanup-preview-btn').addEventListener('click', () => previewCleanup());

async function inspectCleanup() {
  const outputRoot = state.cleanupRoot;
  const note = $('cleanup-inspect-note');
  $('cleanup-inspect-btn').disabled = true;
  note.textContent = 'Reading every copy and its original…';
  try {
    const data = await apiPost('/api/cleanup/inspect', { output_root: outputRoot });
    if (state.cleanupRoot !== outputRoot) return;
    renderCleanupState(data);
    $('cleanup-accept-card').hidden = !data.mapping.length;
    note.textContent = '';
  } catch (err) {
    note.textContent = err.message;
  } finally {
    $('cleanup-inspect-btn').disabled = false;
  }
}

function syncCleanup() {
  const inspection = state.cleanupInspection;
  const eligible = inspection?.eligible?.length || 0;
  setPrimary('cleanup-inspect-btn', !inspection);
  setPrimary('accept-submit-btn', Boolean(inspection) && !eligible);
  setPrimary('cleanup-preview-btn', eligible > 0 && !state.cleanupPreview?.eligible?.length);
}

function renderCleanupState(data) {
  state.cleanupInspection = data;
  const att = data.attestations || {};
  const tile = (kind) => {
    const rec = att[kind];
    const current = rec && rec.binding === data.binding;
    const [cls, text] = !current ? ['', '○ Not recorded'] : rec.decision === 'accept' ? ['ok', '✓ Accepted'] : ['danger', '✕ Rejected'];
    return `<div class="accept-tile">
      <dt>${esc(ACCEPTANCES[kind])}</dt>
      <dd><span class="chip ${cls}">${text}</span>${current && rec.reviewer ? `<span class="note" style="display:block;margin-top:8px">by ${esc(rec.reviewer)}</span>` : ''}</dd>
    </div>`;
  };
  $('cleanup-state-box').innerHTML = `<div class="stack">
    <dl class="accept-grid">
      ${tile('visual')}
      ${tile('editor')}
      ${tile('quality-tradeoff')}
      <div class="accept-tile count"><dt>Eligible for deletion</dt><dd>${data.eligible.length}</dd></div>
    </dl>
    <p class="note">${plural(data.mapping.length, 'verified archive copy').replace('copys', 'copies')}. ${esc(data.caveat || '')}</p>
    ${data.client_rule ? `<div class="callout"><strong>These originals stay</strong><p>${esc(data.client_rule)}</p></div>` : ''}
    ${data.gaps.length ? `<div class="callout"><strong>Preservation gaps: keep the originals</strong>${data.gaps.map((gap) => `<p>${esc(gap)}</p>`).join('')}</div>` : ''}
  </div>`;
  syncCleanup();
}

const ACCEPTANCES = { visual: 'Looked at', editor: 'Tested in the editor', 'quality-tradeoff': 'Accepted without looking' };
$('accept-kind').addEventListener('change', () => {
  for (const field of document.querySelectorAll('#cleanup-accept-card [data-editor]')) field.hidden = $('accept-kind').value !== 'editor';
});
$('accept-submit-btn').addEventListener('click', async () => {
  const outputRoot = state.cleanupRoot;
  try {
    const data = await apiPost('/api/cleanup/accept', {
      output_root: outputRoot,
      kind: $('accept-kind').value,
      decision: $('accept-decision').value,
      reviewer: $('accept-reviewer').value.trim(),
      editor: $('accept-editor').value.trim(),
      project_copy: $('accept-project-copy').value.trim(),
      note: $('accept-note').value.trim(),
    });
    renderCleanupState(data.inspection);
    showToast('Acceptance decision recorded.');
    projects.changed();
  } catch (err) {
    showToast(err.message);
  }
});

async function previewCleanup() {
  const outputRoot = state.cleanupRoot;
  try {
    const data = await apiPost('/api/cleanup/preview', { output_root: outputRoot });
    state.cleanupPreview = data;
    state.cleanupSelected = new Set();
    $('cleanup-preview-card').hidden = false;
    $('cleanup-preview-meta').textContent = `${plural(data.eligible.length, 'original')} eligible, ${fmtBytes(data.total_source_bytes)} in total. Tick the ones to delete; nothing is ticked for you.`;
    $('cleanup-open-dialog-btn').disabled = true;
    $('cleanup-selected-note').textContent = 'Nothing selected.';
    syncCleanup();
    if (!data.eligible.length) {
      $('cleanup-eligible-list').innerHTML = '<div class="empty">Nothing is eligible yet. Accept the copies in the Check step, then preview again.</div>';
      return;
    }
    $('cleanup-eligible-list').innerHTML = `<table>
      <thead><tr><th scope="col" class="col-pick">Delete</th><th scope="col">Original</th><th scope="col">Verified archive copy</th><th scope="col" class="num">Reclaim</th></tr></thead>
      <tbody>
        ${data.eligible
          .map(
            (item, idx) => `<tr>
              <td><input type="checkbox" data-clean-idx="${idx}" aria-label="Select ${esc(item.source)} for deletion"></td>
              <td class="wrap">${esc(item.source)}</td>
              <td class="wrap">${esc(item.output)}</td>
              <td class="num">${esc(fmtBytes(item.source_bytes))}</td>
            </tr>`,
          )
          .join('')}
      </tbody>
    </table>`;
    $('cleanup-eligible-list').querySelectorAll('[data-clean-idx]').forEach((input) => {
      input.addEventListener('change', () => {
        const src = data.eligible[Number(input.dataset.cleanIdx)].source;
        if (input.checked) state.cleanupSelected.add(src);
        else state.cleanupSelected.delete(src);
        $('cleanup-open-dialog-btn').disabled = state.cleanupSelected.size === 0;
        const bytes = data.eligible
          .filter((item) => state.cleanupSelected.has(item.source))
          .reduce((sum, item) => sum + item.source_bytes, 0);
        $('cleanup-selected-note').textContent = state.cleanupSelected.size
          ? `${state.cleanupSelected.size} selected · ${fmtBytes(bytes)} to reclaim`
          : 'Nothing selected.';
      });
    });
  } catch (err) {
    showToast(err.message);
  }
}

$('cleanup-open-dialog-btn').addEventListener('click', () => {
  if (!state.cleanupSelected.size || !state.cleanupPreview) return;
  const totalBytes = state.cleanupPreview.eligible
    .filter((item) => state.cleanupSelected.has(item.source))
    .reduce((sum, item) => sum + item.source_bytes, 0);
  $('confirm-delete-summary').textContent = `This will permanently delete ${plural(state.cleanupSelected.size, 'original file')}, reclaiming ${fmtBytes(totalBytes)}. The verified archive copies stay.`;
  $('confirm-delete-binding').textContent = state.cleanupPreview.binding.slice(0, 16);
  $('confirm-delete-input').value = '';
  $('confirm-delete-execute').disabled = true;
  $('confirm-delete-dialog').showModal();
  $('confirm-delete-cancel').focus();
});

$('confirm-delete-input').addEventListener('input', (e) => {
  $('confirm-delete-execute').disabled = e.target.value.trim() !== 'DELETE ORIGINALS';
});
$('confirm-delete-cancel').addEventListener('click', () => $('confirm-delete-dialog').close());
$('confirm-delete-execute').addEventListener('click', async () => {
  try {
    const res = await apiPost('/api/cleanup/execute', {
      output_root: state.cleanupRoot,
      binding: state.cleanupPreview.binding,
      selected_sources: [...state.cleanupSelected],
      reviewed: true,
      confirmation: $('confirm-delete-input').value.trim(),
    });
    $('confirm-delete-dialog').close();
    showToast(`Deleted ${res.deleted.length} original(s).`);
    projects.changed();
    await previewCleanup();
    renderCleanupState(res.inspection);
  } catch (err) {
    showToast(err.message);
  }
});

// SSE live updates.
function connectEvents() {
  const source = new EventSource('/api/events');
  source.onopen = () => {
    $('conn-text').textContent = 'Connected';
    $('conn-badge').dataset.state = 'ok';
  };
  source.onerror = () => {
    $('conn-text').textContent = 'Reconnecting…';
    $('conn-badge').dataset.state = 'warn';
  };
  source.onmessage = async (msg) => {
    try {
      const event = JSON.parse(msg.data);
      projects.event(event);
      if (event.type === 'bench_started' || event.type === 'bench_event') {
        // A late subscriber can miss the start. Never mix another run's trials into this one.
        if (event.type === 'bench_started' || event.run_id !== state.activeRunId) {
          const {run_id, run_dir, depth, budget_minutes} = event;
          if (!run_id || !run_dir || !depth || !Number.isFinite(budget_minutes)) return;
          benchmarkStarted(event, {depth, budget_minutes});
        } else if (!state.benchRunning) {
          state.benchRunning = true;
          syncBench();
        }
        clearOptimization();
        const inner = event.event || {};
        if (inner.type === 'progress') {
          $('bench-progress').hidden = false;
          $('bench-progress-stage').textContent = `Now: ${String(inner.stage || 'working').replaceAll('_', ' ')}`;
          $('bench-progress-meta').textContent = `${plural(inner.completed_trials ?? 0, 'trial')} done · ${fmtDur(inner.elapsed_seconds || 0)} elapsed`;
        } else if (inner.type === 'trial' && inner.trial) {
          if (!state.result) {
            state.result = { status: 'running', config: { depth: state.selectedDepth }, trials: [], preset_pack: null };
          }
          const idx = state.result.trials.findIndex((t) => t.id === inner.trial.id);
          if (idx >= 0) state.result.trials[idx] = inner.trial;
          else state.result.trials.push(inner.trial);
          renderResults();
        } else if (inner.type === 'pack' && inner.preset_pack) {
          if (!state.result) state.result = { status: 'running', config: { depth: state.selectedDepth }, trials: [] };
          state.result.preset_pack = inner.preset_pack;
          renderResults();
        }
      } else if (event.type === 'bench_updated' && state.activeRunId === event.run_id && state.result) {
        // Another tab's refinement broadcasts only the pack, without new trials or checkpoint.
        if (state.result.resume_checkpoint || previousTolerance !== undefined || $('blind-dialog').open) {
          clearOptimization();
          await refreshRun(event.run_id);
        } else {
          state.result.preset_pack = event.preset_pack;
          renderResults();
        }
      } else if (event.type === 'bench_finished') {
        ++benchAction;
        state.benchRunning = false;
        state.packSaved = false;
        state.activeRunDir = event.run_dir ?? (event.run_id === state.activeRunId ? state.activeRunDir : null);
        state.activeRunId = event.run_id;
        state.result = event.result;
        $('bench-start-btn').disabled = false;
        $('bench-stop-btn').hidden = true;
        $('bench-progress').hidden = true;
        renderResults();
        showToast(`Benchmark ${event.status}.`);
      } else if (event.type === 'bench_error') {
        if (event.run_id !== state.activeRunId) return;
        const ticket = beginBenchAction();
        state.benchRunning = false;
        $('bench-start-btn').disabled = false;
        $('bench-stop-btn').hidden = true;
        $('bench-progress').hidden = true;
        syncBench();
        setBenchStatus(event.error || 'Benchmark failed', true);
        showToast(event.error || 'Benchmark failed');
        await refreshRun(event.run_id, ticket);
      } else if (event.type === 'contents_progress') {
        project.progress(event);
      } else if (event.type === 'archive_log') {
        const box = $('archive-log-box');
        box.textContent += `${event.message}\n`;
        box.scrollTop = box.scrollHeight;
      } else if (event.type === 'archive_done') {
        state.archiveRunning = false;
        $('archive-stop-btn').hidden = true;
        $('archive-run-btn').disabled = false;
        $('archive-run-btn').hidden = event.status === 'completed';
        $('archive-progress-title').textContent = `Archive ${event.status}`;
        renderArchiveResult(event.records || []);
        $('archive-to-cleanup-btn').hidden = !event.output_root;
        // The copies changed, so an earlier inspection says nothing about them.
        state.cleanupRoot = null;
        showToast(`Archive job ${event.status}.`);
      }
    } catch {
      // Ignore malformed SSE packets.
    }
  };
}

async function init() {
  renderDepthGrid();
  syncBench();
  syncArchive();
  syncCleanup();
  try {
    const [appState, lib] = await Promise.all([apiGet('/api/state'), apiGet('/api/presets')]);
    state.library = lib;
    renderLibrary();
    const hw = appState.hardware || {};
    const gpuLabel = hw.gpu_names?.length ? hw.gpu_names[0] : 'CPU only';
    const hwText = hw.error
      ? 'Hardware check unavailable'
      : [gpuLabel, hw.cpu, plural(hw.configured?.length || 0, 'encoder')].filter(Boolean).join(' · ');
    $('hw-pill').textContent = hwText;
    $('hw-pill').title = hwText;
    if (appState.archive_running) showRunning(appState.last_archive_status?.job_path);
    stateLoaded.resolve();
    state.benchRunning = appState.bench_running;
    state.activeRunId = appState.active_run_id;
    state.activeRunDir = appState.active_run_dir;
    if (appState.last_result) {
      state.result = appState.last_result;
      if (state.result.bench_notice) {
        $('global-status').style.overflowWrap = 'anywhere';
        setStatus(`${state.result.bench_notice} Output folder: ${state.activeRunDir}`, true);
      }
      renderResults();
    }
    const [path] = boot.initial_paths ?? [];
    const view = boot.initial_view;
    const place = location.hash.slice(2);
    if (path && view === 'bench' && ['', 'bench'].includes(place)) {
      await projects.tab('bench');
      $('bench-path-input').value = path;
      inspectFootage(false);
    } else if (!place) {
      // A reload keeps its own place; only a fresh window follows the command line.
      if (view === 'bench' || view === 'library') await projects.tab(view);
      else if (path && !(await projects.open(path, view === 'cleanup' ? 'check' : view === 'archive' ? 'choose' : 'look', view === 'cleanup'))) openClip(path);
    }
  } catch (err) {
    setStatus(err.message, true);
  }
  connectEvents();
}

init();

import { createMark, defineChart, dot, lineY, mountChart } from '@tanstack/charts';
import { tooltip } from '@tanstack/charts/tooltip';
import { portal } from '@tanstack/charts/tooltip/portal';
import { scaleLinear } from '@tanstack/charts/scales/linear';
import { pareto } from '../report/math.js';

const $ = (id) => document.getElementById(id);
const csrfToken = document.querySelector('meta[name="archivebench-csrf"]')?.getAttribute('content') ?? '';
const boot = JSON.parse($('boot').textContent || '{}');

const esc = (value) =>
  String(value ?? '').replace(/[&<>"']/g, (ch) => ({
    '&': '&amp;',
    '<': '&lt;',
    '>': '&gt;',
    '"': '&quot;',
    "'": '&#39;',
  })[ch]);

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

const seriesColor = (encoder) => {
  const key = codecOf(encoder).toLowerCase().replace('.', '');
  return getComputedStyle(document.documentElement).getPropertyValue(`--series-${key}`).trim() || '#73e0bd';
};

const state = {
  depths: boot.depths || {},
  selectedDepth: 'scout',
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
  el.className = isError ? 'note danger-text' : 'note';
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

// Accessible WAI-ARIA tabs with roving tabindex & Arrow/Home/End keys.
const tabs = ['bench', 'library', 'archive'];
function activateTab(name, focusTab = false) {
  for (const id of tabs) {
    const selected = id === name;
    const tab = $(`tab-${id}`);
    const panel = $(`panel-${id}`);
    tab.setAttribute('aria-selected', String(selected));
    tab.tabIndex = selected ? 0 : -1;
    panel.hidden = !selected;
    if (selected && focusTab) tab.focus();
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

function setArchiveSubmode(mode) {
  const isCleanup = mode === 'cleanup';
  $('mode-archive-btn').setAttribute('aria-pressed', String(!isCleanup));
  $('mode-cleanup-btn').setAttribute('aria-pressed', String(isCleanup));
  $('archive-subpanel').hidden = isCleanup;
  $('cleanup-subpanel').hidden = !isCleanup;
}

$('mode-archive-btn').addEventListener('click', () => setArchiveSubmode('archive'));
$('mode-cleanup-btn').addEventListener('click', () => setArchiveSubmode('cleanup'));

$('theme-toggle').addEventListener('click', () => {
  const light = document.documentElement.classList.toggle('light');
  try {
    localStorage.setItem('archivebench-theme', light ? 'light' : 'dark');
  } catch {
    // Ignore storage quota errors in private browsing.
  }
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
      list.innerHTML = '<div class="empty-state">No folders or video clips here.</div>';
      return;
    }
    list.innerHTML = data.entries
      .map((entry, idx) => {
        const meta = entry.type === 'file' ? `<span class="note tabular">${esc(fmtBytes(entry.size_bytes))}</span>` : '<span class="note">Folder</span>';
        return `<div class="fs-item">
          <button type="button" class="linkish" data-fs-idx="${idx}">${entry.type === 'dir' ? '▸ ' : ''}${esc(entry.name)}</button>
          <div class="row">${meta}${
          entry.type === 'file'
            ? `<button type="button" data-fs-pick="${idx}">Select</button>`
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

// Depth selector.
function renderDepthGrid() {
  const descriptions = {
    scout: 'Fast anchor scan · balanced effort · 1 scene',
    quick: 'Anchors + 1-shot curve fit · 1 scene',
    standard: 'Adds fast/compact effort + up to 3 scenes',
    thorough: 'Full VMAF + SSIM + fresh holdout validation',
  };
  const order = ['scout', 'quick', 'standard', 'thorough'];
  $('depth-grid').innerHTML = order
    .map((key) => {
      const cfg = state.depths[key] || { label: key, budget_minutes: 5 };
      return `<button type="button" class="depth-card" data-depth="${esc(key)}" aria-pressed="${state.selectedDepth === key}">
        <strong>${esc(cfg.label)} · ~${esc(cfg.budget_minutes)} min</strong>
        <span>${esc(descriptions[key] || '')}</span>
      </button>`;
    })
    .join('');
  $('depth-grid').querySelectorAll('[data-depth]').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.selectedDepth = btn.dataset.depth;
      const cfg = state.depths[state.selectedDepth];
      if (cfg) $('bench-budget').value = String(cfg.budget_minutes);
      renderDepthGrid();
    });
  });
}

// Workspace 1: Find Presets.
function parsePaths(raw) {
  return raw
    .split(/\r?\n/)
    .map((line) => line.trim().replace(/^"(.*)"$/, '$1'))
    .filter(Boolean);
}

async function inspectFootage(probe = false) {
  const paths = parsePaths($('bench-path-input').value);
  if (!paths.length) {
    showToast('Choose a clip or folder first.');
    return;
  }
  setStatus(probe ? 'Running bounded synthetic encode probes…' : 'Inspecting footage and hardware matrix…');
  try {
    const matrix = await apiPost('/api/matrix', { paths, probe });
    state.matrix = matrix;
    if (!state.selectedEncoders.size) {
      const hwFirst = matrix.encoders.map((e) => e.encoder);
      for (const enc of hwFirst.slice(0, 4)) state.selectedEncoders.add(enc);
    }
    renderMatrix();
    renderClipsSummary();
    setStatus(`Inspected ${matrix.clips.length} clip(s).`);
    if (!state.scenes.length) {
      await loadSuggestedScenes();
    }
  } catch (err) {
    setStatus(err.message, true);
    showToast(err.message);
  }
}

async function loadSuggestedScenes() {
  const paths = parsePaths($('bench-path-input').value);
  if (!paths.length) return;
  setStatus('Suggesting distinct sample scenes…');
  try {
    const count = state.selectedDepth === 'standard' || state.selectedDepth === 'thorough' ? 3 : 3;
    const data = await apiPost('/api/scenes', { paths, count, sample_seconds: 5.0 });
    state.scenes = data.scenes.map((scene, idx) => ({
      ...scene,
      enabled: idx === 0,
    }));
    renderScenes();
    setStatus(`Suggested ${state.scenes.length} scene(s). Toggle scenes to include.`);
  } catch (err) {
    setStatus(err.message, true);
  }
}

function renderClipsSummary() {
  const box = $('bench-clips-summary');
  if (!state.matrix?.clips?.length) {
    box.innerHTML = '';
    return;
  }
  const pills = state.matrix.clips.map(
    (c) => `<span class="badge">${esc(c.name)} · ${esc(c.width)}×${esc(c.height)} · ${esc(c.pix_fmt)} · ${esc(fmtDur(c.duration))}</span>`,
  );
  box.innerHTML = `<div class="row">${pills.join('')}</div>`;
}

function renderScenes() {
  const grid = $('bench-scenes');
  if (!state.scenes.length) {
    grid.innerHTML = '';
    return;
  }
  grid.innerHTML = state.scenes
    .map(
      (scene, idx) => `<article class="scene-card ${scene.enabled ? 'selected' : ''}">
        ${
          scene.thumbnail
            ? `<img class="scene-thumb" src="${esc(scene.thumbnail)}" alt="Thumbnail for ${esc(scene.label)}">`
            : '<div class="scene-thumb empty">No preview</div>'
        }
        <div class="scene-body">
          <label class="check">
            <input type="checkbox" data-scene-enable="${idx}" ${scene.enabled ? 'checked' : ''}>
            <strong>${esc(scene.role)}</strong>
          </label>
          <span class="note">${esc(scene.label)}</span>
          <div class="scene-inputs">
            <label class="field">Start (s)
              <input type="number" min="0" step="0.1" data-scene-start="${idx}" value="${esc(scene.start)}">
            </label>
            <label class="field">Len (s)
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
      renderScenes();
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
}

function renderMatrix() {
  const m = state.matrix;
  if (!m) return;
  const banner = $('matrix-422-banner');
  if (m.has_422) {
    banner.hidden = false;
    banner.textContent =
      '4:2:2 footage detected: GPU encoders and SVT-AV1 may be excluded in Match source. Opt into "10-bit 4:2:0 original" below to unlock hardware encoding explicitly.';
  } else {
    banner.hidden = true;
  }

  const allEncoders = m.encoders;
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
  if (filterBtn) {
    filterBtn.setAttribute('aria-pressed', String(state.matrixHideUnsupported));
    filterBtn.textContent = state.matrixHideUnsupported && hiddenCount > 0
      ? `Show all encoders (${allEncoders.length})`
      : 'Hide unsupported / unprobed';
  }
  const statusBadge = (status) => {
    if (status === 'verified') return '<span class="badge ok">Verified</span>';
    if (status === 'candidate') return '<span class="badge info">Candidate</span>';
    if (status === 'unsupported') return '<span class="badge danger">Unsupported</span>';
    return '<span class="badge warn">Needs probe</span>';
  };

  $('matrix-container').innerHTML = `<div class="table-wrap">
    <table class="matrix-table">
      <thead>
        <tr>
          <th>Format lane</th>
          ${encoders
            .map(
              (enc) => `<th>
                <label class="check">
                  <input type="checkbox" data-enc-toggle="${esc(enc.encoder)}" ${state.selectedEncoders.has(enc.encoder) ? 'checked' : ''}>
                  <span>${esc(enc.encoder)}<br><span class="note">${enc.hardware ? 'GPU' : 'CPU'} · ${esc(enc.codec.toUpperCase())}</span></span>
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
              <td>
                <label class="check">
                  <input type="checkbox" data-lane-toggle="${esc(lane.id)}" ${state.selectedLanes.has(lane.id) ? 'checked' : ''}>
                  <span><strong>${esc(lane.label)}</strong>${lane.recommended_opt_in ? ' <span class="badge warn">Opt-in GPU</span>' : ''}<br><span class="note">${esc(lane.note)}</span></span>
                </label>
              </td>
              ${encoders
                .map((enc) => {
                  const cell = cellMap.get(`${lane.id}::${enc.encoder}`);
                  return `<td title="${esc(cell?.reason || '')}">${statusBadge(cell?.status || 'unknown')}</td>`;
                })
                .join('')}
            </tr>`,
          )
          .join('')}
      </tbody>
    </table>
  </div>`;

  $('matrix-container').querySelectorAll('[data-lane-toggle]').forEach((input) => {
    input.addEventListener('change', () => {
      if (input.checked) state.selectedLanes.add(input.dataset.laneToggle);
      else state.selectedLanes.delete(input.dataset.laneToggle);
    });
  });
  $('matrix-container').querySelectorAll('[data-enc-toggle]').forEach((input) => {
    input.addEventListener('change', () => {
      if (input.checked) state.selectedEncoders.add(input.dataset.encToggle);
      else state.selectedEncoders.delete(input.dataset.encToggle);
    });
  });
}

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
    .map(({ path, label, start, seconds }) => ({ path, label, start, seconds }));
}

async function startBenchmark(depthOverride = null, upgrade = false) {
  const depth = depthOverride || state.selectedDepth;
  const variants = selectedVariantsPayload();
  const samples = selectedSamplesPayload();
  if (!upgrade && (!variants.length || !samples.length)) {
    showToast('Select at least one scene and one format lane first.');
    return;
  }
  const body = {
    depth,
    budget_minutes: Number($('bench-budget').value) || state.depths[depth]?.budget_minutes || 5,
    variants: variants.length ? variants : undefined,
    samples: samples.length ? samples : undefined,
    encoders: state.selectedEncoders.size ? [...state.selectedEncoders] : undefined,
  };
  if (upgrade && state.activeRunDir) body.run_dir = state.activeRunDir;
  try {
    const endpoint = upgrade ? '/api/bench/upgrade' : '/api/bench/start';
    const data = await apiPost(endpoint, body);
    state.activeRunId = data.run_id;
    state.activeRunDir = data.run_dir;
    state.benchRunning = true;
    $('bench-start-btn').disabled = true;
    $('bench-stop-btn').hidden = false;
    $('bench-progress').hidden = false;
    $('bench-progress-stage').textContent = `Running ${depth} benchmark…`;
    $('bench-progress-meta').textContent = '';
    setStatus(`Benchmark (${depth}) started.`);
  } catch (err) {
    setStatus(err.message, true);
    showToast(err.message);
  }
}

$('bench-start-btn').addEventListener('click', () => startBenchmark(null, false));
$('bench-stop-btn').addEventListener('click', async () => {
  await apiPost('/api/bench/stop');
  showToast('Stop requested; finishing current encode cleanly.');
});
$('upgrade-quick-btn').addEventListener('click', () => startBenchmark('quick', true));
$('upgrade-standard-btn').addEventListener('click', () => startBenchmark('standard', true));
$('upgrade-thorough-btn').addEventListener('click', () => startBenchmark('thorough', true));

function renderLiveCharts() {
  const result = state.result;
  if (!result?.trials?.length) return;
  const rows = result.trials.filter((t) => (t.stage || 'tuning') === 'tuning').map((t) => ({
    ...t,
    mib: t.bytes / 1024 ** 2,
  }));
  if (!rows.length) return;
  const style = getComputedStyle(document.documentElement);
  const theme = {
    foreground: style.getPropertyValue('--fg').trim(),
    background: style.getPropertyValue('--bg').trim(),
    muted: style.getPropertyValue('--muted').trim(),
    grid: style.getPropertyValue('--line').trim(),
  };

  for (const [id, xKey, yKey, xLabel, yLabel] of [
    ['live-time-chart', 'mib', 'encode_seconds', 'Size (MiB)', 'Encode time (s)'],
    ['live-quality-chart', 'mib', 'vmaf', 'Size (MiB)', 'VMAF'],
  ]) {
    const frontier = pareto(
      rows,
      yKey === 'vmaf' ? [[xKey, 1], [yKey, -1]] : [[xKey, 1], [yKey, 1]],
    ).sort((a, b) => a[xKey] - b[xKey]);
    const marks = [
      createMark(() => ({
        id: 'hint-corner',
        channels: {},
        render: ({ chart }) => ({
          nodes: [
            {
              kind: 'rect',
              key: 'hint-corner',
              x: chart.x,
              y: chart.y + (yKey === 'vmaf' ? 0 : chart.height / 2),
              width: chart.width / 2,
              height: chart.height / 2,
              style: { fill: 'var(--accent)', fillOpacity: 0.08 },
            },
          ],
        }),
      })),
    ];
    if (frontier.length > 1) {
      marks.push(lineY(frontier, { x: xKey, y: yKey, stroke: theme.foreground, strokeWidth: 1.2 }));
    }
    const encs = [...new Set(rows.map((r) => r.encoder))];
    for (const enc of encs) {
      marks.push(
        dot(
          rows.filter((r) => r.encoder === enc),
          { x: xKey, y: yKey, r: 6, fill: seriesColor(enc), stroke: theme.foreground, strokeWidth: 1 },
        ),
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
          const d = pts[0]?.datum;
          if (!d?.encoder) return { title: '', rows: [] };
          return {
            title: `${d.encoder} (${d.effort || 'balanced'}) Q${d.quality}`,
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
      height: 280,
      ariaLabel: `${yLabel} vs ${xLabel}`,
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
  $('bench-results-meta').textContent = `Status: ${String(result.status).replaceAll('_', ' ')} · Depth: ${result.config?.depth || 'quick'} · ${trials.length} trial(s) · ${result.validation_status || 'measured starting points'}`;

  // Populate refine selectors.
  const variants = [...new Set(trials.map((t) => t.variant))];
  const encoders = [...new Set(trials.map((t) => t.encoder))];
  $('refine-variant').innerHTML = variants.map((v) => `<option value="${esc(v)}">${esc(v)}</option>`).join('');
  $('refine-encoder').innerHTML = encoders.map((e) => `<option value="${esc(e)}">${esc(e)}</option>`).join('');

  // Preset Pack cards.
  const slots = result.preset_pack?.slots || [];
  if (!slots.length) {
    $('pack-grid').innerHTML = '<div class="empty-state">Preset Pack appears once trials complete.</div>';
  } else {
    $('pack-grid').innerHTML = slots
      .map(
        (slot) => `<article class="pack-card ${slot.met_tier ? '' : 'fallback'}">
          <div class="row" style="justify-content:space-between">
            <label class="check">
              <input type="checkbox" data-slot-id="${esc(slot.id)}" ${state.selectedPackSlots.has(slot.id) ? 'checked' : ''}>
              <strong>${esc(slot.label)}</strong>
            </label>
            <span class="badge ${slot.met_tier ? 'ok' : 'warn'}">${slot.met_tier ? `VMAF ≥ ${slot.target_vmaf}` : 'Fallback'}</span>
          </div>
          <div class="note">${esc(slot.encoder)} · ${esc(slot.effort)} · Q${esc(slot.quality)} · ${esc(slot.pixel_format)}</div>
          <div class="pack-metric-row"><span>Weakest VMAF</span><strong>${esc(fmtNum(slot.vmaf))}</strong></div>
          <div class="pack-metric-row"><span>Est. saving</span><strong>${slot.estimated_saving_percent != null ? `${esc(slot.estimated_saving_percent)}%` : 'n/a'}</strong></div>
          <div class="pack-metric-row"><span>Encode time</span><strong>${esc(fmtNum(slot.encode_seconds))} s</strong></div>
          <div class="note">${esc(slot.evidence_status)} · ${esc(slot.note)}</div>
        </article>`,
      )
      .join('');
    $('pack-grid').querySelectorAll('[data-slot-id]').forEach((input) => {
      input.addEventListener('change', () => {
        if (input.checked) state.selectedPackSlots.add(input.dataset.slotId);
        else state.selectedPackSlots.delete(input.dataset.slotId);
      });
    });
  }

  // Trials table.
  $('bench-trials-body').innerHTML = trials
    .map(
      (t) => `<tr>
        <td>${esc(t.variant_label || t.variant)}</td>
        <td>${esc(t.sample)}</td>
        <td>${esc(t.encoder)}</td>
        <td>${esc(t.effort || 'balanced')}</td>
        <td class="num">${esc(t.quality)}</td>
        <td class="num">${esc(fmtNum(t.vmaf))}</td>
        <td class="num">${t.ssim != null ? esc(fmtNum(t.ssim, 4)) : '—'}</td>
        <td class="num">${esc(fmtNum(t.bytes / 1024 ** 2))}</td>
        <td class="num">${esc(fmtNum(t.encode_seconds))}</td>
        <td><span class="badge">${esc(t.cache_hit || 'miss')}</span></td>
        <td><button type="button" data-review-trial="${esc(t.id)}">Inspect stills</button></td>
      </tr>`,
    )
    .join('');
  $('bench-trials-body').querySelectorAll('[data-review-trial]').forEach((btn) => {
    btn.addEventListener('click', () => openReviewDialog(btn.dataset.reviewTrial));
  });

  renderLiveCharts();
}

$('save-pack-btn').addEventListener('click', async () => {
  const slots = [...state.selectedPackSlots];
  if (!slots.length) {
    showToast('Select at least one Preset Pack slot to save.');
    return;
  }
  try {
    const res = await apiPost('/api/presets/save-pack', {
      preset_pack: state.result?.preset_pack,
      slots,
    });
    state.library = res.library;
    renderLibrary();
    showToast(`Saved ${res.saved.length} preset(s) to library.`);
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
  try {
    const res = await apiPost('/api/bench/refine', {
      run_dir: state.activeRunDir,
      variant,
      encoder,
      effort,
      quality: qRaw === '' ? null : Number(qRaw),
      target_vmaf: qRaw === '' ? target : null,
    });
    state.activeRunId = res.run_id;
    state.result = res.result;
    renderResults();
    showToast(res.note || `Added Q${res.quality} measurement.`);
  } catch (err) {
    showToast(err.message);
  }
});

async function openReviewDialog(trialId) {
  $('review-dialog-meta').textContent = `Generating native comparison stills for ${trialId}…`;
  $('review-body').innerHTML = '<p class="note">Please wait…</p>';
  $('review-dialog').showModal();
  try {
    const data = await apiPost('/api/bench/review-prepare', { trial_id: trialId, run_dir: state.activeRunDir });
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
      <label class="field" style="margin-top:10px">Original / Encoded divider
        <input id="modal-wipe-range" type="range" min="0" max="100" value="50">
      </label>
      <div class="row" style="margin-top:12px">
        <button type="button" id="review-accept-btn" class="primary">Record visual accept</button>
        <button type="button" id="review-reject-btn" class="danger">Record visual reject</button>
      </div>`;
    $('modal-wipe-range').addEventListener('input', (e) => {
      $('modal-wipe-orig').style.clipPath = `inset(0 ${100 - Number(e.target.value)}% 0 0)`;
    });
    const record = async (decision) => {
      await apiPost('/api/bench/review-record', {
        trial_id: trialId,
        decision,
        reviewer: 'User',
        note: `Recorded from Web UI stills review (${decision}).`,
        method: 'browser',
      });
      showToast(`Recorded visual ${decision} for ${trialId}.`);
      $('review-dialog').close();
    };
    $('review-accept-btn').addEventListener('click', () => record('accept').catch((e) => showToast(e.message)));
    $('review-reject-btn').addEventListener('click', () => record('reject').catch((e) => showToast(e.message)));
  } catch (err) {
    $('review-body').innerHTML = `<p class="danger-text">${esc(err.message)}</p>`;
  }
}

$('review-close-btn').addEventListener('click', () => $('review-dialog').close());

// Workspace 2: Preset Library.
async function refreshLibrary() {
  state.library = await apiGet('/api/presets');
  renderLibrary();
}

function renderPresetCard(preset, allowDelete) {
  return `<article class="preset-card">
    <div>
      <strong>${esc(preset.name)}</strong>
      <p class="note">${esc(preset.description)}</p>
    </div>
    <div class="preset-meta">
      <span class="badge">${esc(preset.encoder)}</span>
      <span class="badge">${esc(preset.hardware)}</span>
      <span class="badge">${esc(preset.effort)}</span>
      <span class="badge">Q${esc(preset.quality)}</span>
      <span class="badge">${esc(preset.pixel_format)}</span>
      <span class="badge ${preset.measurement_status === 'validated' ? 'ok' : 'warn'}">${esc(preset.measurement_status)}</span>
    </div>
    <div class="row">
      <button type="button" class="primary" data-use-preset="${esc(preset.path)}">Use for Archive →</button>
      ${
        allowDelete
          ? `<button type="button" class="ghost" data-del-preset="${esc(preset.path)}" data-del-name="${esc(preset.name)}">Delete</button>`
          : ''
      }
    </div>
  </article>`;
}

function renderLibrary() {
  $('library-dir-note').textContent = `Library folder: ${state.library.preset_directory}`;
  $('user-presets-grid').innerHTML = state.library.user.length
    ? state.library.user.map((p) => renderPresetCard(p, true)).join('')
    : '<div class="empty-state">No saved user presets yet. Run a benchmark in Find Presets or import a JSON file.</div>';
  $('starter-presets-grid').innerHTML = state.library.starters
    .map((p) => renderPresetCard(p, false))
    .join('');

  document.querySelectorAll('[data-use-preset]').forEach((btn) => {
    btn.addEventListener('click', () => {
      syncArchivePresetDropdown(btn.dataset.usePreset);
      setArchiveSubmode('archive');
      activateTab('archive');
    });
  });
  document.querySelectorAll('[data-del-preset]').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.pendingDeletePreset = btn.dataset.delPreset;
      $('confirm-preset-summary').textContent = `Delete "${btn.dataset.delName}" from your preset library?`;
      $('confirm-preset-dialog').showModal();
    });
  });
  syncArchivePresetDropdown();
}

function syncArchivePresetDropdown(selectedPath = null) {
  const select = $('archive-preset-select');
  const current = selectedPath || select.value;
  const all = [...state.library.user, ...state.library.starters];
  select.innerHTML = all
    .map(
      (p) =>
        `<option value="${esc(p.path)}" ${p.path === current ? 'selected' : ''}>${esc(p.source === 'user' ? '[Saved]' : '[Starter]')} ${esc(p.name)} (${esc(p.encoder)} Q${esc(p.quality)})</option>`,
    )
    .join('');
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

// Workspace 3: Archive & Cleanup.
$('archive-browse-btn').addEventListener('click', () =>
  openFsDialog((picked) => {
    $('archive-source-input').value = picked;
    scanArchive();
  }),
);
$('archive-scan-btn').addEventListener('click', () => scanArchive());

async function scanArchive() {
  const paths = parsePaths($('archive-source-input').value);
  if (!paths.length) {
    showToast('Enter a source folder or clip path.');
    return;
  }
  try {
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

function renderArchiveFiles() {
  const scan = state.archiveScan;
  const wrap = $('archive-files-wrap');
  if (!scan?.files?.length) {
    wrap.innerHTML = '<div class="empty-state">No eligible clips found.</div>';
    return;
  }
  wrap.innerHTML = `<p class="note">${scan.files.length} clip(s) · ${esc(fmtBytes(scan.total_bytes))} · ${esc(fmtDur(scan.total_duration))}${scan.estimated_label ? ` · est. encode ${esc(scan.estimated_label)}` : ''}</p>
    <div class="table-wrap" style="margin-top:8px">
      <table>
        <thead><tr><th>Include</th><th>Clip</th><th class="num">Size</th><th class="num">Duration</th></tr></thead>
        <tbody>
          ${scan.files
            .map(
              (f, idx) => `<tr>
                <td><input type="checkbox" data-arch-idx="${idx}" ${state.archiveSelected.has(f.relative) ? 'checked' : ''} aria-label="Include ${esc(f.relative)}"></td>
                <td>${esc(f.relative)}</td>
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
      policies: {
        container: $('archive-container').value,
        timecode_mode: $('archive-timecode').value,
        data_mode: $('archive-data').value,
        audio_mode: $('archive-audio').value,
      },
    });
    state.archivePreflight = res;
    $('archive-preflight-card').hidden = false;
    $('archive-accept-suitability').checked = false;
    const needSuitability = res.suitability?.status === 'acceptance-required';
    $('archive-suitability-box').hidden = !needSuitability;
    $('archive-run-btn').disabled = needSuitability;
    $('archive-preflight-summary').textContent = `Job saved at ${res.job_path}. Ready to encode: ${res.summary?.encode?.files ?? 0}; keep original: ${res.summary?.keep?.files ?? 0}.`;
    $('archive-preflight-body').innerHTML = (res.files || [])
      .map(
        (f) => `<tr>
          <td>${esc(f.relative)}</td>
          <td><span class="badge ${f.action === 'encode' ? 'ok' : 'warn'}">${esc(f.action)}</span></td>
          <td>${esc(f.compatibility || (f.gaps || []).join('; '))}</td>
          <td class="num">${f.estimates?.encode_seconds != null ? esc(fmtDur(f.estimates.encode_seconds)) : '—'}</td>
        </tr>`,
      )
      .join('');
    setStatus('Preflight complete.');
  } catch (err) {
    setStatus(err.message, true);
    showToast(err.message);
  }
});

$('archive-accept-suitability').addEventListener('change', (e) => {
  $('archive-run-btn').disabled = !e.target.checked;
});

$('archive-run-btn').addEventListener('click', async () => {
  if (!state.archivePreflight?.job_path) return;
  try {
    await apiPost('/api/archive/run', {
      job_path: state.archivePreflight.job_path,
      accept_uncertain_suitability: $('archive-accept-suitability').checked,
    });
    state.archiveRunning = true;
    $('archive-run-btn').disabled = true;
    $('archive-stop-btn').hidden = false;
    $('archive-progress').hidden = false;
    $('archive-progress-title').textContent = 'Archiving verified copies…';
    $('archive-log-box').textContent = '';
  } catch (err) {
    showToast(err.message);
  }
});

$('archive-stop-btn').addEventListener('click', async () => {
  await apiPost('/api/archive/stop');
  showToast('Stop requested after current file.');
});

// Cleanup sub-panel.
$('cleanup-browse-btn').addEventListener('click', () =>
  openFsDialog((picked) => {
    $('cleanup-output-input').value = picked;
    inspectCleanup();
  }),
);
$('cleanup-inspect-btn').addEventListener('click', () => inspectCleanup());
$('cleanup-preview-btn').addEventListener('click', () => previewCleanup());

async function inspectCleanup() {
  const outputRoot = $('cleanup-output-input').value.trim();
  if (!outputRoot) return;
  try {
    const data = await apiPost('/api/cleanup/inspect', { output_root: outputRoot });
    state.cleanupInspection = data;
    renderCleanupState(data);
    $('cleanup-accept-card').hidden = !data.mapping.length;
  } catch (err) {
    showToast(err.message);
  }
}

function renderCleanupState(data) {
  const att = data.attestations || {};
  const statusPill = (kind) => {
    const rec = att[kind];
    if (!rec || rec.binding !== data.binding) return `<span class="badge">${esc(kind)}: none</span>`;
    return `<span class="badge ${rec.decision === 'accept' ? 'ok' : 'danger'}">${esc(kind)}: ${esc(rec.decision)}</span>`;
  };
  $('cleanup-state-box').innerHTML = `
    <div class="row" style="margin-bottom:8px">
      ${statusPill('visual')}
      ${statusPill('editor')}
      ${statusPill('quality-tradeoff')}
      <span class="badge info">${data.eligible.length} eligible for deletion</span>
    </div>
    <p class="note">Verified mappings: ${data.mapping.length}. ${esc(data.caveat || '')}</p>
    ${data.gaps.length ? `<div class="banner" style="margin-top:8px">${data.gaps.map(esc).join('<br>')}</div>` : ''}
  `;
}

$('accept-submit-btn').addEventListener('click', async () => {
  const outputRoot = $('cleanup-output-input').value.trim();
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
    state.cleanupInspection = data.inspection;
    renderCleanupState(data.inspection);
    showToast('Acceptance decision recorded.');
  } catch (err) {
    showToast(err.message);
  }
});

async function previewCleanup() {
  const outputRoot = $('cleanup-output-input').value.trim();
  if (!outputRoot) return;
  try {
    const data = await apiPost('/api/cleanup/preview', { output_root: outputRoot });
    state.cleanupPreview = data;
    state.cleanupSelected = new Set();
    $('cleanup-preview-card').hidden = false;
    $('cleanup-preview-meta').textContent = `${data.eligible.length} eligible original(s) (${fmtBytes(data.total_source_bytes)}). Select items explicitly before confirming deletion.`;
    $('cleanup-open-dialog-btn').disabled = true;
    if (!data.eligible.length) {
      $('cleanup-eligible-list').innerHTML = '<div class="empty-state">No originals are currently eligible for deletion. Record required acceptance first.</div>';
      return;
    }
    $('cleanup-eligible-list').innerHTML = `<table>
      <thead><tr><th>Delete</th><th>Original</th><th>Verified archive</th><th class="num">Reclaim</th></tr></thead>
      <tbody>
        ${data.eligible
          .map(
            (item, idx) => `<tr>
              <td><input type="checkbox" data-clean-idx="${idx}" aria-label="Select ${esc(item.source)} for deletion"></td>
              <td>${esc(item.source)}</td>
              <td>${esc(item.output)}</td>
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
  $('confirm-delete-summary').textContent = `This will permanently delete ${state.cleanupSelected.size} original file(s), reclaiming ${fmtBytes(totalBytes)}. Verified archive copies remain intact.`;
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
      output_root: $('cleanup-output-input').value.trim(),
      binding: state.cleanupPreview.binding,
      selected_sources: [...state.cleanupSelected],
      reviewed: true,
      confirmation: $('confirm-delete-input').value.trim(),
    });
    $('confirm-delete-dialog').close();
    showToast(`Deleted ${res.deleted.length} original(s).`);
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
    $('conn-badge').textContent = 'Connected';
    $('conn-badge').className = 'badge ok';
  };
  source.onerror = () => {
    $('conn-badge').textContent = 'Reconnecting…';
    $('conn-badge').className = 'badge warn';
  };
  source.onmessage = (msg) => {
    try {
      const event = JSON.parse(msg.data);
      if (event.type === 'bench_event') {
        const inner = event.event || {};
        if (inner.type === 'progress') {
          $('bench-progress').hidden = false;
          $('bench-progress-stage').textContent = `Stage: ${inner.stage || 'working'}`;
          $('bench-progress-meta').textContent = `${inner.completed_trials ?? 0} trial(s) · ${fmtNum(inner.elapsed_seconds || 0, 1)}s elapsed`;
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
      } else if (event.type === 'bench_finished') {
        state.benchRunning = false;
        state.activeRunId = event.run_id;
        state.result = event.result;
        $('bench-start-btn').disabled = false;
        $('bench-stop-btn').hidden = true;
        $('bench-progress').hidden = true;
        renderResults();
        showToast(`Benchmark ${event.status}.`);
      } else if (event.type === 'bench_error') {
        state.benchRunning = false;
        $('bench-start-btn').disabled = false;
        $('bench-stop-btn').hidden = true;
        $('bench-progress').hidden = true;
        setStatus(event.error || 'Benchmark failed', true);
        showToast(event.error || 'Benchmark failed');
      } else if (event.type === 'archive_log') {
        const box = $('archive-log-box');
        box.textContent += `${event.message}\n`;
        box.scrollTop = box.scrollHeight;
      } else if (event.type === 'archive_done') {
        state.archiveRunning = false;
        $('archive-stop-btn').hidden = true;
        $('archive-run-btn').disabled = false;
        $('archive-progress-title').textContent = `Archive ${event.status}`;
        if (event.output_root) {
          $('cleanup-output-input').value = event.output_root;
        }
        showToast(`Archive job ${event.status}.`);
      }
    } catch {
      // Ignore malformed SSE packets.
    }
  };
}

async function init() {
  renderDepthGrid();
  try {
    const [appState, lib] = await Promise.all([apiGet('/api/state'), apiGet('/api/presets')]);
    state.library = lib;
    renderLibrary();
    const hw = appState.hardware || {};
    const gpuLabel = hw.gpu_names?.length ? hw.gpu_names[0] : 'CPU only';
    $('hw-pill').textContent = hw.error ? 'Hardware check unavailable' : `${gpuLabel} · ${hw.cpu || ''} (${hw.configured?.length || 0} encoders)`;
    if (appState.last_result) {
      state.activeRunId = appState.active_run_id;
      state.activeRunDir = appState.active_run_dir;
      state.result = appState.last_result;
      renderResults();
    }
    if (boot.initial_view === 'library') activateTab('library');
    else if (boot.initial_view === 'archive') {
      setArchiveSubmode('archive');
      activateTab('archive');
    } else if (boot.initial_view === 'cleanup') {
      setArchiveSubmode('cleanup');
      activateTab('archive');
    }
    if (boot.initial_paths?.length) {
      if (boot.initial_view === 'archive') {
        $('archive-source-input').value = boot.initial_paths[0];
        scanArchive();
      } else if (boot.initial_view === 'cleanup') {
        $('cleanup-output-input').value = boot.initial_paths[0];
        inspectCleanup();
      } else {
        $('bench-path-input').value = boot.initial_paths[0];
        inspectFootage(false);
      }
    }
  } catch (err) {
    setStatus(err.message, true);
  }
  connectEvents();
}

init();

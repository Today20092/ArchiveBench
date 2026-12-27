import {esc} from '../report/optimization.js';

const $ = id => document.getElementById(id);
const number = value => Number(value.toPrecision(10)).toString();
const count = (n, label) => `${n} ${label}${n === 1 ? '' : 's'}`;

// An upgrade or refinement can replace measurements without changing the run ID.
export function blindEvidence({identity, config, samples, trials}) {
  return JSON.stringify([identity, config?.variants, samples, trials]);
}

export function blindSummary(summary) {
  if (summary.status === 'invalid') return 'Reset the unreadable local history to start again.';
  if (summary.available === 1) return 'Only one pair is available. Replaying it cannot show whether your preference holds for a different pair. Try a deeper run.';
  if (summary.status === 'conflict') return 'Your choices conflict. There is no reliable tolerance for this scene.';
  if (summary.status === 'tentative' && Number.isFinite(summary.tolerance) && summary.tolerance > 0) {
    return `Tentative tolerance of ${number(summary.tolerance)} VMAF for this scene. Use it across this run’s formats to recalculate your choice. Your floor and saved preferences stay the same.`;
  }
  return 'No reliable tolerance yet. Two different pairs each need at least two “Can’t tell” votes.';
}

export function openBlind(scope, post, apply) {
  const dialog = $('blind-dialog');
  const body = $('blind-body');
  const status = $('blind-status');
  const active = () => dialog.open && dialog.onclose === close;
  const send = (action, data) => post('/api/bench/blind', {...scope, action, ...data});
  const clips = new Map();
  let pending;
  const cancel = session => send('cancel', {session}).catch(() => {});
  function close() {
    if (pending) cancel(pending);
    pending = null;
    clear();
  }
  function clear() {
    body.querySelector('video')?.pause();
    body.replaceChildren();
    clips.forEach(url => URL.revokeObjectURL(url));
    clips.clear();
    status.textContent = '';
  }

  function failure(err) {
    if (!active()) return;
    close();
    status.textContent = err.message;
    $('blind-dialog').querySelector('button').focus();
  }

  async function step(action, data) {
    clear();
    status.textContent = action === 'start' ? 'Lining up the clips…' : 'Checking your comparison…';
    try {
      const result = await send(action, data);
      if (!active()) {
        if (action === 'start') cancel(result.session);
        return;
      }
      status.textContent = '';
      pending = result.session;
      if (action === 'start') return playRound(result);
      if (action === 'apply') {
        dialog.close();
        apply(result.tolerance);
        return;
      }
      showSummary(result, data?.choice);
    } catch (err) {
      failure(err);
    }
  }

  function showSummary(result, choice) {
    const {reveal, revision, rounds, pairs, ties} = result;
    const invalid = result.status === 'invalid';
    const canApply = result.status === 'tentative' && result.tolerance > 0;
    body.innerHTML = `
      ${reveal ? `<h3 tabindex="-1" id="blind-reveal">${choice === 'tie' ? 'You couldn’t tell' : 'You chose ' + choice}</h3>
        ${reveal.settings.map((s, i) => `<p><strong>${i ? 'B' : 'A'}</strong> · ${esc(s.encoder)} ${esc(s.effort)} Q${s.quality} · ${esc(s.variant)} · ${s.vmaf} VMAF</p>`).join('')}
        <p>Gap <strong>${number(reveal.gap)} VMAF</strong> across the full ${number(reveal.seconds)} s tuning scene. Previewed the first ${number(reveal.shown)} s. Scores may use sampled frames.</p>` : ''}
      <h3>Local results</h3>
      ${invalid ? '' : `<p>${count(rounds,'round')} · ${count(pairs,'distinct pair')} · ${count(ties,'tie')}</p>`}
      <p id="blind-summary">${blindSummary(result)}</p>
      <div class="row">
        ${invalid ? '' : `<button id="blind-start" class="${canApply ? '' : 'primary'}">${rounds ? 'Next round' : 'Start round'}</button>`}
        ${canApply ? '<button id="blind-apply" class="primary">Use tolerance</button>' : ''}
      </div>
      <details><summary>How the estimate works</summary>
        <p>We use the smallest positive score gap among pairs you tied at least twice. You need two such pairs. Preferring a lower or equal score, or seeing a difference at or below a tied gap, rules out an estimate.</p>
        <p>Only this run, tuning scene, set of measured clips and purpose count. We keep counts outside the report. The estimate only describes what you could see in these previews.</p>
      </details>
      ${invalid || rounds ? '<button id="blind-reset" class="quiet">Reset these results</button>' : ''}`;
    $('blind-start')?.addEventListener('click', () => step('start', {revision}));
    $('blind-apply')?.addEventListener('click', () => step('apply', {revision}));
    $('blind-reset')?.addEventListener('click', ({currentTarget}) => {
      currentTarget.textContent = 'Confirm reset';
      currentTarget.onclick = () => step('reset', {revision});
    }, {once:true});
    ($('blind-reveal') || $('blind-start') || $('blind-reset')).focus();
  }

  function playRound({session, views}) {
    body.innerHTML = `
      <div class="eye-stage">
        <video id="blind-video" muted loop playsinline aria-label="Blind comparison" style="width:200%;height:100%"></video>
        <span id="blind-tag" class="eye-tag">A</span>
      </div>
      <div class="row">
        <button data-show="A" aria-pressed="true">Show A</button>
        <button data-show="B" aria-pressed="false">Show B</button>
        <button id="blind-play" disabled>Play</button>
        <button id="blind-zoom" aria-pressed="false" disabled>Zoom in</button>
      </div>
      <h3>Which picture do you prefer?</h3>
      <div class="row">
        <button data-vote="A" disabled>Prefer A</button>
        <button data-vote="B" disabled>Prefer B</button>
        <button data-vote="tie" disabled>Can’t tell</button>
      </div>`;
    const video = $('blind-video');
    const play = $('blind-play');
    const zoom = $('blind-zoom');
    const votes = body.querySelectorAll('[data-vote]');
    const selectors = body.querySelectorAll('[data-show]');
    const seen = new Set();
    let confirmed = 0;
    let side = 'A';
    let view = 'normal';
    let since = performance.now();
    const current = () => active() && video.isConnected;
    const fail = () => {
      if (current()) failure(new Error('The preview is unavailable or changed. Reopen the blind test.'));
    };
    selectors.forEach(btn => btn.onclick = () => {
      side = btn.dataset.show;
      since = performance.now();
      selectors.forEach(b => b.setAttribute('aria-pressed', String(b === btn)));
      video.style.transform = side === 'A' ? '' : 'translateX(-50%)';
      $('blind-tag').textContent = side;
    });
    votes.forEach(btn => btn.onclick = () => step('vote', {session, choice:btn.dataset.vote}));
    video.ontimeupdate = async () => {
      if (!current() || document.hidden || video.paused || video.readyState < 2 ||
          performance.now() - since < 200 || seen.has(side)) return;
      seen.add(side);
      try {
        await send('seen', {session, side});
        if (!current()) return;
        if (++confirmed === 2) {
          votes.forEach(button => button.disabled = false);
          status.textContent = 'Both played. Switch back and forth as often as you like.';
        } else status.textContent = `Play ${seen.has('A') ? 'B' : 'A'} before voting.`;
      } catch { fail(); }
    };
    video.onerror = fail;
    video.onplay = () => play.textContent = 'Pause';
    video.onpause = () => play.textContent = 'Play';
    play.onclick = () => video.paused ? video.play().catch(fail) : video.pause();

    async function load(next) {
      zoom.disabled = play.disabled = true;
      try {
        if (!clips.has(next)) {
          const params = new URLSearchParams({run:scope.run_id, session, view:next});
          const res = await fetch('/api/bench/blind-clip?' + params);
          if (!res.ok) throw new Error();
          const blob = await res.blob();
          if (!current()) return;
          clips.set(next, URL.createObjectURL(blob));
        }
        const playing = video.src ? !video.paused : !matchMedia('(prefers-reduced-motion: reduce)').matches;
        const at = video.currentTime;
        const {width, height} = views[next];
        video.parentElement.style.aspectRatio = `${width} / ${height}`;
        video.parentElement.style.width = `min(100%, 42vh * ${width / height})`;
        video.src = clips.get(next);
        video.currentTime = at;
        view = next;
        zoom.setAttribute('aria-pressed', String(view === 'zoom'));
        if (playing) await video.play().catch(() => {});
        zoom.disabled = play.disabled = false;
      } catch { fail(); }
    }
    zoom.onclick = () => load(view === 'zoom' ? 'normal' : 'zoom');
    status.textContent = 'Play both A and B to unlock voting. Switching keeps the same moment.';
    selectors[0].focus();
    load(view);
  }

  dialog.onclose = close;
  $('blind-purpose').textContent = `${$('opt-purpose').selectedOptions[0].text} · One tuning scene in random order`;
  dialog.showModal();
  step('summary');
}

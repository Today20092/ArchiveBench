export function project(trial, sampleSeconds, minutes) {
  const factor = minutes * 60 / sampleSeconds;
  return { ...trial, gib: trial.bytes * factor / 1073741824, minutes: trial.encode_seconds * factor / 60 };
}
export function eligible(rows, target, lowTarget = null, maxMinutes = null) {
  return rows.filter(row => row.complete !== false && Number.isFinite(row.vmaf) && row.vmaf >= target &&
    (row.validation_vmaf == null || (Number.isFinite(row.validation_vmaf) && row.validation_vmaf >= target)) &&
    (lowTarget === null || (Number.isFinite(row.vmaf_p5) && row.vmaf_p5 >= lowTarget)) &&
    (lowTarget === null || row.validation_vmaf == null || (Number.isFinite(row.validation_vmaf_p5) && row.validation_vmaf_p5 >= lowTarget)) &&
    (maxMinutes === null || row.minutes <= maxMinutes));
}
export function smallest(rows, target, lowTarget = null, maxMinutes = null) {
  return eligible(rows, target, lowTarget, maxMinutes).sort((a,b) => a.gib - b.gib || a.bytes - b.bytes)[0] ?? null;
}
export function recommendations(rows, target, lowTarget = null, maxMinutes = null, sampleId = '') {
  return sampleId ? [] : eligible(rows, target, lowTarget, maxMinutes).filter(row => row.evidence_status === 'validated');
}
export const configurationKey = row => JSON.stringify(
  row.effort && row.effort !== 'balanced'
    ? [row.variant ?? 'legacy', row.encoder, row.quality, row.resolution ?? 'original', row.effort]
    : [row.variant ?? 'legacy', row.encoder, row.quality, row.resolution ?? 'original'],
);
export const qualityTargets = result => result.config.target_vmafs ??
  [result.config.quality_floor ?? result.preset_pack?.quality_floor ?? result.config.target_vmaf ?? result.optimization?.quality_floor ?? 95];
export const sameSetting = (a, b) => (a.variant ?? 'legacy') === (b.variant ?? 'legacy') &&
  a.encoder === b.encoder && (a.effort ?? 'balanced') === (b.effort ?? 'balanced') && a.quality === b.quality;

function evidence(result, row, floor) {
  const config = result.config;
  const candidates = result.validation_shortlist?.filter(item => sameSetting(item, row)) ?? [];
  const [candidate] = candidates;
  const frozen = candidate?.targets?.length ? Math.min(...candidate.targets) : result.validation_target;
  const progressive = config.strategy === 'progressive';
  const active = floor ?? result.preset_pack?.quality_floor ?? config.quality_floor;
  const target = config.goal ? Math.max(config.quality_floor, active ?? 0)
    : progressive ? active ?? frozen : Math.max(frozen, floor ?? frozen);
  const winner = result.discovery?.winner;
  const matches = (result.trials ?? []).filter(trial => sameSetting(trial, row));
  const tuning = matches.filter(trial => (trial.stage ?? 'tuning') === 'tuning');
  const validation = matches.filter(trial => trial.stage === 'validation');
  const required = config.validation_samples ?? [];
  const ids = new Set(required.map((_, i) => `validation-${i + 1}`));
  const scored = validation.filter(t => ids.has(t.sample) && Number.isFinite(t.vmaf));
  const coverage = new Set(scored.map(t => t.sample)).size;
  const expected = result.validation_required ?? 0;
  const failures = (result.skipped ?? []).filter(f => ['tuning','validation'].includes(f.stage) && sameSetting(f, row));
  const samples = (result.samples ?? []).filter(s => (s.stage ?? 'tuning') === 'tuning');
  const fresh = (result.samples ?? []).filter(s => s.stage === 'validation');
  const complete = config.samples?.length > 0 && tuning.length === config.samples.length &&
    config.samples.every((_, i) => tuning.some(t => t.sample === `sample-${i + 1}` && Number.isFinite(t.vmaf))) &&
    samples.length === tuning.length && tuning.every(t => samples.some(s => s.id === t.sample)) &&
    !failures.some(f => f.stage === 'tuning');
  let status = 'measured starting point';
  if (config.strategy !== 'fixed') {
    if (!progressive && !candidate) status = 'provisional';
    else if (failures.some(f => f.terminal)) status = 'failed';
    else if (config.goal && (!winner || !sameSetting({variant:config.variants?.[0]?.id, ...winner}, row))) status = 'provisional';
    else if (progressive && (!complete || failures.length || candidate?.evidence_complete === false ||
      (candidate && matches.some(t => (t.subsample ?? 1) !== 1 || t.scoring_backend === 'xpsnr' ||
        (t.resolution ?? 'original') !== (row.resolution ?? 'original'))))) status = 'incomplete';
    else if (!candidate) status = progressive && !expected && config.depth !== 'thorough' ? 'measured starting point' : 'provisional';
    else if (!complete || candidates.length !== 1 || !Number.isFinite(target) || !expected ||
      ids.size !== expected || validation.length !== expected || coverage !== expected ||
      (progressive && (fresh.length !== expected || ![...ids].every(id => fresh.some(s => s.id === id))))) status = 'incomplete';
    else status = [...tuning, ...validation].some(t => t.vmaf < target) ? 'failed' : 'validated';
  }
  return {
    tuning_complete: complete, evidence_status: status,
    validation_target: candidate ? (progressive ? target : frozen) ?? null : null,
    validation_coverage: coverage, validation_expected: expected,
    validation_vmaf: scored.length ? Math.min(...scored.map(t => t.vmaf)) : null,
    validation_vmaf_p5: scored.length && scored.every(t => Number.isFinite(t.vmaf_p5)) ? Math.min(...scored.map(t => t.vmaf_p5)) : null,
  };
}

export function configurations(result, minutes = null, sampleId = '', floor = null) {
  const tuningSamples = result.samples.filter(sample => (sample.stage ?? 'tuning') === 'tuning');
  const samples = sampleId ? tuningSamples.filter(sample => sample.id === sampleId) : tuningSamples;
  const groups = new Map();
  for (const trial of result.trials) {
    if ((trial.stage ?? 'tuning') !== 'tuning') continue;
    if (!samples.some(sample => sample.id === trial.sample)) continue;
    const key = configurationKey(trial);
    if (!groups.has(key)) groups.set(key, new Map());
    groups.get(key).set(trial.sample, trial);
  }
  const expected = sampleId ? 1 : Math.max(samples.length, result.config.samples.length);
  return [...groups].map(([id, group]) => {
    const trials = [...group.values()];
    const seconds = samples.filter(sample => group.has(sample.id)).reduce((sum, sample) => sum + sample.seconds, 0);
    const weakest = [...trials].sort((a,b) => a.vmaf - b.vmaf)[0];
    const total = {...trials[0], id, trials, complete: trials.length === expected && trials.every(t => Number.isFinite(t.vmaf)), coverage: trials.length, expected,
      weakest_sample: weakest.sample, evidence_status:'provisional',
      bytes: trials.reduce((sum, trial) => sum + trial.bytes, 0),
      encode_seconds: trials.reduce((sum, trial) => sum + trial.encode_seconds, 0),
      vmaf: trials.every(t => Number.isFinite(t.vmaf)) ? Math.min(...trials.map(t => t.vmaf)) : null,
      vmaf_p5: trials.every(trial => Number.isFinite(trial.vmaf_p5)) ? Math.min(...trials.map(trial => trial.vmaf_p5)) : null,
      ssim: trials.every(trial => Number.isFinite(trial.ssim)) ? Math.min(...trials.map(trial => trial.ssim)) : null};
    Object.assign(total, evidence(result, total, floor));
    if (!sampleId && result.config.strategy === 'progressive') total.complete = total.tuning_complete;
    const sources = new Map();
    for (const sample of samples) {
      if (!group.has(sample.id)) continue;
      const source = sample.source_id ?? sample.id;
      if (!sources.has(source)) sources.set(source, []);
      sources.get(source).push(sample);
    }
    const knownDurations = samples.every(sample => Number.isFinite(sample.source_seconds) && sample.source_seconds > 0);
    if (!knownDurations) return {...project(total, seconds, minutes ?? 60), projection_basis:'sample-duration extrapolation'};
    let projectedBytes = 0, projectedSeconds = 0, sourceSeconds = 0;
    for (const sections of sources.values()) {
      const duration = sections[0].source_seconds;
      sourceSeconds += duration;
      projectedBytes += duration * sections.reduce((sum, sample) => sum + group.get(sample.id).bytes / sample.seconds, 0) / sections.length;
      projectedSeconds += duration * sections.reduce((sum, sample) => sum + group.get(sample.id).encode_seconds / sample.seconds, 0) / sections.length;
    }
    const factor = minutes === null ? 1 : minutes * 60 / sourceSeconds;
    return {...total, source_seconds:sourceSeconds, projected_bytes:projectedBytes,
      projected_encode_seconds:projectedSeconds, projection_basis:'selected-source video-only projection',
      gib:projectedBytes * factor / 1073741824, minutes:projectedSeconds * factor / 60};
  });
}

export function tradeoff(selected, baseline) {
  return {
    savingPercent: baseline.gib > 0 ? (1 - selected.gib / baseline.gib) * 100 : null,
    timeRatio: baseline.minutes > 0 ? selected.minutes / baseline.minutes : null,
    extraMinutes: selected.minutes - baseline.minutes,
  };
}
export function durationText(minutes) {
  const rounded = Math.round(minutes);
  return rounded >= 60 ? `${Math.floor(rounded/60)}h ${rounded%60}m` : `${minutes < 1 ? minutes.toFixed(1) : rounded} min`;
}
export function pareto(rows, dimensions) {
  return rows.filter(row => !rows.some(other => other !== row &&
    dimensions.every(([key, direction]) => direction * other[key] <= direction * row[key]) &&
    dimensions.some(([key, direction]) => direction * other[key] < direction * row[key])));
}
export function archiveSettings(result, trial, floor = null) {
  const config = result.config;
  const variant = config.variants?.find(variant => variant.id === trial.variant) ?? config;
  const checks = evidence(result, trial, floor);
  return {version:2,type:'archive-settings',encoder:trial.encoder,quality:trial.quality,
    ...(trial.effort && trial.effort !== 'balanced' ? {effort: trial.effort} : {}),
    pixel_format:variant.pixel_format === 'source' ? 'source' : trial.pixel_format,
    resolution:trial.resolution ?? variant.resolution ?? 'original',
    variant:trial.variant ?? 'legacy',variant_label:variant.label ?? 'Single format',
    measured_pixel_format:trial.pixel_format,measured_width:trial.width,measured_height:trial.height,
    minimum_saving:0.1,
    ...Object.fromEntries(['container','data_mode','timecode_mode','minimum_saving']
      .filter(key => Object.hasOwn(config.saved_policy ?? {}, key)).map(key => [key, config.saved_policy[key]])),
    audio_mode:config.audio_mode ?? 'copy',
    drop_audio_tracks:config.drop_audio_tracks ?? [],audio_kbps_per_channel:config.audio_kbps_per_channel ?? 192,
    subtitles:config.subtitles ?? 'copy',attachments:config.attachments ?? 'copy',metadata:config.metadata ?? 'copy',
    benchmark_identity:result.identity,source_sample:trial.sample,vmaf:trial.vmaf,
    evidence_status: checks.evidence_status, evidence_scope: checks.validation_coverage ? 'tuning and validation' : 'tuning',
    validated: checks.evidence_status === 'validated', validation_target: checks.validation_target,
    validation_coverage: checks.validation_coverage, validation_expected: checks.validation_expected,
    validation_vmaf: checks.validation_vmaf};
}

export function archivePreset(result, trial, floor = null) {
  const settings = archiveSettings(result, trial, floor);
  const canonical = value => Array.isArray(value) ? value.map(canonical) : value && typeof value === 'object' ? Object.fromEntries(Object.keys(value).sort().map(key => [key, canonical(value[key])])) : value;
  const samples = result.samples.filter(sample => (sample.stage ?? 'tuning') === 'tuning');
  const hardware = trial.encoder.startsWith('lib') ? 'CPU' : trial.encoder.split('_').at(-1).toUpperCase();
  const environment = Object.fromEntries(['platform','cpu','logical_cpus','nvidia_gpu_driver_memory'].filter(key => result.environment?.[key] != null).map(key => [key,result.environment[key]]));
  for (const key of ['ffmpeg','ffprobe']) {
    const tool = result.tools?.[key] ?? result.environment?.[key];
    if (tool) environment[key] = {version:tool.version,sha256:tool.sha256,...(tool.identity_of && {identity_of:tool.identity_of})};
  }
  const footage = samples.map(sample => Object.fromEntries(['width','height','pix_fmt','fps','color_space','color_transfer','color_primaries'].filter(key => sample.video?.[key] != null).map(key => [key,sample.video[key]])));
  const codecName = trial.preset_codec ?? (trial.encoder.includes('265') || trial.encoder.includes('hevc') ? 'HEVC' : trial.encoder.includes('av1') || trial.encoder === 'librav1e' ? 'AV1' : trial.encoder.includes('264') ? 'H.264' : 'VP9');
  const measured = result.trials.filter(row => configurationKey(row) === configurationKey(trial));
  const reviews = (result.visual_reviews ?? []).filter(review => measured.some(row => row.id === review.trial));
  const visualStatus = reviews.some(review => review.status === 'current' && review.decision === 'reject') ? 'rejected-sections' : reviews.some(review => review.status === 'current' && review.decision === 'accept') ? 'reviewed-sections' : reviews.length ? 'invalid' : 'unreviewed';
  const row = configurations(result).find(row => configurationKey(row) === configurationKey(trial));
  const seconds = samples.filter(sample => measured.some(row => row.sample === sample.id)).reduce((sum,sample)=>sum+sample.seconds,0);
  const rates = seconds > 0 && row ? {video_bytes_per_second:row.bytes/seconds,encode_seconds_per_second:row.encode_seconds/seconds} : {};
  const description = `${codecName} using ${trial.encoder} (${hardware}), quality control ${trial.quality}: measured ${row?.bytes ?? trial.bytes} video bytes and ${row?.encode_seconds ?? trial.encode_seconds} encode seconds across ${seconds} sampled seconds, weakest VMAF ${row?.vmaf ?? trial.vmaf}. Metric evidence: ${settings.evidence_status}; visual evidence: ${visualStatus} covers only referenced sections. Untested footage and retained-stream savings are unknown.`;
  return {version:1,type:'archive-preset',name:`${codecName.toUpperCase()} / ${trial.encoder} (${hardware})`,description,settings,
    encoder_options:trial.preset_encoder_options,
    scope:{environment,footage},
    evidence:{settings_fingerprint:JSON.stringify(canonical(settings)),benchmark_identity:result.identity ?? null,measurement_status:settings.evidence_status,visual_status:visualStatus,visual_reviews:reviews,
      estimates:{basis:seconds > 0 ? 'measured' : 'unknown',...rates,coverage:samples.filter(sample=>measured.some(row=>row.sample===sample.id)).map(sample => ({source_id:sample.source_id ?? sample.id,seconds:sample.seconds,source_seconds:sample.source_seconds ?? null})),exclusions:['retained streams','verification','untested footage']}}};
}

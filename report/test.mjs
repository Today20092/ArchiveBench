import test from 'node:test';
import assert from 'node:assert/strict';
import {project,smallest,durationText,pareto,archiveSettings,archivePreset,configurations,eligible,tradeoff,recommendations} from './math.js';
import {renderOptimization,searchTrace} from './optimization.js';

test('Fastest search compares tuning settings and recovers the extra test time only once', t => {
  const first = {encoder:'<x265>',effort:'fast & "compact"',quality:24,vmaf:95.8};
  const winner = {encoder:'hevc_nvenc',effort:'fast',quality:27,vmaf:94.3};
  const payback = Object.freeze({first,winner,extra_search_seconds:300,seconds_saved_per_hour:450,
    break_even_source_seconds:2400,includes_pack:false});
  const domain = {choices:{personal:winner},time:{frontier:[]},storage:{frontier:[]}};
  const analysis = {preferences:{},uncertainty:{},variants:{source:{exploration:domain,validated:domain}}};
  globalThis.Option = class { constructor(text) { this.text = text; } };
  t.after(() => { delete globalThis.Option; });
  function render(search_payback, goal = 'fastest', dataset = {}) {
    const select = {parentElement:{},value:'source',options:[],add(option){ this.options.push(option); }};
    const input = {
      value:'4',
      get valueAsNumber() { return this.value === '' ? NaN : Number(this.value); },
      set valueAsNumber(n) { this.value = String(n); },
    }, output = {};
    const content = {
      querySelectorAll:() => [],
      querySelector(key) {
        if (key === 'output') return output;
        return this.innerHTML.includes('id="payback-hours"') ? input : null;
      },
    };
    renderOptimization({dataset,querySelector:() => select,lastElementChild:content}, {...analysis,search_payback}, {goal});
    return {html:content.innerHTML,input,output};
  }
  for (const missing of [undefined,null,{}, {...payback,extra_search_seconds:null}, {...payback,break_even_source_seconds:null}]) {
    assert.doesNotMatch(render(missing).html,/payback-hours/);
  }
  for (const goal of [null,'smallest','check']) assert.doesNotMatch(render(payback,goal).html,/payback-hours/);

  const {html,input,output} = render(payback);
  assert.match(html,/Tuning baseline · &lt;x265&gt; · CRF 24 · fast &amp; &quot;compact&quot; · 95.8 VMAF/);
  assert.match(html,/Winner · hevc_nvenc · CQ 27 · fast · 94.3 VMAF/);
  assert.doesNotMatch(html,/<x265>|pack assembly/);
  assert.match(html,/7.5 min per source hour.*Break-even at 40 min/);
  assert.match(html,/5 min after the first complete tuning pass.*excludes the fresh check/);
  assert.equal(output.textContent,'30 min saved on encoding · 25 min saved overall');
  const project = {};
  const example = render(payback,'fastest',project);
  example.input.value = '20';
  example.input.oninput();
  render(null,'fastest',project);
  const refreshed = render(payback,'fastest',project);
  assert.equal(refreshed.input.value,'20');
  assert.match(refreshed.output.textContent,/145 min saved overall/);
  assert.equal(render(payback).input.value,'4');
  for (const [hours,expected] of [[0.5,/1.25 min lost overall/],[2/3,/Break-even/],[NaN,/Enter a positive/],[-1,/Enter a positive/]]) {
    input.valueAsNumber = hours;
    input.oninput();
    assert.match(output.textContent,expected);
  }
  const unchanged = render({...payback,first:winner,seconds_saved_per_hour:0,break_even_source_seconds:null,includes_pack:true});
  assert.match(unchanged.html,/The first setting won.*No break-even point/);
  assert.match(unchanged.html,/including pack assembly/);
  assert.equal(unchanged.output.textContent,'0 min saved on encoding · 5 min lost overall');
  const change = {summary:'Faster in 2 of 3 sections. <uncertain>',gib_change_per_hour:1.25};
  const larger = render({...payback,change});
  assert.match(larger.html,/Faster in 2 of 3 sections. &lt;uncertain&gt;/);
  assert.match(larger.output.textContent,/25 min saved overall · 5 GiB more video/);
  larger.input.value = '0.5';
  larger.input.oninput();
  assert.match(larger.output.textContent,/1.25 min lost overall · 0.625 GiB more video/);
  const smaller = render({...payback,change:{gib_change_per_hour:-1.5}});
  assert.match(smaller.output.textContent,/6 GiB less video/);
});

test('fixed comparison exports starting presets without invented validation',()=>{
 const result=collection(); result.config.strategy='fixed';
 const row=configurations(result,1)[0];
 assert.equal(row.evidence_status,'measured starting point');
 const settings=archiveSettings(result,row);
 assert.equal(settings.validated,false);
 assert.equal(settings.evidence_status,'measured starting point');
 assert.deepEqual(recommendations([row],0),[]);
});

function effortRun() {
  const key = {variant:'source',encoder:'libx265',quality:24};
  const trial = {...key,bytes:100,encode_seconds:1,sample:'sample-1',vmaf:96};
  const validation = {...trial,stage:'validation',sample:'validation-1'};
  return {
    config:{strategy:'progressive',samples:[{}],validation_samples:[{}]},
    samples:[{id:'sample-1',seconds:1},{id:'validation-1',stage:'validation',seconds:1}],
    trials:[{...trial,effort:'compact'},{...trial,effort:'fast'},
      {...validation,effort:'compact',vmaf:88.5},{...validation,effort:'fast',vmaf:89}],
    validation_required:1,
    validation_shortlist:[{...key,effort:'compact',targets:[88]},{...key,effort:'fast',targets:[90]}],
  };
}

test('single-goal evidence cannot transfer to another effort or a lower display target',()=>{
  const result = effortRun();
  Object.assign(result.config,{goal:'fastest',quality_floor:89,variants:[{id:'source'}]});
  result.discovery = {winner:{encoder:'libx265',effort:'compact',quality:24}};
  assert.deepEqual(recommendations(configurations(result,1,'',88),88),[]);
  assert.equal(archiveSettings(result,result.trials[0],88).validation_target,89);
  assert.equal(archiveSettings(result,result.trials[1],88).validated,false);
  result.trials[2].vmaf=89;
  assert.equal(archiveSettings(result,result.trials[0],88).validated,true);
  assert.equal(archiveSettings(result,result.trials[0],90).validated,false);
});

test('a measured speed winner can pass fresh checks before the search is complete',()=>{
  const config = {goal:'fastest',samples:[{}]};
  const discovery = {search_complete:false,stops:[{
    encoder:'libx264',effort:'balanced',reason:'quality bound',untested:25,
  }]};
  const trace = searchTrace({config,discovery},{showStatus:true});
  assert.match(trace,/Search incomplete[\s\S]*quality bound[\s\S]*25 untested controls/);
  assert.doesNotMatch(trace,/Bayesian|prediction/i);
  assert.doesNotMatch(searchTrace({config,discovery}),/Search incomplete/);
  const stopped = searchTrace({config:{...config,search:'bayesian'},discovery},{showStatus:true});
  assert.match(stopped,/Bayesian search[\s\S]*Search incomplete/);
});

test('Bayesian trace separates observations from prediction spread and partial costs',()=>{
  const config = {search:'bayesian',min_improvement_pct:2,samples:[{}]};
  const trial = {encoder:'libx265',effort:'fast',quality:25,scores:{a:96},vmaf:96,bytes:1048576,encode_seconds:2,evaluation_seconds:3,
    prediction:{vmaf:{mean:95,sd:1.5},expected_improvement_pct:1,feasibility:.8}};
  const trace = searchTrace({config,discovery:{attempts:[trial,{...trial,scores:{},vmaf:77}],
    stops:[{encoder:'libx265',effort:'fast',reason:'<below>',untested:7,best_expected_improvement_pct:.6}]}});
  assert.match(trace,/96<\/td>\s*<td>95 ± 1.5/);
  assert.match(trace,/&lt;below&gt;[\s\S]*7 untested/);
  assert.match(trace,/Partial attempt/);
  assert.doesNotMatch(trace,/77|<below>/);
  assert.match(searchTrace({config}),/No attempts/);
  assert.equal(searchTrace({config:{}}),'');
});

test('holdouts, failures and exports stay with their effort and active floor',()=>{
  const result=effortRun();
  const [compact,fast]=configurations(result);
  assert.deepEqual(recommendations([compact,fast],88),[compact]);
  assert.equal(fast.validation_vmaf,89);
  assert.equal(fast.validation_coverage,1);
  assert.equal(archiveSettings(result,fast).validation_target,90);
  assert.equal(archiveSettings(result,fast).validated,false);
  assert.equal(archivePreset(result,compact,90).settings.validated,false);
  assert.equal(archiveSettings(result,compact,90).validation_target,90);
  assert.equal(configurations(result,null,'',90)[0].evidence_status,'failed');
  result.config.saved_policy = {container:'mkv',data_mode:'drop',timecode_mode:'copy',minimum_saving:0.2,encoder:'other',validated:false};
  const lowered = archiveSettings(result,fast,88);
  assert.equal(lowered.validated,true);
  assert.equal(lowered.validation_target,88);
  assert.equal(lowered.encoder,'libx265');
  assert.equal(lowered.container,'mkv');
  assert.equal(lowered.minimum_saving,0.2);
  assert.equal(lowered.timecode_mode,'copy');
  assert.equal(lowered.data_mode,'drop');
  assert.equal(recommendations(configurations(result,null,'',88),88).length,2);
  result.samples[1].id = 'wrong';
  assert.equal(archiveSettings(result,compact).validated,false);
  result.samples[1].id = 'validation-1';
  result.skipped=[{...result.trials[3],terminal:true}];
  assert.equal(archiveSettings(result,compact).validated,true);
});

test('partial scoring and invalidated coverage cannot support an offline recommendation',()=>{
  const result = effortRun();
  for (const change of [{subsample:4}, {scoring_backend:'xpsnr'}, {resolution:'720p'}]) {
    const changed = structuredClone(result);
    Object.assign(changed.trials[2], change);
    assert.equal(archiveSettings(changed, changed.trials[0]).evidence_status, 'incomplete');
  }
  result.validation_shortlist[0].evidence_complete = false;
  assert.equal(archiveSettings(result, result.trials[0]).validated, false);
});

test('exact distinct section IDs and finite scores are required',()=>{
  for(const index of [0,2]) {
    for(const change of [{sample:'wrong'},{vmaf:null},{vmaf:Infinity},{vmaf:NaN},'duplicate']) {
      const result=effortRun();
      if(change==='duplicate') result.trials.push({...result.trials[index]});
      else Object.assign(result.trials[index],change);
      assert.equal(archiveSettings(result,result.trials[0]).validated,false);
      assert.deepEqual(recommendations(configurations(result),88),[]);
    }
  }
});

test('portable preset exports historical scope without private paths or new validation',()=>{
 const result=collection();result.environment={cpu:'test CPU',private_path:'C:/private'};result.trials[0].preset_encoder_options=['-c:v','libx265','-preset','medium','-crf','24','-pix_fmt','yuv420p'];
 result.samples[0].video={width:1920,height:1080,pix_fmt:'yuv420p',fps:'30/1',path:'C:/private/clip.mov'};
 const preset=archivePreset(result,result.trials[0]);
 assert.equal(preset.type,'archive-preset');assert.equal(preset.evidence.visual_status,'unreviewed');
 assert.deepEqual(preset.encoder_options,['-c:v','libx265','-preset','medium','-crf','24','-pix_fmt','yuv420p']);
 assert.equal(JSON.stringify(preset).includes('C:/private'),false);
});
test('portable measured preset carries scoped review, toolchain and rates',()=>{
 const result=collection(); const trial=result.trials[0];
 result.environment={ffmpeg:{version:'test version',sha256:'toolhash',path:'C:/private'}};
 result.samples[0].seconds=10; trial.bytes=100; trial.encode_seconds=20;
 result.visual_reviews=[{trial:trial.id,encoder:trial.encoder,quality:trial.quality,variant:trial.variant,status:'current',decision:'accept',source_id:'source-1',interval:{start:0,seconds:10},candidate_sha256:'candidate',reference_sha256:'reference'}];
 const preset=archivePreset(result,trial);
 assert.equal(preset.evidence.visual_status,'reviewed-sections');
 assert.equal(preset.evidence.visual_reviews[0].candidate_sha256,'candidate');
 assert.equal(preset.scope.environment.ffmpeg.sha256,'toolhash');
 assert.equal(preset.evidence.estimates.basis,'measured');
 assert.ok(preset.evidence.estimates.video_bytes_per_second>0);
 assert.match(preset.description,/VMAF/);
 assert.equal(JSON.stringify(preset).includes('C:/private'),false);
});
test('projections convert seconds/bytes consistently',()=>{const row=project({bytes:1073741824,encode_seconds:40},20,10);assert.equal(row.gib,30);assert.equal(row.minutes,20);});
test('winner must meet target, not merely be closest',()=>{assert.equal(smallest([{bytes:1,vmaf:90},{bytes:2,vmaf:96}],95).bytes,2);assert.equal(smallest([{bytes:1,vmaf:90}],95),null);});
test('duration formatting',()=>{assert.equal(durationText(100),'1h 40m');});
test('archive exports preserve explicit output and retention choices',()=>{
 const trial={encoder:'libx265',quality:24,pixel_format:'yuv422p10le',width:1920,height:1080,resolution:'1080p',sample:'one',vmaf:94};
 const config={pixel_format:'source',audio_mode:'aac',drop_audio_tracks:[2],audio_kbps_per_channel:128,subtitles:'drop',attachments:'copy',metadata:'copy'};
 const settings=archiveSettings({config,identity:'run'},trial);
 assert.equal(settings.version,2);assert.equal(settings.pixel_format,'source');assert.equal(settings.measured_pixel_format,'yuv422p10le');assert.equal(settings.resolution,'1080p');
 for(const key of ['audio_mode','drop_audio_tracks','audio_kbps_per_channel','subtitles','attachments','metadata'])assert.deepEqual(settings[key],config[key]);
 const defaults=archiveSettings({config:{pixel_format:'yuv420p10le'},identity:'old'},trial);
 assert.equal(defaults.audio_mode,'copy');assert.deepEqual(defaults.drop_audio_tracks,[]);assert.equal(defaults.subtitles,'copy');
});
test('Pareto keeps only nondominated measured points, including ties',()=>{const rows=[{id:'a',bytes:10,vmaf:90},{id:'b',bytes:20,vmaf:95},{id:'c',bytes:30,vmaf:94},{id:'d',bytes:20,vmaf:95}];assert.deepEqual(pareto(rows,[['bytes',1],['vmaf',-1]]).map(r=>r.id),['a','b','d']);});
test('speed/storage frontier applies quality cutoff first',()=>{const rows=[{id:'low',bytes:1,encode_seconds:1,vmaf:80},{id:'small',bytes:10,encode_seconds:4,vmaf:95},{id:'fast',bytes:20,encode_seconds:2,vmaf:95},{id:'dominated',bytes:30,encode_seconds:5,vmaf:96}];assert.deepEqual(pareto(rows.filter(r=>r.vmaf>=95),[['bytes',1],['encode_seconds',1]]).map(r=>r.id),['small','fast']);});

const collection = () => ({config:{samples:[{},{}]}, samples:[{id:'one',seconds:10},{id:'two',seconds:30}], trials:[
 {id:'a1',sample:'one',encoder:'libx265',quality:24,bytes:100,encode_seconds:10,vmaf:99,vmaf_p5:94,ssim:.99},
 {id:'a2',sample:'two',encoder:'libx265',quality:24,bytes:600,encode_seconds:90,vmaf:91,vmaf_p5:80,ssim:.95},
 {id:'b1',sample:'one',encoder:'libx265',quality:28,bytes:50,encode_seconds:5,vmaf:95,vmaf_p5:92,ssim:.97},
]});
test('project projections average rates within distinct sources and expose weakest evidence',()=>{
 const result=collection();
 result.config.samples=[{},{},{}];
 result.samples=[{id:'one',seconds:10,source_id:'source-1',source_seconds:100},{id:'two',seconds:30,source_id:'source-1',source_seconds:100},{id:'three',seconds:10,source_id:'source-2',source_seconds:1000}];
 result.trials.push({...result.trials[0],id:'a3',sample:'three',bytes:300,encode_seconds:20,vmaf:96});
 const row=configurations(result)[0];
 assert.equal(row.projected_bytes,31500);assert.equal(row.projected_encode_seconds,2200);
 assert.equal(row.source_seconds,1100);assert.equal(row.weakest_sample,'two');
 assert.equal(row.evidence_status,'provisional');
 assert.equal(row.gib,31500/1073741824);
 assert.equal(archiveSettings(result,row.trials[0]).evidence_status,'provisional');
 result.trials.push({...result.trials[0],id:'held-out',stage:'validation',vmaf:1});
 assert.equal(configurations(result,1)[0].vmaf,91);
});
test('format variants never merge measurements and exports retain the selected policy',()=>{
 const result=collection();result.config.pixel_format='source';
 result.config.variants=[{id:'source',label:'Match source',pixel_format:'source',resolution:'original'},{id:'small',label:'Small',pixel_format:'yuv420p',resolution:'original'}];
 result.trials=[{...result.trials[0],variant:'source'},{...result.trials[1],variant:'small',resolution:'original',pixel_format:'yuv420p'}];
 const rows=configurations(result,1);assert.equal(rows.length,2);assert.equal(rows.every(row=>!row.complete),true);
 const settings=archiveSettings(result,result.trials[1]);assert.equal(settings.pixel_format,'yuv420p');assert.equal(settings.variant,'small');assert.equal(settings.variant_label,'Small');assert.equal(settings.resolution,'original');
});
test('collection uses exact settings, full coverage and weakest sample, not a passing average',()=>{
 const rows=configurations(collection(),1);
 assert.equal(rows.length,2);assert.equal(rows[0].vmaf,91);assert.equal(rows[0].vmaf_p5,80);
 assert.equal(rows[0].complete,true);assert.equal(rows[1].complete,false);
 assert.equal(eligible(rows,93).length,0);
 assert.equal(rows[0].gib,1050/1073741824);assert.equal(rows[0].minutes,2.5);
 assert.equal(eligible(configurations(collection(),1,'one'),93).length,2);
});
test('missing planned samples cannot qualify and independent low-tail/time constraints are inclusive',()=>{
 const result=collection();result.config.samples.push({});
 assert.equal(eligible(configurations(result,1),90).length,0);
 const rows=configurations(collection(),1);
 assert.equal(eligible(rows,91,80,2.5).length,1);
 assert.equal(eligible(rows,91,80.1).length,0);
 assert.equal(eligible(rows,91,null,2.4).length,0);
 delete result.trials[0].vmaf_p5;
 const sample=configurations(result,1,'one');
 assert.equal(eligible(sample,98).length,1);assert.equal(eligible(sample,98,0).length,0);
});
test('tradeoffs name a baseline and handle zero denominators',()=>{
 assert.deepEqual(tradeoff({gib:5,minutes:20},{gib:10,minutes:10}),{savingPercent:50,timeRatio:2,extraMinutes:10});
 assert.deepEqual(tradeoff({gib:10,minutes:10},{gib:5,minutes:20}),{savingPercent:-100,timeRatio:.5,extraMinutes:-10});
 assert.deepEqual(tradeoff({gib:1,minutes:1},{gib:0,minutes:0}),{savingPercent:null,timeRatio:null,extraMinutes:1});
});
test('empty collections and unknown sample scopes remain empty',()=>{
 const result=collection();result.trials=[];
 assert.deepEqual(configurations(result,60),[]);
 assert.deepEqual(configurations(collection(),60,'missing'),[]);
});
test('fresh validation requires every holdout at saved target and display changes cannot forge exports',()=>{
 const result={identity:'fixed',config:{samples:[{}],validation_samples:[{}],target_vmaf:93},samples:[{id:'sample-1',seconds:1}],trials:[{id:'t',sample:'sample-1',stage:'tuning',variant:'legacy',encoder:'libx264',quality:18,bytes:100,encode_seconds:1,vmaf:96,ssim:1}],skipped:[],validation_shortlist:[{variant:'legacy',encoder:'libx264',quality:18}],validation_required:1,validation_target:93};
 let row=configurations(result,1)[0];assert.equal(row.evidence_status,'incomplete');assert.equal(archiveSettings(result,row).validated,false);
 assert.deepEqual(recommendations([row],90),[]);
 result.trials.push({...result.trials[0],id:'v',sample:'validation-1',stage:'validation',vmaf:92});
 row=configurations(result,1)[0];assert.equal(row.evidence_status,'failed');assert.equal(archiveSettings(result,row).validated,false);
 assert.equal(eligible([row],90).length,1);assert.deepEqual(recommendations([row],90),[]);
 result.trials[1].vmaf=94;
 row=configurations(result,1)[0];assert.equal(row.evidence_status,'validated');assert.equal(archiveSettings(result,row).validated,true);
 assert.equal(recommendations([row],93).length,1);assert.deepEqual(recommendations([row],95),[]);
 assert.deepEqual(recommendations([row],90,null,null,'sample-1'),[]);
 result.config.validation_samples.push({});result.validation_required=2;
 assert.deepEqual(recommendations(configurations(result,1),90),[]);
 result.config.validation_samples.pop();result.validation_required=1;
 assert.equal(eligible([row],95).length,0);assert.equal(eligible([row],93).length,1);assert.equal(archiveSettings(result,row).validation_target,93);
 result.skipped.push({stage:'validation',variant:'legacy',encoder:'libx264',quality:18,terminal:true});
 assert.equal(configurations(result,1)[0].evidence_status,'failed');
 delete result.validation_shortlist;assert.equal(configurations(result,1)[0].evidence_status,'provisional');
});

test('quality levels share evidence without claiming a higher target passed',()=>{
 const trial={id:'t',sample:'sample-1',stage:'tuning',variant:'legacy',encoder:'libx264',quality:30,bytes:100,encode_seconds:1,vmaf:96,ssim:1};
 const result={identity:'levels',config:{samples:[{}],validation_samples:[{}],target_vmaf:97,target_vmafs:[80,90,95,97]},samples:[{id:'sample-1',seconds:1}],trials:[trial,{...trial,id:'v',stage:'validation',sample:'validation-1',vmaf:92}],skipped:[],validation_required:1,validation_target:97,validation_shortlist:[{variant:'legacy',encoder:'libx264',quality:30,targets:[80,90,95]}]};
 const rows=configurations(result,1);
 assert.equal(rows[0].evidence_status,'validated');
 assert.equal(recommendations(rows,80).length,1);
 assert.equal(recommendations(rows,90).length,1);
 assert.equal(recommendations(rows,95).length,0);
 assert.equal(recommendations(rows,97).length,0);
 assert.equal(archiveSettings(result,rows[0]).validation_target,80);
 result.trials.pop();
 assert.equal(configurations(result,1)[0].evidence_status,'incomplete');
});

# ArchiveBench

Terms for comparing archival encodes and deciding which settings to use.

**Archive preset**:
Portable encoder settings with their explanation and any historical measurement scope or references to reviewed sections. Built-in starter presets have no footage measurements. A preset does not validate a new project.

**Archive job**:
A project-specific snapshot of a preset, source/output folders and per-file exceptions. Execution records verification and actual savings without changing the portable preset.

**Project** (Web UI):
A finished project's source folder and, once it exists, its archive folder. The project list only remembers these folders; the archive's own records say where the project stands.

**Contents preview**:
A read-only account of a finished project folder: suggested file groups, uncertain files and storage choices. It approves and deletes nothing, and saves no choice.

**Project choices**:
One option for a project (keep unchanged, a smaller file with the same size in pixels, or fewer pixels) with exceptions per group or file. They become fixed when an archive job is created, and never approve deletion.

**Mark**:
What a person says a file is worth. It changes a plan only through that person's rule.

**Unresolved clip**:
A clip in an edit that does not surely point to one file. Every file it could mean stays unchanged.

**Lineage**:
What an archive record shows a file was made from. Without a record it is unknown.

**Working space**:
Free room for the largest file that could be encoded, beside the space the results need.

**Added defect**:
A change measured in an encode against the matching source frames. It is a measurement, not a verdict.

**Look check**:
The difference between a source section and its encode after one identical LUT and stress chain.

**Problem report**:
The owner's observation about one archived clip. No report means unknown, not good.

**Viewing copy**:
A smaller extra copy for watching. The originals are kept in full, so it reclaims no space.

**Potential savings**:
Bytes that would be freed if verified copies replaced their originals. Reclaimed bytes are those already freed by an approved cleanup; an extra copy reclaims none.

**Historical scope**:
The tested footage characteristics, hardware, toolchain and sample coverage supporting a preset. Outside this scope, a short confirmation comparison is optional; explicitly accept uncertain suitability before proceeding. Technical incompatibility still blocks execution.

**Visual attestation**:
A person's accepted or rejected decision for specific, hash-bound footage sections. It is separate from measured quality and does not accept unreviewed sections.

**Replacement acceptance**:
A current, identity-bound decision accepting verified archive outputs: either genuine visual and editor reopening attestations, or explicit acceptance of the quality tradeoff without inspection. Automated verification alone does not authorize cleanup.

**Quality-tradeoff acceptance**:
An explicit person's decision to accept the preset's quality loss without claiming visual inspection, grading or editor reopening. It cannot waive integrity checks or unmet preservation requirements and does not authorize deletion.

**Evidence index**:
A private, local and rebuildable copy of facts from benchmark runs and archive jobs the user imported. The saved runs and jobs remain the evidence; only the list of forgotten scopes belongs to the index.

**Scope** (evidence index):
The client or project that owns imported evidence. Queries never combine scopes unless asked. It is unrelated to a preset's historical scope.

**Observation**:
One recorded fact with its settings, footage section and unknowns: a prediction, a measurement, a human judgment or an approval. These four kinds never stand in for each other.

**Recording mode**:
A quality setting as the camera's manual prints it, for one camera model. A clip's facts can fit several modes or none; a fit is evidence, not proof.

**Recording mode catalog**:
The bundled list of documented recording modes, each with its manual page and whether a real file has confirmed it.

**Log profile**:
The capture curve chosen in the camera, such as V-Log. Only a file tag or the user can state it, and it is separate from the recording mode, a viewing LUT and a baked-in look.

## Language

**Progressive comparison**:
A reusable benchmark run that starts with fast spaced anchors and scales in place through `scout`, `quick`, `standard`, and `thorough` depths, reusing cached encodes across upgrades and optionally unlocking `fast`/`compact` effort profiles and fresh holdout validation.

**Preset Pack**:
A set of up to four goal-based portable presets (`max_quality`, `balanced`, `smallest`, `fastest`) assembled from measured trials, marking unmet targets and unreviewed evidence explicitly.

**Effort profile**:
A curated encoder speed/efficiency setting (`fast`, `balanced`, `compact`) mapped to vendor-specific flags such as x265 presets, SVT-AV1 preset numbers, or NVENC presets and multipass.

**Fixed comparison**:
A bounded experiment that encodes explicit settings without searching for a quality target. It measures quality, space and encoding time on short selected sections.

**Quality floor**:
The minimum mean VMAF each required section must reach. A stronger section cannot compensate for a miss.

**Personal tolerance**:
The largest acceptable drop in weakest tuning VMAF from the best score after applying the limits. It cannot lower a required floor.

**Pareto frontier**:
Measured choices where improving quality, encoding time or size requires giving up something on another measure. Compare the same sections and output format.

**Knee**:
A distinct bend where further gains in quality start to cost more. Time and storage can have different knees or no clear knee.

**Expected improvement**:
The model's estimate of the percentage reduction a test could deliver over the best passing size or encode time, accounting for the chance of success.

**Check record**:
A dated result of reading the files of a recovery folder. It never replaces a stored hash.

**Copy name**:
The person's own label for one copy of an archive, such as "Drive B". It says nothing about whether copies are independent.

**Restore rehearsal**:
A hash-checked copy of chosen archived files into a new folder. It restores the copy, not the original.

**Client rules**:
What one client requires, written by the person. A rule only makes a plan stricter.

**Shared observation**:
A reviewed encode's settings and rounded scores, without anything that names the client or footage.

**Replay**:
Each saved project ordered again with only earlier projects known. The best setting measured there is not the true best.

**Overview**:
Totals over the archive folders a person names, with unknowns shown as "at least".

**Payback advice**:
Whether one more search test is worth its time: continue, stop or cannot decide. It compares time only and never changes which tests run.

**Measured starting point**:
An exportable preset supported by the listed short measurements. It does not imply fresh validation, visual acceptance or suitability for untested footage.

**Wall-clock allowance**:
The user-selected time available for a fixed comparison, including preparation, measurements and report/review work. Unfinished work remains explicit; final writes and process cleanup may cause a small recorded overrun.

**Quality levels**:
A saved list of VMAF targets for comparing measured storage, quality and encoding time. Targets share identical measurements; each target's recommendation must meet its own threshold on all tuning and fresh validation sections. Scores are not percentages of original quality.

**Format variant**:
A named combination of output chroma, bit depth and resolution choices within an experiment.
_Avoid_: Codec, quality profile

**Tuning sample**:
A selected footage section used to search for encoder settings that meet the quality target.

**Encode repeat**:
An additional encode of the same section with identical settings to measure timing variability. It does not improve picture quality or try a different compression setting. The configured repeat count includes the first measured encode and defaults to one.

**Match source**:
A format variant that preserves each clip's resolution, chroma, bit depth and frame rate while re-encoding its video. The output codec and bitrate may differ from the source, and mixed sources retain their individual formats.
_Avoid_: Stream copy, lossless

**Validation sample**:
A fresh, non-overlapping footage section reserved for checking shortlisted settings rather than tuning them.
_Avoid_: Tuning sample

**Project recommendation**:
One set of settings that meets the quality target on every required sample. Missing or failed measurements leave the evidence incomplete.
_Avoid_: Average winner

**Review preview**:
A browser-compatible visual aid that may be converted from the measured encode. It is distinct from the exact benchmark clip.
_Avoid_: Exact encode

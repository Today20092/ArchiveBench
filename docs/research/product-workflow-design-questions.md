# ArchiveBench product workflow interview

Interview completed: the user confirmed the shared understanding after Q25. The current agreed specification and complete decision record are in the local tracker at `.scratch/videographer-archive/spec.md` and `.scratch/videographer-archive/design.md`, with six implementation tickets under `issues/`. The questions and recommendations below are the historical starting point; later user decisions supersede them, including optional visual/editor review and optional out-of-scope comparison. Implementation has not started.

Date: 2026-10-16. Status: discovery; no product decisions approved and no implementation proposed for execution.

The purpose of this interview is to decide whom ArchiveBench serves, what its archive promises, and how users get from camera footage to a usable archive. Recommendations below are discussion proposals, not settled requirements.

## Round 1: foundational decisions

1. **Primary audience:** Should independent videographers archiving completed client projects be the first audience? **Recommended: yes.** Small teams, enthusiasts, and institutional archives have different coordination and preservation needs; choose whom the default experience must satisfy first.
2. **Archive promise:** Should success mean smaller replacements that can be reopened and edited later, accepting that some originals must remain? **Recommended: yes.** Future viewing alone would require a different acceptance standard.
3. **Independence:** Should a newcomer complete the workflow without an AI assistant or codec knowledge? **Recommended: yes.** The skill should accelerate and explain the workflow, while the product itself supplies necessary guidance.
4. **Priority:** Should confidence in replacement take priority over further compression gains or more codecs? **Recommended: yes.** Savings become useful when the user can make an informed decision about the originals.

Answers are pending. A yes accepts the corresponding recommendation; alternatives are welcome.

## Design tree for subsequent rounds

These are branches to explore after their prerequisites are answered, not an immediate questionnaire or an approved feature backlog.

| Branch | Decisions to resolve | Depends on |
| --- | --- | --- |
| Audience and operating context | Solo or shared ownership; Windows versus other systems; typical project size; local, removable, or network storage; supported editor and camera combinations | Primary audience |
| Promise and exclusions | Future viewing versus relinking and grading; camera RAW; log/HDR; timecode; multichannel audio; sidecars and camera card structure; originals that must remain | Archive promise |
| First use | Installation and diagnostics; first useful result; representative footage selection; preset creation versus supplied examples; how much terminology the user must learn | Audience and independence |
| Comparison design | Acceptable time budget; difficult-scene coverage; mixed footage; automatic sampling versus manual choice; when a preset needs confirmation on a new project | Promise and priorities |
| Report and decision | Few understandable candidates versus a full laboratory view; exact footage versus converted previews; blind comparison; movement, noise, color, audio and grading review; explicit unresolved evidence | Promise and review burden |
| Preset lifecycle | Naming by use rather than codec; tested scope; portability; hardware and toolchain changes; provenance; how stale evidence is presented | Comparison and report decisions |
| Project planning | Whole folders versus selected clips; per-file exceptions; expected savings; temporary space; estimated total time including verification; avoiding pointless recompression | Supported footage and user priorities |
| Execution and recovery | Interruptions, disconnects, partial failures and retries; resumability; conflicts; progress and useful failure explanations; unattended work | Storage and operating context |
| Acceptance and reopening | Who reviews what; review coverage; editor-project copy and relinking; listening to audio; explicit keep-original cases; portable replacement mapping | Archive promise and supported editors |
| Retention and cleanup | Whether deletion belongs in product scope; separate authorization; evidence required; second-copy expectations; handling changed outputs and stale acceptance | Acceptance and archive ownership |
| Long-term use | Finding a project years later; readable manifests; integrity rechecks; restoring to an editor; dependency on ArchiveBench itself | Archive promise and storage strategy |
| Skill and support | Shared product rules across CLI, TUI, report and assistant; avoiding repeated questions; privacy-safe diagnostics; offline operation; teachable recovery | Independence and workflow design |

## Verified starting points

- The documented product has two stages: benchmark representative sections and save presets, then reuse presets for archive jobs. Originals remain intact during encoding. [README](../../README.md)
- A preset records historical scope; it does not validate a new project. Visual attestation and replacement acceptance are distinct concepts. [Glossary](../../GLOSSARY.md)
- The TUI has Clips, Settings, Review and Progress steps, with preflight required before Start. Cleanup remains outside the TUI. [Terminal UI](../terminal-ui.md)
- TUI encode estimates use historical benchmark speed and exclude audio processing and verification; they are not completion guarantees. [Terminal UI](../terminal-ui.md)
- Replacement acceptance requires actual visual and editor decisions; successful encoding does not supply those decisions. [Editor acceptance](../editor-acceptance.md)

The first hypothesis to test is whether transitions between benchmark, report, preset, archive job and acceptance create more friction than missing encoding options. Documentation review alone does not establish usability or runtime correctness.

## Findings to carry into later rounds

The [primary-source landscape research](archive-workflow-landscape.md) compares conversion, verified offload, media management and long-term preservation. These are adjacent jobs, not interchangeable competitors. The working differentiation hypothesis is an understandable, measured replacement decision with explicit scope and preservation consequences.

| Observation | Consequence for the interview | Evidence |
| --- | --- | --- |
| The TUI archives with existing presets; benchmarking and preset creation happen elsewhere. | Decide what happens when a newcomer has footage but no preset. | [Terminal UI](../terminal-ui.md), [quick comparison](../quick-comparison.md) |
| Interrupted files restart from the beginning; verified completed files are retained. A finished process may include failed or kept-original clips. | Define a useful completion summary and acceptable recovery behavior before considering scheduling. | [Terminal UI](../terminal-ui.md) |
| Browser comparison playback is converted H.264 8-bit 4:2:0; exact files remain necessary for relevant acceptance. Native-size still inspection already exists. | Improve the interpretation and review handoff rather than assume comparison tools are absent. | [Benchmark](../benchmark.md) |
| Match-source behavior is per clip, but HDR, interlaced and variable-frame-rate sources are documented exclusions. VMAF does not prove grading latitude or capture all chroma loss. | Choose the first supported camera/editor workflow and the properties that must survive. | [Configuration](../configuration.md), [benchmark limitations](../benchmark.md) |
| Documented editor evidence is a narrow synthetic Resolve case. | Establish realistic footage and reopening coverage before stronger product claims. | [Editor acceptance](../editor-acceptance.md) |
| Matching sidecars can block replacement acceptance; camera package detection is incomplete. | Decide which inputs should remain original, rather than implying that successful transcode preserves the complete camera asset. | [Editor acceptance](../editor-acceptance.md), [preservation checks](../../archivebench/acceptance.py) |
| Editor-acceptance documentation describes timecode as a blanket blocker, while current preservation checks condition this on reject mode; desktop documentation describes preserve/reject/drop. | Reconcile this documentation drift in a separately authorized change; do not describe timecode as wholly unsupported. | [Editor acceptance](../editor-acceptance.md), [preservation checks](../../archivebench/acceptance.py), [desktop policies](../archive-desktop.md) |

Potential improvements remain hypotheses: a no-preset entry path; a clear completion/exception summary; a supported camera/editor matrix; actionable preset-scope checks; a portable archive receipt and reopening instructions. Prioritize them only after the foundational answers. Blind review, scheduling, timeline trimming and additional codecs should not become requirements merely because another tool offers them.

## Discussion boundaries

No benchmark, encode, cleanup, code change, ticket or product commitment is authorized by this discovery document. Research findings inform the next questions; they do not settle user priorities. No runtime or usability tests have been performed for this interview.

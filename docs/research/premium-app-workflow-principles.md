# Designing applications that feel considered

Date: 2026-10-17. Research and design proposals; no implementation or usability audit performed.

The strongest idea here is to reduce uncertainty at the moments where people act, wait, decide, fail, and return. This applies to terminal tools, desktop applications, reports and human workflows as much as mobile apps. A useful product promise is: **you can understand what is happening and stay in control.** That is my synthesis, not a proven formula for premium pricing.

## Video and transcript

Source: Tim Gabe, [The Psychology of Premium Apps](https://www.youtube.com/watch?v=8EAYZe6y3I8), 10:12. Retrieved English original auto-captions using yt-dlp on 2026-10-17. The first translated-English caption request returned HTTP 429; requesting `en-orig` succeeded. No video download was needed. Auto-captions can contain transcription errors; timestamps identify passages rather than frame-accurate boundaries.

Local caption file: [.scratch/video-research/8EAYZe6y3I8.en-orig.vtt](../../.scratch/video-research/8EAYZe6y3I8.en-orig.vtt). This is a local research input, not a bundled product asset. Reproduce retrieval with:

```powershell
yt-dlp --skip-download --write-auto-subs --sub-langs en-orig --sub-format vtt https://youtu.be/8EAYZe6y3I8
```

The passage you remembered is [3:56–4:08](https://www.youtube.com/watch?v=8EAYZe6y3I8&t=236s). It asks designers to walk the main flow and ensure people understand the outcome of an action, their ability to reverse it, and the next step.

Other relevant passages:

- [2:17–3:07](https://www.youtube.com/watch?v=8EAYZe6y3I8&t=137s): missing feedback and recovery can make a polished interface feel incomplete. A short microphone test is the example.
- [4:16–6:43](https://www.youtube.com/watch?v=8EAYZe6y3I8&t=256s): review consistency across the experience, including handoffs and recurring use. A usage-limit message becomes clearer when it includes the amount used and reset date.
- [7:23–9:36](https://www.youtube.com/watch?v=8EAYZe6y3I8&t=443s): deliberately exercise failure and empty states and design the way forward.

The video also cites studies, client growth figures and a service-recovery effect. Those underlying studies and commercial outcomes were not independently verified here. They do not establish that these suggestions will increase prices, conversion or retention. The additional recommendations below rest on separately linked UX guidance and explicit design judgment.

## Principles to carry beyond this video

Nielsen's usability heuristics support visible status, user control, familiar language, consistent behavior, error prevention, recognition instead of memory, and actionable recovery. These are broad evaluation rules, not proof that any particular screen works. [NNGroup: ten usability heuristics](https://www.nngroup.com/articles/ten-usability-heuristics/).

The following are my proposed applications of those rules. Examples are illustrative copy, not measured results or claims about current ArchiveBench behavior.

| Idea | What to design | Example |
| --- | --- | --- |
| Explain consequences before commitment | Put scope, cost and destination beside the action. Name the action precisely. | “Compare 6 clips” beside the selected settings and time allowance; avoid an ambiguous “Go.” |
| Close every action with an outcome | Report what changed and provide a usable result or next step. | “Preset saved” with its location and “Use for an archive job.” |
| Make waiting understandable | Show the current stage, completed work and any action required. Label uncertain estimates. | “Encoding trial 3 of 8; quality measurement follows.” Do not fabricate a precise finish time. |
| Make reversal concrete | Explain exactly what Cancel, Back and Undo affect. | “Stop after this trial; completed measurements will remain available,” only if supported. |
| Preserve the person's effort | Keep valid choices when validation fails or they go back. | Correct an output folder without reselecting clips. |
| Prevent the costly mistake early | Validate constraints before launching expensive work. | Detect output collisions and insufficient disk space before encoding. |
| Explain disabled actions | Show the missing requirement near the unavailable control. | “Choose at least one clip to continue.” |
| Make completion support a decision | Answer whether the user's goal was achieved, then offer detail. | Separate successful trials, failed probes and unresolved quality review. |
| Keep context visible | Carry meaningful selections and identity through handoffs. | The report identifies the footage and settings that produced it. |
| Keep language stable | Use domain terms consistently and explain them where they first affect a choice. | A saved preset and acceptance of a particular output must remain distinct concepts. |

### 1. Treat errors as a continuation of the task

W3C recommends identifying errors in text, explaining corrections, and linking a summary to the affected inputs where appropriate. A color change alone is insufficient. [W3C: user notifications](https://www.w3.org/WAI/tutorials/forms/notifications/).

My proposed error-message structure is **problem → impact → available action**. For example: “The output drive disconnected. This file did not finish. Reconnect the drive and retry this file.” Show preserved work separately, and offer diagnostics as secondary detail. Never claim retry, preservation or resume behavior that the implementation cannot guarantee.

This applies to partial success too: “7 files completed; 2 failed” should link to both groups. A generic success banner would leave the user with the wrong picture.

### 2. Design for the return visit

Journey mapping considers a particular person's goal, expectations, actions and feelings across phases and channels, helping expose fragmented experiences. [NNGroup: journey mapping](https://www.nngroup.com/articles/journey-mapping-101/).

My extension: design the moment someone returns tomorrow before adding another onboarding tour. They should be able to recover what they were doing, what finished, and what remains unresolved. For ArchiveBench, an old report should make its experiment identifiable and distinguish recorded evidence from a fresh assessment of new footage.

Other applications: saved form drafts, an interrupted booking, an approval awaiting a colleague, or a project reopened months later. Carry context through email, exported files and other tools where those are part of the real task.

### 3. Give complexity a useful order

Proposed design judgment: organize choices by the decision people need to make now. Start with the goal and the minimum necessary inputs. Put specialist controls within reach when needed. Keep essential consequences visible even when technical details are collapsed.

For ArchiveBench, footage, fixed comparison settings and a time allowance can lead the flow. Target tuning belongs in an explicitly more involved path. This is a candidate information structure, not a recommendation to remove expert controls or change current policy.

### 4. Make feedback accessible and proportionate

WCAG's status-message guidance addresses making relevant updates available to assistive technology without moving focus. It also warns against overly chatty announcements. [W3C: status messages](https://www.w3.org/WAI/WCAG22/Understanding/status-messages.html).

Proposed application: announce meaningful transitions such as completion, failure or required input; avoid announcing each percentage tick. Keep outcome text available after a fleeting notification disappears. Pair color with words. In a terminal, provide durable text that can be revisited; in a browser, use appropriate status semantics and keyboard behavior.

### 5. Make confidence match the evidence

This is a domain-specific proposal rather than a finding from the video: use different language for measured facts, estimates, incomplete checks and user judgments. “Smaller file” does not establish acceptable picture quality or editor compatibility.

For ArchiveBench, the premium experience would include honest limits: what footage was tested, which checks ran, what failed, and what still needs a decision. A green “Done” label should not silently combine encoding completion, technical checks and replacement acceptance.

### 6. Make recurring work faster after it becomes familiar

Proposed application of efficiency and control: provide reuse of known settings and discoverable keyboard actions, while retaining a legible review before consequential work. A beginner should not need to learn shortcuts; a repeat user should not repeat the same explanations every run.

Remembering a preference is different from silently reusing approval. In particular, historical quality acceptance must not become authorization to delete new originals.

## A practical review method

This is a synthesis for evaluating a workflow, not a published framework. Start with one concrete task and follow it from intent to a usable outcome. Review these states:

| State | Questions |
| --- | --- |
| First use / empty | Why is this empty? What can I do to get a first useful result? |
| Ready to act | What exactly will happen, to which items, at what expected cost? |
| Working / slow | Did my action register? Is work progressing? Can I leave or stop? |
| Partially complete | What succeeded? What remains? Can I continue without repeating everything? |
| Failed | What was affected? What remains safe? What can I do now? |
| Cancelled | What stopped? What was retained? How do I continue later? |
| Finished | Did I achieve my goal? Where is the output? What decision follows? |
| Return later | Which job is this? What changed? What is still unresolved? |

Walk the normal flow, then deliberately exercise a missing input, empty result, unsupported file, slow operation, unavailable output drive and cancellation. Use disposable data for fault exercises. For each state, write the exact outcome message and next action before designing decorative polish.

Then observe someone attempt the task without coaching. Thinking-aloud testing involves asking participants to verbalize their thoughts during realistic tasks, revealing misunderstandings that screen inspection alone may miss. [NNGroup: thinking aloud](https://www.nngroup.com/articles/thinking-aloud-the-1-usability-tool/).

Record where they hesitate, backtrack, ask whether something worked, lose entered work, or cannot explain the next step. My proposed priority order is: prevent costly mistakes; repair dead ends and lost work; clarify status and decisions; unify handoffs; then refine visual presentation. Assess improvement through observed task completion and recovery, not just whether people say the screens look premium.

## Where I would start in ArchiveBench

These are research hypotheses, not tickets or confirmed defects:

1. **The completion handoff:** can a person move from a finished comparison to a defensible choice without interpreting raw metrics alone?
2. **The interrupted run:** can they explain what finished, what failed and what they can safely do next?
3. **The report-to-archive handoff:** are footage identity, settings and the scope of evidence still clear when reusing a preset?
4. **The return visit:** can they reopen a job and understand it without reconstructing the original session?
5. **The consequential decision:** are output creation, quality judgment, replacement acceptance and deletion approval clearly distinguished?

No application code, benchmark settings or safety rules changed. This research did not inspect current screens or run the workflow, so it cannot establish which proposals are already implemented or where actual usability defects exist.

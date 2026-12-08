# Camera-footage archive workflow landscape

Research date: 2026-10-16. Scope: product discovery for ArchiveBench, using first-party documentation. This is a documentation comparison, not a hands-on product benchmark. Proposed audiences and priorities below are hypotheses to validate with users, not measured market demand. Feature candidates are questions for the current implementation audit, not claims that ArchiveBench lacks them.

## Central product decision

Define whether “archive” means keeping camera originals intact, making smaller replacement footage, preserving an editable project, or keeping a convenient viewing copy. Those are different success criteria. Library of Congress guidance favors retaining the highest-quality version, descriptive information, multiple geographically separated copies, and periodic readability checks. Its transfer guidance says to modify copies rather than originals. Compression alone does not deliver this lifecycle. [LOC video preservation](https://digitalpreservation.gov/personalarchiving/documents/PA_video.pdf), [LOC transfer guidance](https://www.digitalpreservation.gov/personalarchiving/documents/video-transfer.pdf).

**Product inference:** ArchiveBench can have a useful narrower promise: help a camera owner make an informed, repeatable storage-versus-quality decision, create reviewed derivatives, and document what was retained or changed. Calling a lossy derivative a verified copy of the original would confuse visual adequacy with byte identity.

## Comparable tools and lessons

| Tool or workflow | Verified capability | Question it raises for ArchiveBench |
| --- | --- | --- |
| Shutter Encoder | Documents saved functions, a render queue, folder-hierarchy preservation, metadata preservation, and FrameMD5 output for decoded frames. The metadata option is described broadly by the vendor; it is not evidence that every camera field survives every conversion. [Documentation](https://www.shutterencoder.com/documentation/) | Is the advantage over an existing converter the evidence and decision process? Can users export a reusable decision with tested scope, rather than simply another set of encoder controls? |
| HandBrake | Documents constant-quality settings and short preview encodes for judging settings; warns that encoder quality scales differ. Metadata passthrough covers a documented set of common fields. [Quality](https://handbrake.fr/docs/en/latest/workflow/adjust-quality.html), [Metadata](https://handbrake.fr/docs/en/latest/advanced/metadata-passthru.html) | Can a novice compare candidates without treating an RF number as a universal quality score? Does the workflow show which metadata matters to this user? |
| FFmpeg | Offers explicit stream mapping and streamcopy without decoding/re-encoding. Container restrictions still apply; data and attachment streams are not automatically selected. [FFmpeg manual](https://ffmpeg.org/ffmpeg.html), [Full option reference](https://ffmpeg.org/ffmpeg-all.html) | Does the archive plan inventory every stream and sidecar, and distinguish copied, transformed, omitted, and unsupported content? “Video plays” is an insufficient preservation contract. |
| Hedge OffShoot | Supports simultaneous multiple-source/multiple-destination transfers and progress with estimated duration. Verification modes differ: source-and-destination mode reads back both and compares checksums and metadata. MHL verification can later detect missing files or checksum problems. [Overview](https://docs.hedge.video/offshoot/overview), [Verification](https://docs.hedge.video/offshoot/features/verification) | Are operation completion, integrity verification, and visual acceptance separate states? Can a later user recheck the archive without repeating the encode? |
| OffShoot interruption and reporting | Release notes document stopping/resuming transfers, including failed transfers. Its reporting page is explicitly **beta** and describes HTML/PDF reports with totals, destinations, per-file checksums/status, thumbnails and metadata. Do not treat beta reporting as a generally released guarantee. [Releases](https://docs.hedge.video/offshoot/releases), [Reports beta](https://docs.hedge.video/offshoot/beta-track) | Does an overnight operator know exactly what can resume and what needs attention? Could a project owner understand the archive from a portable receipt? |
| ShotPut Pro | First-party materials document verified offload and report formats; the vendor support article describes configurable PDF thumbnails and logos. [Product](https://www.imagineproducts.com/product/shotput-pro/windows), [Report options](https://imagineproducts.freshdesk.com/support/solutions/articles/35000203799-how-do-the-report-options-differ-from-one-another-) | Can a user hand off credible evidence, including exceptions and scope, to a colleague or client? A quality-comparison report and a delivery/integrity receipt solve different jobs. |
| DaVinci Resolve media management | The official Resolve 18 training guide demonstrates copying used media, trimming with handles, preserving hierarchy, and comparing current/new storage size. This is versioned workflow evidence, not a claim about every current codec's trimming support. [Editor’s Guide, Media Managing Timelines](https://documents.blackmagicdesign.com/UserManuals/DaVinci-Resolve-18-Editors-Guide.pdf) | Is the user trying to retain all captured moments or only recover an existing edit? Should ArchiveBench accept an NLE-prepared collection instead of implementing timeline parsing and trimming? |

## Audience hypotheses to test

| Audience | Primary job | Acceptance question |
| --- | --- | --- |
| Solo wedding/event videographer | Reduce completed-project storage without losing valuable future footage | Would a client requesting a new edit in three years be satisfied with the retained footage, audio and color latitude? |
| Commercial/documentary camera owner | Retain reusable shots across projects | Can footage be found, identified and graded again, including unused material? |
| Editor receiving other people's media | Reopen and finish an edit reliably | Does the target editor relink, preserve timing/audio and play acceptably on the actual machine? |
| Small production team/data manager | Run unattended jobs and hand off evidence | Can another person distinguish completed, verified, reviewed, skipped and failed items without reading logs? |
| Hobbyist/family archivist | Keep meaningful memories with little technical setup | Can they choose a sensible outcome and later locate/play files without learning encoder internals? |
| Preservation-oriented owner | Keep originals and their provenance | Should the tool route this user to unchanged copying and backup rather than compression? |

These segments should not all drive the first release. The first interview decision is which user, footage type, editor and recovery task defines success.

## End-to-end interview and audit checklist

1. **Intent:** What future action must remain possible: watching, re-editing, heavy grading, stock reuse, or exact-original recovery? What is the unacceptable loss?
2. **Selection:** Is the input a camera card, a folder of clips, or a completed project? What must happen to sidecars, stills, external audio, LUTs, project files and non-video documents?
3. **Baseline safety:** Where is the original kept while work is reviewed? What evidence would the user require before a separate deletion decision? Must another intact copy exist?
4. **Economics:** How many projects and terabytes per year? How often will archives be reopened? What saved space justifies encoding time, attention and future playback cost?
5. **Sampling:** Which footage exposes unacceptable damage: noise, foliage, water, rapid motion, gradients, text or skin? Which camera modes and lighting conditions should invalidate a preset's applicability?
6. **Review:** Who approves visual quality, using which display, playback application and color transform? Does review include motion, sound, shadows and intended grading, rather than only stills or scores?
7. **Decision:** What should happen when no tested candidate meets the user's requirements? Keeping originals, skipping a family or running a broader comparison must remain valid outcomes.
8. **Execution:** What should happen after a disconnect, full disk, changed source, application update, sleep or crash? What exact point is resumable? Does the UI make the pending work understandable?
9. **Delivery:** What belongs beside the output: source-to-output mapping, preset/tool versions, hashes, retained/changed properties, exceptions, review decision and restore instructions?
10. **Recovery:** Can the user reopen a representative project on their real editor before calling the workflow successful? Can they later verify files after copying to new storage?
11. **Longevity:** Who owns periodic checking, additional copies and migration? If these stay outside ArchiveBench, how clearly is that boundary explained?

## Product direction to discuss, not an implementation backlog

Start with an outcome choice and a visible preservation contract. Make a representative benchmark lead to an explicit human decision, then a scoped preset, a reviewable archive plan, an interruptible batch, and a portable completion record. Treat “no worthwhile conversion” as success when evidence supports it.

Prefer integration boundaries over rebuilding other tools: accept a collection prepared by an editor; coexist with verified offload/backup tools; document how to reopen and recheck outputs. Consider MHL interoperability only after confirming whether intended users already exchange MHLs and which existing manifest cannot meet their needs.

Defer broad media-asset management, cloud backup, timeline parsers and a universal preset marketplace until interviews show that they are essential. The differentiation hypothesis is trustworthy selection and documented consequences, not the largest codec menu.

## Limits

No competitor was installed or tested; platform/version differences and marketing claims need hands-on validation before promising parity. No archive preset, quality threshold, deletion policy or visual acceptance is established by this research. Current repository coverage is assessed separately; checklist entries are not verified missing features.

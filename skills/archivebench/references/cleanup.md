# Separately remove verified originals

Cleanup permanently deletes originals. It requires an explicit cleanup request covering the selected files; benchmarking, archiving and a quality score are insufficient authorization.

Wait for processing to end. Establish current identity-bound replacement acceptance for the specific verified outputs: actual visual/editor attestations or explicit quality-tradeoff acceptance without inspection. Changed source/output files invalidate that acceptance. Use installed job/review operations when present. Legacy `--reviewed` is a caller assertion, not an automated editing check; explain the missing evidence rather than treating the flag as proof.

For new jobs, `archivebench acceptance inspect --output DESTINATION` must report current replacement acceptance against the verified replacements. `--reviewed` cannot bypass missing job acceptance. Inspect the mapping, all unmet requirements, and keep-original exceptions before cleanup; record only the user's actual review or explicit quality-tradeoff decision; never invent inspection.

```powershell
archivebench --json cleanup --output DESTINATION
```

The preview runs every check the deletion runs (hashes, savings, streams, full decode), so it can take as long. It returns `files`, `gaps`, `reclaimable_bytes`, `undo` and a `preview_id` for that exact list. A replacement that fails makes the preview fail with `cause: checks_failed` and a `blocked` list; for a job, fix or re-review it, or keep the original.

Review the dry-run list and all keep-original exceptions. Only for the authorized verified selection, with the required acceptance, delete:

```powershell
archivebench --json cleanup --output DESTINATION --execute --reviewed --preview-id PREVIEW_ID
```

Use the `preview_id` of the list the user approved. If anything changed since, nothing is deleted (`cause: preview_changed`): preview and ask again. Deletion cannot be undone. Without `--preview-id` the command still works but returns a warning.

Preserve hash, path, savings, stream and full-decode checks. A failed check keeps the original; resolve the cause before another authorized attempt. Never bypass a guard or silently broaden the selection.

Completion: cleanup affects only the requested verified replacements and reports deleted, retained and failed files. If it stops partway (`cause: stopped_midway`), report its `deleted` and `remaining` lists. Keep-original exceptions remain intact.

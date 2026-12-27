# Would another computer pay off?

[Back to the README](../README.md) · [Development checks](development.md)

`archivebench offload` compares finishing a job on this computer with sending it to another one. It is a calculation from your own numbers. It sends nothing, connects to nothing, starts nothing and changes no file.

```powershell
uv run archivebench offload offload.json          # text
uv run archivebench --json offload offload.json   # one JSON document
```

## The file

List only the files you would send. The rest of the job stays here either way and is not counted.

```json
{
  "files": [
    {"gib": 40, "source_seconds": 3600, "output_gib": {"value": 4, "basis": "assumed"}}
  ],
  "link": {
    "up_mbps": {"value": 900, "basis": "assumed"},
    "down_mbps": {"value": 900, "basis": "assumed"}
  },
  "local": {
    "decode": {"value": 0, "basis": "measured"},
    "encode": {"value": 2.5, "basis": "measured"},
    "scoring": {"value": 0.4, "basis": "measured"},
    "verification": {"value": 0.1, "basis": "measured"},
    "jobs_at_once": 1,
    "encoder_available": true,
    "free_scratch_gib": 200,
    "queue_wait_seconds": {"value": 0, "basis": "measured"}
  },
  "remote": {
    "decode": {"value": 0, "basis": "assumed"},
    "encode": {"value": 0.5, "basis": "assumed"},
    "scoring": {"value": 0.2, "basis": "assumed"},
    "verification": {"value": 0.1, "basis": "assumed"},
    "jobs_at_once": 2,
    "encoder_available": true,
    "free_scratch_gib": 500,
    "queue_wait_seconds": {"value": 600, "basis": "assumed"},
    "allows_this_footage": true
  }
}
```

| Key | Meaning |
| --- | --- |
| `gib`, `source_seconds` | Size (2**30 bytes) and duration of each source file |
| `output_gib` | Size of its output |
| `up_mbps`, `down_mbps` | Link speed to and from the other computer, in megabits (10**6 bits) per second |
| `decode`, `encode`, `scoring`, `verification` | Seconds of work per source second for one job, while `jobs_at_once` jobs run. Use 0 for a stage already counted in another |
| `jobs_at_once` | Files worked on together. One file is never split |
| `free_scratch_gib` | Free space. This computer needs room for the outputs; the other one for sources and outputs |
| `queue_wait_seconds` | Wait before the work starts |
| `power_cost_per_hour` | Optional, in your own currency, per busy hour. Reported only; it does not change the result |
| `allows_this_footage` | `remote` only. Anything but `true` means the footage is not allowed there |

Numbers written as `{"value": …, "basis": …}` must say `measured` or `assumed`. [`archivebench` records some stage times](timing.md) on this computer; nothing is read from them automatically.

## The result

- **Send time** is copy there, queue wait, work there, copy back, then the check of the returned files here. The check here is always counted, with this computer's `verification` rate, even though the other computer also verified.
- The steps are added one after another. Copies that overlap work would finish sooner.
- **Break-even link speed** is the speed, the same both ways, at which both options finish together. No number means that no speed is enough, or a needed number is unknown.
- **Bytes moved** are the sources plus the outputs.
- `local`: sending is slower, saves a tenth of the local time or less, is not allowed, lacks the encoder or space, or a needed number is unknown.
- `remote`: sending saves more than a tenth, or this computer lacks the encoder and everything about the other one is known and allowed.
- `cannot decide`: this computer cannot do the job (no encoder or no room for the output) and the other one is not proven able to.
- A saving is `assumed` when any number behind it is assumed, and those numbers are listed.

A result of `remote` is advice only. It does not permit a transfer, and nothing returned from another computer counts as verified until it is checked here.

# Ownership costs and break-even

[Back to the README](../README.md) · [Development checks](development.md)

`archivebench ownership` compares three plans for one footage set, from your own assumptions:

- **Keep originals**: the originals and any backup stay where they are.
- **Add viewing copy**: the originals stay, and a smaller viewing copy is added.
- **Replace originals after approval**: the viewing copy and any backup remain; the originals are removed only after you approve. The command changes nothing and deletes nothing.

It reports bytes and hours always. It reports money only for rates you give. A missing rate or measurement is shown as `unknown` with its reason, never as zero.

## Run it

```powershell
uv run archivebench ownership ownership.json          # text
uv run archivebench --json ownership ownership.json   # one JSON document
```

## The assumptions file

Every number is your own. The example below has sizes and hours only, so it shows what is unknown without prices.

```json
{
  "months": {"low": 12, "high": 36},
  "basis": {"rate_source": "owner estimate, not a quote"},
  "encode_hours": 4,
  "verify_hours": 1,
  "originals": {"gib": 100, "place": "local"},
  "viewing": {"gib": 10, "place": "nas"},
  "backup": {"gib": 100, "place": "nas", "kind": "full"},
  "places": {
    "local": {"cloud": false, "free_gib": 150, "watts": 10, "write_mbps": 800},
    "nas": {"cloud": false, "free_gib": 0, "disk_capacity_gb": 4000, "watts": 20, "write_mbps": 800}
  }
}
```

| Key | Unit | Meaning |
| --- | --- | --- |
| `months` | months | Horizon. A `{"low", "high"}` pair gives a range. |
| `hours_per_month` | hours | Default 730 (8760 / 12). Used for energy. |
| `currency` | code | Needed once any rate is given. Money is in this currency. |
| `basis` | text | `rate_date`, `rate_source`, `power_measurement`, `concurrency`, `uncertainty`. Echoed in the output. |
| `originals`, `viewing`, `backup` | `gib` (binary GiB) | Copy sizes and the `place` each sits in. `backup.kind` is `full`, `derivative` or `incomplete`. |
| `encode_hours`, `verify_hours` | hours | One-off work for the viewing copy (add and replace). |
| `operator_rate_per_hour` | currency per hour | Money for the work hours. |
| `footage_hours` | hours | Running time of the footage behind the sizes. Needed for the next hour of encoding. |
| `electricity_price_per_kwh` | currency per kWh | Money for energy. |
| `places.<name>.cloud` | true or false | Required. A cloud place is billed per GB-month; a local or NAS place is priced by disks and power. |
| `places.<name>.free_gib` | binary GiB | Free space before any purchase (local and NAS places). |
| `places.<name>.disk_capacity_gb`, `disk_price` | decimal GB, currency | Disks are bought whole, so the count rounds up. |
| `places.<name>.watts` | watts | Power while the place holds bytes. Energy = watts × hours per month / 1000 kWh. |
| `places.<name>.write_mbps`, `download_mbps` | megabits per second | Time to write or read a copy. Not MB/s. |
| `places.<name>.cloud_price_per_gb_month` | currency per decimal GB-month | Cloud places only. |
| `places.<name>.transfer_price_per_gb`, `retrieval_price_per_gb` | currency per decimal GB | Cloud places only: money for a new copy written there, and for a restore read from there. |
| `places.<name>.monthly_upload_cap_gb` | decimal GB per month | Cloud places only. Reports how many months a copy takes under the cap. |
| `restores` | `per_year`, `gib_each`, `source` | Restores assumed each year, their size in binary GiB, and the copy they come from (`originals`, `viewing` or `backup`). |

Units never mix inside one field: `gib` and `free_gib` are binary, `*_gb` is decimal (as disk makers and cloud bills count), and `*_mbps` is megabits per second.

## How the plans count

- Each place is priced once, however many copies it holds. A NAS that is both the viewing location and the backup destination has one disk purchase and one power bill.
- Disks: bytes over the free space are bought in whole disks of `disk_capacity_gb`.
- Monthly money: cloud storage, energy and retrieval costs.
- One-off money: disk purchases, operator time and transfer fees.
- Hours: work (encode and verify), transfer time for the viewing copy, and restore time.
- A plan with no full copy of the originals is marked `full_originals_kept: false`.
- A restore from a copy the plan does not keep is `unavailable`, and its money is unknown.

## The next hour of encoding

`next_hour` shows what one more hour of work would save: bytes, and money over the horizon. It uses this computer's recorded encode and verification times, from runs like the most recent one (at least 3 of each), and your `footage_hours`, sizes and prices.

- It assumes the next footage is like this set, and that you approve replacing its originals. Without removal, an added viewing copy saves nothing.
- Money is the difference between keeping and replacing over the horizon, per hour of work. A disk you do not have to buy counts only if your free space would have run out.
- It is `unknown`, with the reason, without enough recorded runs or `footage_hours`. Money is also unknown when a price is missing.
- It is advice only and changes no plan.

## Ranges and break-even

- A `{"low", "high"}` pair on any number gives every combination of range ends. Each result is a single value if all combinations agree, and a `{"low", "high"}` span otherwise. More than 4096 combinations are refused.
- Break-even is the first month in which an alternative plan's cumulative money is no higher than keeping the originals. It needs money for both plans. If it is not reached within the horizon, the result is `none under these inputs`. If some combinations reach it and others do not, the result says so.
- The calculation uses no predicted reuse and no income.

## Not modelled yet

- No equipment or operator time beyond the hours you give.
- No prices or sources are built in; `basis` is echoed, never checked.
- Only one restore pattern per file.
- Range corners are used for the span. A combined effect that is not monotone between corners could sit between them.

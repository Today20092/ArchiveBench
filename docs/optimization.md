# How much is the next quality gain worth?

If you already have a run, **compare its measurements first**. You can change your priorities without encoding again.

| Your question | Where to start |
| --- | --- |
| Can I save time or space with little change in the picture? | [Find your balance](web-ui.md#find-your-balance) in the app, or `archivebench optimize runs/scout`. |
| Can I see the difference? | Try the [blind A/B test](web-ui.md#compare-two-encodes-blind) on two measured encodes. |
| What did the run prove? | Open `report.html` and go to **Measured tradeoffs by format**. |
| Which untested setting should I try next? | Start a new [single-goal search](#choose-the-next-test). |

## Read the next step

Suppose five settings encode the same samples in one format. VMAF estimates picture quality. Here the score is the **lowest section mean** across the tuning samples. Higher is better.

| Sample encode time | Weakest VMAF | Gain for 30 more seconds |
| ---: | ---: | ---: |
| 30 s | 89 | — |
| 60 s | 92 | 3 |
| 90 s | 94 | 2 |
| 120 s | 94.3 | 0.3 |
| 150 s | 94.4 | 0.1 |

With a **floor of 93**, the first two settings fail. The best remaining score is 94.4.

- With **Time** priority and **0.5** tolerance, scores from 93.9 qualify. Choose 90 seconds. The next choice takes 120 seconds.
- With **0.05** tolerance, you need 94.35. Only 150 seconds qualifies. That costs 60 more seconds for 0.4 points.

These are example tuning choices. A score says little about a particular edit or grade. Check the picture and the fresh results separately.

### Where the curve bends

ArchiveBench compares complete settings within each format. A setting drops off the **3D Pareto frontier** if another matches or improves all three measures and improves at least one. The measures are higher weakest VMAF, fewer video bytes and less encoding time. Exact ties remain.

Each setting needs one frame interval and one VMAF scorer across its tuning sections. Before applying the floor, ArchiveBench selects the finest available interval, then the largest group with the same scorer. Full-frame scores take precedence. If a folder has several scoring methods, ArchiveBench makes this choice using the current formats, encoders and efforts whenever they have a complete group. Earlier settings with the same scoring method stay in the comparison. In older entries without a scorer, a valid SSIM score identifies CPU libvmaf. Other entries without a scorer stay in a separate group.

Upgrades can rescore intact older finalists without encoding again. If an automatic run falls back to CPU scoring, ArchiveBench rescores earlier GPU measurements for the active comparison on the CPU, within the remaining time. Only the selected encoders and formats determine which settings to test next.

A single newly scored setting could hide several earlier competitors in a partial run. Until the first fresh check can start, an unfinished progressive run uses the largest matching group at any depth and breaks ties in favor of finer sampling. Stopping while preparing fresh sections keeps that group visible. Existing full-frame checks keep priority. Check the scoring note in the app, report or `optimize` output (`scoring_notes` by format in JSON). [Resume in the same folder](benchmark.md#resume-and-read-the-clock) to finish rescoring.

Each chart then keeps only scores that improve as its own cost increases. Time and storage can have different **knees**. Each curve scales both axes from 0 to 1. The knee is the point farthest above the line between the endpoints, measured by `(scaled score − scaled cost) / √2`. It needs at least three points, a distance above 0.01 and no other point within 0.01 of that distance.

In the example, the time knee is 90 seconds before the floor removes two points. At 93, the remaining curve bends at 120 seconds. Your fastest acceptable choice can still be 90 seconds.

**Change from previous point** uses finite differences between neighboring measurements. From 90 to 120 seconds, the gain is 0.3 / 30 = 0.01 VMAF per extra second. The time increase is 33⅓%, or 0.09 VMAF per 10% more time. Storage uses GiB and percent more video in the same way. A zero denominator gives no rate. These sample totals exclude scoring. The lines do not predict intermediate settings.

## Set your limits

Use a run directory or its `results.json`. These commands read the measurements and leave the run, report and Preset Pack unchanged.

```powershell
archivebench optimize runs/scout --quality-floor 93 --priority time --tolerance 0.5
archivebench optimize runs/scout --priority storage --max-hours-per-hour 2 --min-saving-pct 20 --max-minutes-per-gib 5 --save-preferences keep
archivebench --json optimize runs/scout/results.json --load-preferences keep --tolerance 0.05
```

1. **Set the floor.** A pack defaults to its saved floor or 93. You can override a pack's personal floor. A fixed comparison normally has no minimum. A single goal keeps its required floor and video GiB/hour cap. A target-tuned plan keeps its highest required target. You can ask for stricter checks.
2. **Limit time and space.** Hours per input hour and GiB per input hour scale the sample totals by sample duration. Minimum video savings uses the original video rates weighted by duration. Missing rates prevent a savings check.
3. **Price the extra time.** The fastest remaining setting sets the baseline. With a minutes/GiB cap, a slower setting must save space against that baseline and stay within the cap.
4. **Choose a priority.** Keep Pareto choices within tolerance of the best remaining score. `time` picks the fastest, `storage` the smallest and `quality` the highest score. The default, `balanced`, gives quality, size and time equal weight. It divides the loss from each best value by that measure's range among the remaining choices and picks the lowest sum. Constant measures add nothing. The next ranked choice is the alternative. Tolerance affects the choices, including fastest and smallest, but leaves the curves intact.

**Example payback.** Suppose the fastest option takes 60 minutes and produces 12 GiB. Another takes 75 minutes and produces 9 GiB. The extra cost is 15 / 3 = 5 minutes per GiB saved. A cap of 5 admits it. A cap of 4 rules it out. At $2 per machine hour, those 15 minutes cost $0.50. At $0.02 per GiB per month, 3 GiB saves $0.06 a month. It takes about 8.3 months to recover $0.50.

Use your own rates for a financial comparison. ArchiveBench estimates when extra search time pays off in encoding time. To estimate total costs, also account for audio, other retained files, verification and how long you keep both copies. See [project storage](archiving.md#plan-project-space).

### Check the evidence

**Exploration** shows tuning measurements. **Validated** requires the same format, encoder, effort and quality to pass every required tuning and fresh section. Fresh checks can withhold a choice but cannot promote the runner-up or move the knee. A validated curve needs every point on that tuning curve to pass. The tuning baseline and best score remain references even without fresh checks.

Missing, duplicate or mismatched sections cannot establish a pass. Failed and incomplete choices are withheld. Fixed comparisons give starting points. For a single goal, only the frozen tuning winner can qualify. A validated result can still come from an incomplete search. No score, preference or vote approves replacement or deletion.

### How much variation is there?

Open **Limits, sample rates and uncertainty** or a step on a curve. ArchiveBench pairs the two settings on each source and subtracts the first from the second. It combines sections per source and groups copies with matching content fingerprints for these statistics. Different files from one shoot may still be related.

- With at least six matching, independent and representative sources, the report gives median changes and exact two-sided sign intervals with at least 95% coverage. Each interval covers one comparison and one measure, such as the weakest VMAF per source, encoding hours or video GiB per input hour. An interval that includes zero is inconclusive. It cannot bound the worst scene, all comparisons together, future footage or model error.
- Repeated encodes measure timing noise. For each repeated section, divide the sample standard deviation by its mean. The report gives the median of those percentages. Repeats add no independent sources. One timing per section cannot show this variation.

For a quick preset check, one search can be enough. For a paired interval, start with at least six independent clips. Single-goal searches suggest up to three scenes by default, plus one each for the darkest and grainiest parts. In Step 1 choose **Suggest up to → 6 scenes**, click **Suggest scenes again** and tick one scene per clip. In the terminal, use `--scenes 6` on a new `bench` run. Check that six different sources are represented, allow a longer time budget and leave room for fresh checks. You need two comparable settings measured on all six clips.

## Choose the next test

Start with the [usual search](benchmark.md#check-a-preset-or-search-for-one-goal). To try **Bayesian search**, select Smallest or Fastest and tick **Use Bayesian search** in the app. Or use a new folder for each command below. The second example assumes compatible footage and the first run's complete tuning data.

```powershell
archivebench bench "D:\Project\Originals" --output runs/size --goal smallest --floor 93 --purpose edit --search bayesian
archivebench bench "D:\Next\Originals" --output runs/speed --goal fastest --floor 93 --purpose edit --search bayesian --prior-run runs/size --min-improvement-pct 5
```

**What the model learns.** For each encoder and effort, Gaussian process regression fits curves to complete tuning measurements at integer quality settings. It estimates weakest VMAF, video bytes, encoding seconds and evaluation seconds (encoding plus scoring), with a spread for each. The model uses log values for size and times. With a passing choice and at least two complete observations it can propose another test. Otherwise the search can use the usual curve or try a setting between a pass and a miss.

**What it rewards.** The expected improvement is the possible percentage reduction in the best passing bytes (Smallest) or encode seconds (Fastest), weighted by probability. It accounts for the quality floor and any size cap. Within each encoder and effort, the eligible proposal with the highest expected improvement per predicted evaluation second goes first. A 6% gain in 2 seconds can beat 10% in 10 seconds.

**When to stop.** Once that encoder and effort have three complete observations, the search can stop testing that pair if every modeled gain falls below your threshold. A best expected reduction of 6% clears `--min-improvement-pct 5` but falls short of `--min-improvement-pct 9`. These are examples. Zero, the default, disables this percentage stop. Other limits still apply, including seven settings per encoder and effort. A measured 92.9 always fails a floor of 93. The threshold cannot guarantee savings or bound the gap to the best setting.

**What to check.** Read **Predictions and measurements**, the stop reasons and the untested count. A predicted spread of one standard deviation differs from the paired source intervals above. Finding the quality boundary can leave faster settings unexplored. Searching for them can take more time even when the final encode is faster. For example, 10 extra minutes of search pay back after two input hours if you save 5 minutes of encoding per hour.

See [prior runs and cache reuse](benchmark.md#reuse-a-starting-setting), [option limits](configuration.md#search-and-analysis-options) and the [synthetic comparison](roadmap.md#compare-search-accuracy). No model guarantees the best setting or visual fidelity.

## Is the next test worth its time?

With Bayesian search on, the terminal prints **Payback advice** under each proposed test and under a percentage stop. JSON has it as `worth` in `discovery.attempts` and `discovery.stops`. It is advice only. It never changes which tests run, the percentage rule or the choice.

For **Fastest**, it compares the encoding time the test is expected to save over the project with the time the test takes, including the setup and output checks recorded for the tests already run. The expected gain already includes the chance of passing, so that chance is not applied again.

| Example | Result |
| --- | ---: |
| 5-minute test, 60% chance of saving 40 minutes | +19 min, continue |
| 5-minute test, 60% chance of saving 4 minutes | −2.6 min, stop |

The verdict is **stop** when the time or per-encoder test limit is used up, or the test does not fit before the time reserved for fresh checks. It is **cannot decide** without a passing baseline, a predicted runtime or every clip's duration. For **Smallest** it is also **cannot decide**: ArchiveBench does not convert bytes saved into time or money.

By default the project is only the sampled clips. Give the footage of the whole project with `archivebench bench ... --search bayesian --project-hours 12`; this changes the advice only. It counts video encoding time and leaves out transfer. When no setup time was recorded, the advice says that it is unknown and leaves it out. The model has few observations. A stop does not mean every setting was tested.

## Did the extra testing pay off?

For either a default or Bayesian **Fastest** search, compare the first complete tuning pass with the final choice that passed fresh checks. This estimate looks back at measured results. It never changes the search, the stopping rule or the choice.

- In the app, open **Find your balance**. In the offline report, use **Measured tradeoffs by format**. Under **Does extra testing save time?**, enter a positive **Project length in hours**. The example starts at four hours, separate from the report's main duration control.
- For the Fastest example above, run `archivebench optimize runs/speed`. For scripts, `archivebench --json optimize runs/speed` returns `search_payback`. Multiply `seconds_saved_per_hour` by the input hours and subtract `extra_search_seconds` to get net seconds saved.

Suppose a 30-second sample took 52.5 seconds to encode at the first passing setting and 48.75 seconds at the final setting. Both met the tuning floor. The first setting is a baseline only. The picture, file size and fresh checks can differ.

| Calculation | Result |
| --- | ---: |
| Time saved per 30 seconds of footage | 3.75 s |
| Projected saving per source hour | 7.5 min |
| Extra testing after the first pass | 5 min |
| Break-even footage length, 5 ÷ 7.5 hours | 40 min |
| Net saving on a 20-minute clip | −2.5 min |
| Net saving on four hours, 4 × 7.5 − 5 | 25 min |

Extra testing counts elapsed time from the first complete tuning pass to the end of the search. It excludes initial preparation and the separate fresh check. For older results that record only time through pack assembly, the estimate includes that overhead (`includes_pack`).

When the setting changes, the calculator also shows how often the winner was faster and how much more or less video it would store. For example, an extra 1.25 GiB per source hour means 5 GiB more for four hours. This excludes audio and container overhead. In JSON, `search_payback.change` gives section counts, size change, `gib_change_per_hour` and the paired timing comparison. It is null when the first setting wins.

The project estimate weights longer sections more. The separate median saving gives each matched source equal weight. Its [95% interval](#how-much-variation-is-there) needs at least six independent sources and describes the paired tuning comparison. It does not account for selecting the fastest of several settings or predict a project completion time. If it includes zero, treat the speed advantage as uncertain.

The estimate needs a completed run with all trials newly measured, consistent timings, matching full-frame measurements and a validated frozen choice. It can appear even if the search left some settings untested. A cache hit, resumed trial or stricter floor that rules out either setting can hide it. If both settings took the same time, the report shows no gain and `break_even_source_seconds` is null.

Use the projection for similar footage on the same computer. It assumes other costs stay equal and scales short sample timings, including encoder startup. A single timing can be noisy. The 5% and 9% stops do not predict your project's net saving.

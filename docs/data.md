# Data

Every source this project reads, its licence quoted before the first fetch, and the checksum
the loader refuses to go without. Nothing raw is committed: `ballast trace fetch` downloads
into `data/trace/` (gitignored), verifies the SHA-256 pinned in `ballast/trace/fetch.py`, and
writes a manifest beside the file.

## The Azure LLM inference traces

Microsoft's `AzurePublicDataset` publishes two samples of production LLM inference traffic.
Each row is one request: `TIMESTAMP` (invocation time, UTC), `ContextTokens`,
`GeneratedTokens`. There is no prompt text. Here the trace supplies **arrival times only**;
what each request asks comes from 06's graded filings (below).

### Licence

Read on 2026-11-07. Both dataset pages say, in the same words:

> The data is made available and licensed under a [CC-BY Attribution License](https://github.com/Azure/AzurePublicDataset/blob/master/LICENSE). By downloading it or using them, you agree to the terms of this license.

The repository's `LICENSE` file is the Creative Commons Attribution 4.0 International legal
code (its first line: "Attribution 4.0 International"). CC BY 4.0 permits sharing and
adapting the material for any purpose, including published results, provided the source is
attributed. The trace files are not redistributed here; the loader fetches them from their
published URLs.

### Attribution

The pages ask that a publication cite the accompanying paper:

- 2023 trace: Pratyush Patel, Esha Choukse, Chaojie Zhang, Aashaka Shah, Inigo Goiri, Saeed
  Maleki, Ricardo Bianchini. "Splitwise: Efficient generative LLM inference using phase
  splitting", ISCA 2024.
- 2024 trace: Jovan Stojkovic, Chaojie Zhang, Inigo Goiri, Josep Torrellas, Esha Choukse.
  "DynamoLLM: Designing LLM Inference Clusters for Performance and Energy Efficiency", HPCA
  2025.

### Files, as fetched on 2026-11-07

| Key | Covers | Rows | Bytes | SHA-256 |
|---|---|---:|---:|---|
| `azure2023-code` | 2023-11-16, one hour | 8,819 | 320,117 | `54e9a6d2...b4f2277fb6` |
| `azure2023-conv` | 2023-11-16, one hour | 19,366 | 719,188 | `2f1e5b66...ec307767b9` |
| `azure2024-code` | 2024-05-10 to 05-16, seven days | 16,803,695 | 691,989,454 | `71de5c55...a1448f` |
| `azure2024-conv` | 2024-05-12 to 05-18, seven days | 27,303,999 | 1,135,195,393 | `a0cc9b96...213941` |

Full checksums are in `ballast/trace/fetch.py`. The 2024 files are release assets of the
repository (`dataset-llm-2024`), not files in its tree. The 2023 timestamps carry seven
fractional digits; the loader keeps six (microseconds). The 2024 code file parsed with zero
rows out of order.

### Which trace is replayed, and why

The **2024 code service**. Its hourly rate over the week runs from 2.5 requests a second (the
quietest hour) to 83.6 (the busiest), a ratio of 33, with a clear daily cycle. The
conversation service runs from 21.0 to 74.8, a ratio under 4: it never goes quiet, so
scale-to-zero has nothing to win and a scaler little to do. The question this project asks
is about traffic that rises and falls, so the code service is the one that asks it.

### Thinning: what it keeps and what it does not

Each arrival is kept with probability p (`ballast/trace/thin.py`); time is never compressed.

- **Kept**: the expected share of arrivals; the rate profile at the minute scale (the
  minute-binned rate divided by p follows the original's); the timing of rises and falls.
- **Kept exactly only for a Poisson process**: the gap distribution after rescaling by p. A
  thinned Poisson process is Poisson at rate p times the original; the synthetic test
  checks it (two-sample KS on rescaled gaps).
- **Not kept**: clustering at the scale of the original gaps. Thinning any point process
  drives it towards Poisson, so the trace's sub-second clumps are mostly broken up.
  `ballast trace shape --p <p> --window <name>` reports the gap KS statistic beside the
  minute-scale rate correlation for every window and thinning level used.

The thinning factor is printed beside every number in the README.

### The sealed windows

Sealed on 2026-11-07 with seed 20261107 under rules version 1 (`seal/windows.json`, before
any replay of any kind had run). The rules are in `ballast/trace/windows.py` and PLAN.md 2.3.

| Window | Hour (UTC) | Arrivals | Mean rate | Candidates the seed chose from |
|---|---|---:|---:|---:|
| busiest | 2024-05-15 19:00 | 301,105 | 83.64/s | 1 (no draw) |
| ramp | 2024-05-13 12:00 | 75,558 | 20.99/s | 9 |
| quiet | 2024-05-12 11:00 | 13,938 | 3.87/s | 17 |

What thinning keeps of each, at two candidate levels (seed 20261107; `ballast trace shape`;
a computation on the trace, not a timing, so the laptop is a fine place for it):

| Window | p | Kept | Share z | Gap KS | Minute-rate correlation | Peak-to-mean, original / thinned |
|---|---:|---:|---:|---:|---:|---|
| busiest | 0.05 | 15,087 | 0.27 | 0.44 | 0.71 | 1.13 / 1.23 |
| busiest | 0.10 | 30,252 | 0.86 | 0.38 | 0.82 | 1.13 / 1.17 |
| ramp | 0.05 | 3,799 | 0.35 | 0.27 | 0.86 | 1.43 / 1.42 |
| ramp | 0.10 | 7,537 | -0.23 | 0.25 | 0.93 | 1.43 / 1.53 |
| quiet | 0.05 | 702 | 0.20 | 0.07 | 0.69 | 1.61 / 1.71 |
| quiet | 0.10 | 1,375 | -0.53 | 0.07 | 0.86 | 1.61 / 1.88 |

How to read it. The kept share is always within one standard error of p. The gap KS
statistics are large on the two busy hours: the code service sends requests in sub-second
clumps, and thinning breaks those up, as the section above says it must. The minute-scale
correlation is lowest on the busiest hour because that hour is nearly flat (peak-to-mean
1.13), so there is little shape to follow and the thinned minute counts are mostly Poisson
noise; it rises with p everywhere. The thinning level for the measured replays is set in
week 2 from what three L4s serve and printed beside every number; these figures are
recomputed for it.

### The windows' arrivals, committed

A replay inside the cluster needs only the three sealed windows: 390,601 of the trace's
16,803,695 rows. `ballast windows extract` cut them from the verified trace on 2026-11-19 into
`seal/arrivals.npz` (2.3 MB: arrival time, context and generated tokens, nothing else), with a
sidecar `seal/arrivals.json` holding the seal's digest, the trace's sha256 and the extract's own
sha256. `ballast replay --arrivals seal/arrivals.npz` refuses an extract that was edited or cut
for another seal, and the schedule builder checks each window's count against the seal again.
A test shows that schedules from the extract and from the full trace are identical. The rows
are the trace's own, redistributed under its CC BY 4.0 licence with the attribution above.

### The tuning hours

The scaler is tuned on three other hours of the same trace (PLAN.md 2.6, amended 2026-11-22),
chosen on 2026-12-03 by `ballast windows tune`: the same three rules as the sealed windows,
with the three sealed hours struck out first, under a seed of their own (20261203). The file is
`tune/windows.json`, with its arrivals cut beside it in `tune/arrivals.npz` (2,478,519 bytes,
415,963 rows) and the same sidecar checks as the seal's extract.

| Tuning hour | Start (UTC) | Arrivals | Mean rate |
|---|---|---:|---:|
| busiest | 2024-05-14 18:00 | 298,181 | 82.83/s |
| ramp | 2024-05-16 12:00 | 96,475 | 26.80/s |
| quiet | 2024-05-12 12:00 | 21,307 | 5.92/s |

The quiet tuning hour is the hour after the sealed quiet window; the rule allows it (it is a
different hour, with different arrivals), and it is the trace's own night, which is what the
quiet rule asks for. The replay refuses a measured run on the tuning hours, and refuses any
window outside the seal that overlaps a sealed hour, so a sealed hour is never replayed for
tuning (`ballast.trace.windows.refuse_sealed`).

## 06's test filings

The requests are 06's 705 post-cutoff test filings (`Peter-A-P/smallprint-sec-extraction` on
Hugging Face), sent with 06's zero-shot prompt at temperature 0 and graded by 06's grader,
imported from the `smallprint` package rather than copied.

- Revision pinned: `6425850007fbeffa4ca8a3a8ea936a795c6b42f3`.
- `items.jsonl` SHA-256, as the dataset's own `SHA256SUMS` gives it:
  `13dc546b3d616ac9098c21a37ab784c9a285fb96bd5aa8e84ec0e461a13a0ed3`.
- Splits in the file: train 5,060, validation 713, pre-cutoff test 1,396, post-cutoff test
  705. Only the last is used; the loader refuses any other count.
- The filings are SEC public records; the dataset's datasheet is on its page.

An arrival is mapped to a filing by HMAC-SHA256 of the trace's name and the arrival's integer
microsecond timestamp under a public, versioned key (`ballast/trace/mapping.py`), so the same
replay sends the same filings in the same order everywhere, and a thinner replay of a window
sends a subset of the same requests.

## The tree scorers

Two XGBoost scorers, for the CPU against GPU table (PLAN.md 2.10), each pinned by sha256 in
`ballast/scorers/models.py`:

- **09's card risk scorer** (17 features, 1,496 trees): `champion.onnx` at
  [realtime-risk-platform](https://github.com/Peter-A-P/realtime-risk-platform) v1.0.0, MIT,
  fetched from that commit.
- **17's transfer scorer** (49 features, 692 trees): the export of its arm G on IBM's HI-Small,
  at one hop, seed 0 ([transaction-graph-fraud](https://github.com/Peter-A-P/transaction-graph-fraud),
  MIT). 17 publishes no copy to fetch, so it is committed here as `scorers/transfer-fraud.onnx`.
  It was trained on IBM's synthetic "Transactions for Anti Money Laundering" (Altman et al.,
  2023; Community Data License Agreement, Sharing 1.0, https://cdla.dev/sharing-1-0/). It holds
  split thresholds and leaf weights, not transactions.

The rows they score are drawn by seed from the models' own split thresholds, so either project's
data is not needed and no accuracy is claimed from them.

## Models

06's fine-tunes, public on Hugging Face: `Peter-A-P/smallprint-2b` (Apache-2.0 per its card;
revision `4eb4b9307cc0d55634581c7863a723ec8812d2bc` on 2026-11-07) and
`Peter-A-P/smallprint-7b-gptq`.

16's fine-tuned form readers are public on Hugging Face as of 2026-11-07 (the
`Peter-A-P/legible-2b-*` and `legible-4b-*` repositories, one per training set), which
answers the week-0 question PLAN.md section 6 asked: the vision stretch has weights to serve.
Which checkpoint, its licence and its test pages are settled when the stretch is reached; it
is still the first thing to drop.

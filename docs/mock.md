# The mock, fitted to the L4

The CPU mock (`ballast/replay/mock.py`) stands in for vLLM on k3d, where the scaler is tuned
(PLAN.md section 6, amended 2026-11-22). Its service time is fitted to what one L4 did with
06's 2B. These numbers are development measurements used as the mock's parameters; none of them
is a result, and none is reported.

## Where the numbers come from

The first GPU session, 2026-12-03, us-east-1, one g6.xlarge (NVIDIA L4) on demand, vLLM
v0.30.0 with 06's command line (`values-eks-l4.yaml`), the replay client on the on-demand
system node in the same cluster. Two development replays of 10 minutes each, retries off:

| Replay | Requests | Failed | In flight (median, max) |
|---|---:|---:|---|
| quiet window, p 0.05 | 110 | 0 | about 1, 4 |
| ramp window, p 0.1 | 970 | 0 | 11, 33 |

From the quiet replay, close to one request at a time:

| | p5 | median | p95 |
|---|---:|---:|---:|
| Time to first token | 0.14 s | 0.30 s | 0.55 s |
| Prompt, tokens (Gemma's tokenizer) | 2,763 | 3,354 | 4,415 |
| Answer, tokens | 195 | 210 | 224 |
| Decode, ms a token | 20.0 | 21.4 | 24.4 |

Decode slows as the batch fills. Median ms a token by requests in flight when the request was
sent (both replays, 1,080 requests): 21.5 at 0 to 1, 23.3 at 2 to 5, 28.2 at 6 to 11, 28.3 at
12 to 19, 36.9 at 20 to 33. In flight at send is a rough proxy for the batch a request decodes
in, so the slope is approximate: about 0.6 ms a token for each other request, if the batch
were the only cause.

## The fit (`values-k3d-l4.yaml`)

| Mock setting | Value | From |
|---|---:|---|
| `maxNumSeqs` | 64 | vLLM's `--max-num-seqs` in `values.yaml` |
| `prefillMsPer1k` | 110 | median time to first token per 1,000 of the mock's own token estimate (characters / 4, 1.26 times fewer than Gemma's count) |
| `decodeMsPerToken` | 21.5 | median decode, one request at a time |
| `decodeMsPerRunning` | 0.3 | fitted with `prefillStall`, below |
| `prefillStall` | 1.0 | each prompt prefilling beside a request makes its decode steps that much longer (vLLM's chunked prefill shares the step) |
| `outputTokens` | 210 | median answer length |
| `workSigma` | 0.09 | lognormal spread of answer length: puts the unloaded p95 at 1.16 times the median, as measured |

The batch slope alone (0.6, no stall) matched the loaded median but not the tail: replaying the
same two ramp and quiet minutes in the simulation (`ballast/tune/sim.py`, the same model) gave
a p95 of 7.2 s against the 8.7 s measured. Prefill competing with decode is what fattens the
tail when arrivals bunch, so the two were fitted together on a small grid against the four
measured numbers:

| | Measured | Fitted model |
|---|---:|---:|
| quiet, p 0.05: median, p95 | 4.77 s, 5.71 s | 4.97 s, 5.80 s |
| ramp, p 0.1: median, p95 | 6.23 s, 8.71 s | 6.86 s, 8.54 s |

The median comes out a tenth slow and the p95 within a fiftieth, which errs towards adding
replicas sooner. The mock and the simulation share these values.

## What it does not imitate

Prefix caching (the shared system prompt makes vLLM's prefill shorter and more variable than a
linear cost), and the exact way vLLM schedules a step. None of
them moves the queue the scaler reads by much at these loads; the check is that a replay on
k3d against the fitted mock and the same replay on the L4 give similar latency, which the
week-2 tuning runs before freezing the thresholds.

One consequence for the scaler: at about 2 requests a second one L4 had 11 requests in flight
and none waiting, because vLLM runs up to 64 at once. `vllm:num_requests_waiting` stays at
zero until a replica is full, so a threshold on it adds a replica only once latency has
already grown. C therefore scales on running requests first (PLAN.md 2.6, amended
2026-12-03; docs/tuning.md).

Until 2026-12-03 the mock stopped decoding at the length of its 36-character canned answer, so
every k3d replay before then ran answers of at most 36 tokens. The k3d confirmation of the
scaler caught it (docs/tuning.md); a test now holds the full token count.

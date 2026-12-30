# The engines on one card, and the tree scorers

How the engine table and the scorer table are measured (PLAN.md 2.12 and 2.10). The tables are
in the README, filled by `ballast report`. Both were measured in one session on 2026-12-30.

## What came out

**The three engines are nearly the same on this card.** Against vLLM's rate, Triton's was 1.00 to
1.03 and TensorRT-LLM's 0.97 to 1.00, with no failed request in any run and the share of fully
right answers within a point or so. Triton's lead cannot be credited to Triton: its image carries a
newer vLLM.

**No engine makes one card fast enough under load.** Each answers 94 to 96% of requests inside the
4.95 s target at one in flight and 0 to 1% at four. The largest difference is at two, where an
answer takes almost exactly the target: 58% [51, 64] for vLLM, 62% [56, 68] for Triton and 34%
[29, 41] for TensorRT-LLM. There, 3% of speed moves many answers across the line.

**The tree scorers cross over with the size of the call.** At one row a call ONNX Runtime on the
CPU is quicker and costs about a twentieth (09's model) and a seventieth (17's) of the L4 per
score. At 64 rows the CPU is still the cheaper, narrowly for 09's. At 1,024 the L4 costs about an
eighth (09's) and a quarter (17's) as much. A scorer that answers one transaction at a time has no
use for the card; one that scores a backlog does.

## The engines

The same weights, 06's 2B in bf16, on one g6.xlarge (L4) under three servers:

| | Version | Image | How it is started |
|---|---|---|---|
| vLLM | 0.30.0, the version behind every other number here | the session's own | `templates/deployment.yaml` |
| Triton Inference Server | 2.74.0, with vLLM 0.31.0 inside | NVIDIA's 26.10 vLLM image | its OpenAI frontend and vLLM backend, `templates/configmap-engine.yaml` |
| TensorRT-LLM | 1.3.0, PyTorch backend | NVIDIA's 1.3.0 release image | `trtllm-serve`, `templates/configmap-engine.yaml` |

The images are pinned by digest in `deploy/versions.env`. Triton ships no image with vLLM
0.30.0; 26.10 is the nearest, so the gap between the first two rows is the server and one
minor version of vLLM together. All three get the same context length (10,240), batch ceiling
(64), type, and prefix cache on, read from one set of chart values.

The share of the card differs. vLLM gets 0.9 of it. TensorRT-LLM gets 0.9 of what the weights
leave free. Triton's vLLM gets 0.8: on 2026-12-30 Triton already held 3.2 of the 22 GiB when the
vLLM inside it started, and at 0.9 that vLLM refused to start (GitHub run 52645522770). So Triton
has less room for its prefix cache, which is part of what serving through it costs on this card.

**TensorRT-LLM's attention code.** With its default for this model, `attn_backend: TRTLLM`, 1.3.0
loaded the weights on the L4 and then stopped in its warm-up, on every start: "Head size 512 is
not supported by MMHA" (GitHub run 52645522770). Gemma 4's full-attention layers have heads 512
wide. The chart now asks for `FLASHINFER`, which 1.3.0's Gemma 4 code sends to a different kernel
on cards before Blackwell.

**What is measured.** The question is how many requests a second the card answers inside the
4.95 s target. On the L4, vLLM alone is inside it for 97% of requests at one in flight and 1%
at eight, so the levels are 1, 2, 4 and 8, and 64 for the most each engine can push through.
Levels up to eight answer a third of the 705 filings each, the same third for every engine, so
the comparison is paired by filing. The order of the runs keeps a third from coming back until
the other two have been read, so no engine is served its prompts from its own cache.

**The same prompt.** Each server renders the chat template and tokenises it in its own code.
vLLM's hands the template each message as a list of parts, and for a list the template writes a
space after the system message; Triton's hands it a string, for which it does not. Triton's start
script writes the space for a string too, which makes the text and the tokens the same as vLLM's
(compared on one filing with the model's own tokenizer, 2026-12-30). TensorRT-LLM needs nothing.
Every run then asks about one filing before its clock starts and stops unless the server counts
3,453 prompt tokens, vLLM's count in every run so far (`ballast/engines.py`). That check stopped
Triton's first run at 3,451: the script had also removed the template's start token, on the wrong
belief that vLLM 0.31 would add a second one.

**What the intervals cover.** Requests, by bootstrap, in one run of each level. They do not
cover a second machine or a second day.

## The tree scorers

09's card risk scorer (17 features, 1,496 trees) and 17's transfer scorer (49 features, 692
trees), both XGBoost models exported to ONNX (docs/data.md):

- **ONNX Runtime**, in the caller's process on one thread of a t3.large, which is how 09 runs it.
- **Triton with its FIL backend on the L4**, called over localhost by a client in the same pod.
- **The same FIL models on that machine's CPU**, to separate what the server costs from what
  the card gives. This arm is not priced.

FIL does not read ONNX, so `ballast/scorers/models.py` writes the same trees in XGBoost's own
JSON. The benchmark compares 4,096 scores with ONNX Runtime's before it times anything and
stops at a difference over 1e-4, the tolerance 09 set for its own export. In the smoke test on
2026-12-29 (GitHub run 52636684601, Triton on the runner's CPU) the largest was 3.4e-6, and in the
measured runs 2.9e-6.

The rows are drawn by seed from each model's own split thresholds, or the next number below
one, so every split can go either way. They are not transactions, and the table says nothing
about accuracy. Batches are 1, 64, 1,024 and 16,384 rows, and 131,072 on the card. US$ per
million scores is the machine's hourly price over what one caller got through.

The t3.large is a burstable machine and also runs the cluster's own parts. The engine runs are
over before the scorers start, so no replay client shares it.

## Running it

`scorers-smoke` (Actions, no AWS, no cost) checks the image, the converted trees and the client
against a real Triton. Run it after changing `ballast/scorers` or `TRITON_IMAGE`. There is no
such rehearsal for the engines, which need a GPU.

The measured run is one session opened with `values-eks-coldstart.yaml`, so no GPU is rented
until an engine asks for one:

```
ESTIMATE=7 HOURS=6 OPEN_VALUES=values-eks-coldstart.yaml PURPOSE="Measured: engines and tree scorers" \
PLAN="engines" powershell -File tools/awake.ps1 tools/drive_session.sh > engines.log 2>&1
```

It dispatches `engines.yml`: each engine is a separate release on its own machine, two at a
time (the on-demand quota is 8 vCPU), then the scorers. An engine that restarts twice is
given up and the others go on; its server log is kept with the run. The session of 2026-12-30
took three runs of the workflow: 52645522770 (vLLM and the scorers), 52667443996 (TensorRT-LLM)
and 52671781371 (Triton), after the failures described above. Afterwards, with the
artifacts downloaded and the day's `prices` file committed:

```
uv run ballast extract-single <run dir>... --prices prices/<date>.json
uv run ballast report
```

# Performance architecture — v1.7

The full design is documented in `ARCHITECTURE.md`. This file is the tuning/measurement quick reference.

## Latency budget

Default architecture:

```text
0 ms       source detection/token protection
0 ms       Google NMT requests start (when configured)
150 ms     warm local FastMT hedge starts
750 ms     first-visible soft deadline
4000 ms    fast-stage hard deadline
background quality converges independently
```

The soft deadline is not a promise that Discord renders a message in exactly 750 ms; Discord/webhook/network delivery adds its own latency. It is the maximum time the listener intentionally waits for translation before creating a visible linked copy.

## Optimize the right metric

Primary product metric:

```text
room_first_visible
```

Secondary:

```text
google_nmt
fastmt_batch
google_tllm_quality
gemini_quality
qwen_semantic
refine_fastmt
room_final_quality
```

A 10-second background quality refinement is acceptable if first-visible is 500–1000 ms and the existing message improves in place. A 10-second blank room is not.

## Commands

```powershell
.\scripts\models.ps1 fastmt-test
.\scripts\models.ps1 cloud-test
.\scripts\models.ps1 realtime-test
.\scripts\self-check.ps1
```

Then use Discord `/performance` after 20–50 representative messages.

## 4-vCPU / 16-GB local profile

```dotenv
FASTMT_CPU_THREADS=4
FASTMT_COMPUTE_TYPE=int8
FASTMT_BEAM_SIZE=1

QWEN_CPU_THREADS=2
QWEN_BLAS_THREADS=2
QWEN_HIGH_PRIORITY=false
QWEN_CONTEXT_SIZE=2048

CLOUD_HEDGE_DELAY_SECONDS=0.15
FIRST_VISIBLE_SOFT_DEADLINE_SECONDS=0.75
FIRST_VISIBLE_HARD_DEADLINE_SECONDS=4.0
```

Do not increase Qwen priority/threads to improve room latency; Qwen is intentionally a background quality tier in this design.

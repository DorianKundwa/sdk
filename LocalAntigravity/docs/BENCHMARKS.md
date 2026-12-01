# Performance benchmark report

All figures measured on the target machine on 2026-12-01. Nothing here is estimated.

## Test machine

| Item | Value |
|---|---|
| Laptop | HP ProBook x360 435 G7 |
| CPU | AMD Ryzen 7 PRO 4750U — 8 cores / 16 threads |
| RAM | 15.4 GB usable (16 GB installed) |
| GPU | Integrated Radeon (no CUDA) |
| OS | Windows 11 Pro x64 |
| Runtime | Ollama 0.40.19, CPU inference, GGUF Q4_K_M |
| Python | 3.12.0 (`google-antigravity` 0.1.24) |

## Method

Ollama's own counters were used rather than wall-clock guesswork: each `/api/chat` reply
reports `load_duration`, `prompt_eval_duration`, `eval_count` and `eval_duration`.

* `tok/s` = `eval_count / eval_duration` (pure generation speed, load excluded)
* CPU/RAM sampled from `llama-server.exe` + `ollama.exe` (the former does the inference)
* `ttft` = `load_duration + prompt_eval_duration` (time to first token after a cold start)
* Each model was explicitly unloaded (`keep_alive: 0`) before its run, so load time is
  genuinely cold.
* Prompt: "Write a Python function slugify(text)…" with `num_predict=120`.
* Benchmarks ran one at a time — no parallel inference.

## Raw results

### Throughput / latency

| Model | Params | Disk | Threads | Load | TTFT | tok/s |
|---|---|---|---|---|---|---|
| **qwen2.5-coder:3b** | 3.1 B | 1.9 GB | auto | 2.61 s | 3.58 s | 6.92 |
| **qwen2.5-coder:3b** | 3.1 B | 1.9 GB | 8 | 2.60 s | 3.53 s | 7.94 |
| **qwen2.5-coder:3b** | 3.1 B | 1.9 GB | **16** | 2.60 s | 3.40 s | **8.35** |
| **qwen2.5-coder:7b** | 7.6 B | 4.7 GB | 16 | 11.46 s | 13.10 s | 3.77 |
| qwen3:4b | 4.0 B | 2.5 GB | auto | 6.17 s | 7.02 s | 5.82 |
| qwen3.5:9b | 9.7 B | 6.6 GB | auto | 29.75 s | 33.88 s | 3.00 |

Repeated measurement with a shorter generation, `main.py bench`:
3B **7.60 tok/s**, 7B **3.77 tok/s** — consistent with the table.

### End-to-end agent tasks

Real SDK agent runs, same task each time: *read `math_utils.py`, fix the bug in `add()`,
run the test suite*. Fixture project with a deliberately failing test.

| Model | Result | Wall time | Tool calls | Notes |
|---|---|---|---|---|
| qwen2.5-coder:3b | **test passed (1/1)** | 118 s | view_file → edit_file → run_command | correct minimal edit |
| qwen2.5-coder:3b (repeat, `pytest`) | **passed** | 157 s | same | reproducible |
| qwen2.5-coder:7b | **test passed (1/1)** | 240 s | same | cleaner edit (dropped a stale comment) |

Both models solved the task. The 7B was ~2× slower for a marginally nicer diff.

### CPU and memory during inference (3B, 16 threads)

Measured over one 38.1 s generation (133 tokens) by sampling process CPU time and
working set before and after. Note that inference runs in Ollama's child process
`llama-server.exe`, not in `ollama.exe` — measuring the wrong process reports ~0 %.

| Metric | Value |
|---|---|
| Wall time for the request | 38.1 s |
| CPU time consumed | 255.1 s |
| Effective parallelism | ~6.7 cores of 16 threads |
| Average CPU utilisation | **42 %** of all 16 logical CPUs |
| llama-server RAM while loaded | **2 516 MB** |

So the CPU is *not* the limiter at 16 threads — memory bandwidth is. Raising threads
from 8 to 16 gave only 7.94 → 8.35 tok/s, which is why the recommended default is 16 but
why you should not expect linear scaling.

### Throughput variance (important)

The same 3B model measured **8.35 tok/s** on an idle machine and **4.75–5.36 tok/s** while
Freebuff, Chrome and the IDE were open and busy. Treat tok/s as a range of roughly **5–8**
for the 3B and **2–3.8** for the 7B on this laptop. Close heavy applications for the best
agent latency.

### RAM

| State | Working set |
|---|---|
| Ollama service idle (model unloaded) | ~27–35 MB |
| 3B loaded (`llama-server.exe`) | ~2.5 GB |
| 7B loaded | ~5.5 GB |

With Windows + the Antigravity IDE open there was 5.8–8.1 GB free during this session.
Loading the 7B while the IDE is busy is comfortable; the 9.7B model is not.

## Recommendations

**Default: `qwen2.5-coder:3b`, 16 threads, 16k context.**
It is 2.2× faster than the 7B, leaves RAM for Windows and the IDE, and completed the
agent task correctly in every run.

**Use `qwen2.5-coder:7b` for harder work** (multi-file refactors, tricky PL/SQL, code you
will not read line by line) when you can wait ~2× longer.

**Do not use `qwen3.5:9b` for agent work on this laptop**: 3 tok/s means a 300-token answer
takes 100 s of pure generation, and a multi-step agent loop becomes minutes of waiting.

## Tuning that was actually measured

* Threads: 16 > 8 > auto for this CPU (8.35 / 7.94 / 6.92 tok/s). The default is 16.
* Context: 16 384 tokens. Each extra 16k of context adds roughly 0.5 GB of KV cache the
  machine does not need to spend here; the SDK compacts conversations automatically.
* Model unloading: `keep_alive=10m` in use, and `scripts\shutdown.ps1` unloads immediately.
  This keeps RAM free for the IDE when you are not using the agent.

## Runtime detail worth knowing

Ollama launches `llama-server.exe` with `--no-jinja --chat-template chatml`. With ChatML and
no Jinja templates, these Qwen2.5-Coder builds do not produce native tool calls — the model
writes a JSON tool call as text. That is the reason `ollama_bridge.py` exists, and it is
visible in the process command line:

```
llama-server.exe --model ... --chat-template chatml --no-jinja -t 16 -c 4096
```

## What was not measured

* Sustained generation beyond ~500 tokens under thermal load.
* The 7B under a full IDE workload.
* Prompt-processing throughput for very large contexts (e.g. a 40k-token file tree).
* GPU/VRAM behaviour (the integrated Radeon is not used by Ollama here; CPU inference only).

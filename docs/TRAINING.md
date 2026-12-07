# Toward SEEK's own model: what it really takes

## Where SEEK stands

SEEK today is an **agent system** with its own code for orchestration, memory, tools, machine
control, safety, UI and evaluation. Its **reasoning** comes from a backend model it does not own:
Claude via API, or an open-weight model via Ollama. Calling SEEK a new foundation model would be
false. It is, however, already a system you can swap and train intelligence into, because every
interaction produces structured, rateable trajectories in a format that transfers to open models.

There are three different things people mean by "its own model". They differ in cost by about
five orders of magnitude.

| Path | What you get | Compute | Data | Rough cost | Realistic? |
|---|---|---|---|---|---|
| **A. Fine-tune open weights** (LoRA/QLoRA SFT, then DPO, then RL) | A model you own and run, specialized for SEEK's tools, your tasks and your style | 1 GPU (24–80 GB), hours to days | 1k–20k good trajectories | $10–$2,000 | **Yes. Start here.** |
| **B. Continued pre-training + full post-training** of an open base | Deeper domain knowledge, your own post-training recipe | 8–64 GPUs, days to weeks | 1–100B domain tokens + 10k–100k+ instruction/agent samples | $10k–$500k | Feasible for a funded team |
| **C. Pre-train from scratch** | Weights with no upstream dependency | Thousands of GPU-days or more | Trillions of clean, licensed tokens | $100k for a weak 7B; $100M–$1B+ for frontier class | Only for well-funded labs |

### Why path C costs that much (worked estimate)

Training compute is about `6 × parameters × tokens` FLOPs.

- A 7B model on 2T tokens needs 6 × 7e9 × 2e12 = **8.4e22 FLOPs**.
- An H100 delivers about 1e15 dense BF16 FLOP/s at peak, and around 40% utilization in practice
  (4e14 FLOP/s). That gives 2.1e8 GPU-seconds, about **58,000 H100-hours**, or roughly
  **$120k–$180k** at $2–3 per GPU-hour.
- Budget **2–3×** that for failed runs and ablations, plus the data pipeline (crawling, dedup,
  filtering, licensing), evaluation, and post-training (instruction tuning, preference
  optimization, RL for tool use).
- The result would be a model clearly **weaker** than today's best open-weight models. Those were
  trained with 10–100× more compute and years of data and recipe work. Frontier models use roughly
  1e25–1e26+ FLOPs.

So the practical way to give SEEK intelligence you own is **path A, then RL on your own
tasks**. Revisit B once you have proprietary data that no open model has seen.

## Path A, step by step

### 1. Collect trajectories (built in)
Use SEEK for real work. Rate tasks 👍/👎 in the transcript. Every task already records the full
loop: context, reasoning-visible text, tool calls, tool results and the final answer.

**Data provenance matters.** Each exported trajectory records which backend produced it.
Commercial providers' terms, Anthropic's included, restrict using model outputs to develop
competing models. Read the current terms before training on Claude-generated trajectories, and
assume you may not. Clean sources are:
- trajectories produced by an **open-weight model** whose license permits it (run SEEK on the
  Ollama backend for data collection),
- demonstrations **you** write or substantially edit,
- **verifiable synthetic tasks**, where an eval check grades the outcome (step 4),
- public datasets whose licenses allow training.

### 2. Export and prepare
```bash
python -m seek export data/export.jsonl --min-rating 1
python training/prepare_dataset.py data/export.jsonl --out training/data --exclude-source Claude
```
This produces `train.jsonl` and `val.jsonl` in the standard `{"messages", "tools"}` chat format with
`tool_calls` and `tool` roles. Most chat templates (Qwen, Llama, Mistral) and TRL's `SFTTrainer` accept
it directly.

### 3. Supervised fine-tuning (LoRA)
Choose an open base with good tool calling and a permissive license, ideally a 7B–14B Qwen,
Llama, Mistral or Gemma instruct model. Fine-tune it with QLoRA on one 24 GB GPU (an 8B model
fits) or LoRA on one 80 GB GPU (up to about 32B). Use TRL, Axolotl or Unsloth.

Starting hyperparameters: rank 16–64, learning rate 1e-4 to 2e-4, 2–3 epochs, context 16k–32k,
and loss on assistant turns only.

These training scripts are not shipped yet because they could not be tested here (no GPU in this
build environment). The command shape for TRL is
`trl sft --model_name_or_path <base> --dataset_name training/data --use_peft --lora_r 32 ...`.
Check your TRL version's documentation for the exact flags.

### 4. Evaluate, then improve with preferences and RL
- **Serve it:** `ollama create seek-1 -f training/Modelfile.example` (base + LoRA adapter, or a
  merged GGUF). Select **Ollama → seek-1** in Settings.
- **Measure:** `python -m seek eval agentic --backend ollama`, and compare against the base model
  and against Claude. Only keep changes that move the scores.
- **DPO:** pairs of 👍/👎 answers to similar prompts teach preferences cheaply.
- **RL with verifiable rewards:** SEEK's eval checks (code runs, tests pass, the file contains X, the
  answer matches) are reward functions. Generate many task variants, sample several trajectories
  each, reward with the checks, and optimize with GRPO/PPO (TRL supports GRPO). This is the main
  remaining lever for making a small model a competent agent on your workloads.

### 5. Iterate
Collect, export, train, evaluate, deploy, and repeat. Keep a frozen held-out eval set so you can
tell real progress from overfitting.

## A realistic first month

| Week | Goal |
|---|---|
| 1 | Use SEEK daily on the Ollama backend with a strong open model and rate everything. Write 30 eval cases from your real tasks. |
| 2 | Export and run a QLoRA SFT on an 8B model (rented GPU, a few hours). Evaluate against the base model. |
| 3 | Build verifiable task generators for your top workflows and do a first GRPO run. |
| 4 | Pick the best checkpoint, make it the default local backend, and keep Claude as the fallback for hard tasks. |

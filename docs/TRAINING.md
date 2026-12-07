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

## Path A for $0: the improvement loop

Everything below runs on free resources: your own PC for data, and a free cloud GPU for training.

```
 practice (your PC, Ollama) ─► export ─► prepare ─► fine-tune (free Colab/Kaggle GPU) ─► install in Ollama ─┐
        ▲                                                                                                │
        └──────────────────────────── SEEK practices with the new model ◄────────────────────────────────┘
```

### 1. Practice: free, verified training data
```bash
ollama pull qwen3:4b                          # the base model you will improve (Apache-2.0)
python -m seek practice --backend ollama -n 200 --samples 2
```
`seek practice` generates fresh tasks whose result a program can check: arithmetic, CSV
analysis, log searching, writing functions that must pass hidden tests, and fixing bugs so a test
passes. SEEK attempts each one with its full agent loop and tools. Each attempt is graded
automatically, and **only verified successes are kept**, rated 👍. `--forever` keeps practicing in rounds
until you press Ctrl+C. Pass rates per family appear in the Evals panel under the suite "practice".

This is rejection-sampling fine-tuning (also called STaR): the model learns from its own best
verified attempts. Two consequences follow:
- It can only learn tasks it **sometimes** gets right. Use `--samples 4` on hard families so rare
  successes are found.
- What it gets better at is what it practices. Add task families that mirror your real work in
  `seek/learning/practice.py` (a family is one function that returns a task plus checks); those teach
  the most. Your own 👍-rated real tasks are added to the data automatically.

Practice runs with no human present, so every tool is pre-approved for those tasks, which includes
running the Python the model writes. Run it on a machine or VM you are comfortable with.

**Data provenance:** trajectories produced by Claude may not be usable for training a competing
model under Anthropic's terms. Collect training data on the Ollama backend and pass
`--exclude-source Claude` when preparing (below). Practice data from an Apache-2.0 model is yours to
train on.

### 2. Export and prepare
```bash
python -m seek export data/export.jsonl --min-rating 1
python training/prepare_dataset.py data/export.jsonl --out training/data --exclude-source Claude
python training/finetune_free.py --data training/data --check     # counts and length estimates, no GPU needed
```
Aim for at least a few hundred rows before your first run. A thousand or more is better.

### 3. Fine-tune on a free GPU
Open `training/SEEK_finetune.ipynb` in **Google Colab** (free T4) or **Kaggle** (about 30 free GPU
hours a week), switch the runtime to GPU, run the cells, and upload `train.jsonl`, `val.jsonl` and
`finetune_free.py` when asked. The notebook runs QLoRA with Unsloth on Qwen3-4B, learning only
SEEK's own turns, and exports a quantized GGUF. Expect about 0.5–3 hours for a few thousand rows.
Free sessions can be cut off, so start with a smaller dataset or one epoch if that happens.

`finetune_free.py` was written without access to a GPU or model downloads. Its data checks are
tested, but the training step is not. If a library has changed its API, the error will name the
line to adjust.

### 4. Install and compare
```bash
bash training/install_model.sh ~/Downloads/unsloth.Q4_K_M.gguf seek-1 qwen3:4b
```
Then compare the models on identical tasks. Set the Ollama model in Settings, or edit
`data/settings.json`, and run the same seed for both:
```bash
python -m seek practice --backend ollama -n 50 --seed 1      # once with qwen3:4b, once with seek-1
```
Keep the new model only if it scores higher. Also run `python -m seek eval agentic --backend ollama`.

### 5. Repeat
Each round, the better model produces harder successes, which train the next model. Keep a fixed
seed set for comparisons so you are measuring real progress. Expect gains to flatten after a few
rounds on the same task families. New families, more samples, a larger base (8B fits a free T4)
and your own real tasks get it moving again.

### Beyond SFT
- **DPO:** pairs of a passing and a failing attempt on the same task (`--keep-failures` keeps the
  failures rated 👎) teach preferences. TRL's `DPOTrainer` runs on the same free GPUs.
- **RL with verifiable rewards (GRPO):** the practice checks are reward functions. This is the
  strongest technique for agent skills, but it needs more GPU time than free tiers comfortably give.

## What "free" cannot buy

- **Pre-training from scratch** (path C) is not possible on free resources at any useful size. The
  smallest model that can follow instructions and use tools needs thousands of GPU-hours plus
  a curated corpus of trillions of tokens.
- **A model that can do anything.** A fine-tuned 4B–8B model running on a PC becomes good at what it
  has practiced and stays weaker than frontier models at open-ended reasoning. The practical
  setup is the one SEEK is built for: your own model for routine work and private data, with a
  stronger backend for the hardest problems. SEEK's tools, memory and machine control work the
  same with either.

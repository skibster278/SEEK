"""Fine-tune SEEK's own model for free on a Google Colab or Kaggle GPU.

What it does: QLoRA supervised fine-tuning of an open-weight model (default Qwen3-4B, Apache-2.0)
on SEEK's verified trajectories, then exports a quantized GGUF that Ollama can run on your PC.

Free GPUs (limits change; check the sites):
  * Google Colab: free T4 (16 GB), sessions of a few hours, not guaranteed at busy times.
  * Kaggle notebooks: about 30 GPU hours a week (T4 x2 or P100), with phone verification.
A 4B model with a few hundred to a few thousand trajectories trains in roughly 0.5–3 hours on a T4.
8B also fits a T4 with 4-bit loading but is slower; use --max-len 6144 if you run out of memory.

How to run:
  1. On your PC:  python -m seek practice --backend ollama -n 200      (free, verified data)
                  python -m seek export data/export.jsonl --min-rating 1
                  python training/prepare_dataset.py data/export.jsonl --out training/data --exclude-source Claude
  2. Upload training/data/train.jsonl (+ val.jsonl) and this file to Colab/Kaggle, with a GPU runtime.
  3. In a notebook cell:  !pip install -q unsloth
                          !python finetune_free.py --data . --base unsloth/Qwen3-4B-unsloth-bnb-4bit
  4. Download seek-gguf/*.gguf, then on your PC:  bash training/install_model.sh <file.gguf> seek-1 qwen3:4b
  5. In SEEK: Settings -> Ollama model = seek-1. Run `python -m seek practice` again and compare pass
     rates with the base model. Keep the better one, and repeat.

`--check` validates the data and prints token estimates without a GPU or any ML libraries.
This script could not be run in the environment it was written in (no GPU, no model downloads),
so the data checks are tested but the training call is not: if a library API has moved, the error
will point at the line to adjust.
"""
from __future__ import annotations

import argparse
import inspect
import json
import sys
from pathlib import Path


def load_rows(path: Path) -> list[dict]:
    rows = []
    for line in path.read_text().splitlines():
        if line.strip():
            row = json.loads(line)
            assert row.get("messages") and any(m["role"] == "assistant" for m in row["messages"]), "row without assistant turns"
            rows.append(row)
    return rows


def check(data_dir: Path) -> tuple[list[dict], list[dict]]:
    train, val = data_dir / "train.jsonl", data_dir / "val.jsonl"
    if not train.exists():
        sys.exit(f"{train} not found. Create it with training/prepare_dataset.py (see this file's docstring).")
    tr = load_rows(train)
    va = load_rows(val) if val.exists() else []
    chars = [len(json.dumps(r)) for r in tr]
    print(f"train rows: {len(tr)}  val rows: {len(va)}")
    if chars:
        print(f"approx tokens per row: median {sorted(chars)[len(chars) // 2] // 4}, max {max(chars) // 4}"
              " (tool schemas included; rows longer than --max-len are dropped)")
    if len(tr) < 100:
        print("warning: under ~100 rows the model will barely change. Practice more first: python -m seek practice -n 200")
    return tr, va


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="training/data", help="folder with train.jsonl (and val.jsonl)")
    ap.add_argument("--base", default="unsloth/Qwen3-4B-unsloth-bnb-4bit",
                    help="open-weight base; its Ollama counterpart must be used in install_model.sh")
    ap.add_argument("--max-len", type=int, default=8192)
    ap.add_argument("--max-rows", type=int, default=0, help="train on a random subset (free GPUs: ~1200 rows per session is realistic)")
    ap.add_argument("--epochs", type=float, default=2)
    ap.add_argument("--lr", type=float, default=2e-4)
    ap.add_argument("--rank", type=int, default=32)
    ap.add_argument("--out", default="seek-lora")
    ap.add_argument("--gguf", default="seek-gguf", help="output folder for the Ollama-ready GGUF ('' to skip)")
    ap.add_argument("--quant", default="q4_k_m")
    ap.add_argument("--check", action="store_true", help="only validate the data")
    a = ap.parse_args()

    train_rows, val_rows = check(Path(a.data))
    if a.check:
        return
    if a.max_rows and len(train_rows) > a.max_rows:
        import random

        random.Random(3407).shuffle(train_rows)
        train_rows = train_rows[:a.max_rows]

    from unsloth import FastLanguageModel, is_bf16_supported  # noqa: I001  (unsloth must be imported first)
    from unsloth.chat_templates import train_on_responses_only
    from datasets import Dataset
    from trl import SFTConfig, SFTTrainer

    model, tok = FastLanguageModel.from_pretrained(model_name=a.base, max_seq_length=a.max_len, load_in_4bit=True)
    model = FastLanguageModel.get_peft_model(
        model, r=a.rank, lora_alpha=a.rank, lora_dropout=0, bias="none",
        target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"],
        use_gradient_checkpointing="unsloth", random_state=3407)

    def render(rows):
        texts, dropped = [], 0
        for r in rows:
            text = tok.apply_chat_template(r["messages"], tools=r.get("tools"), tokenize=False)
            if len(tok(text, add_special_tokens=False)["input_ids"]) > a.max_len:
                dropped += 1
                continue
            texts.append({"text": text})
        return Dataset.from_list(texts), dropped

    train_ds, d1 = render(train_rows)
    val_ds, d2 = render(val_rows) if val_rows else (None, 0)
    print(f"training on {len(train_ds)} rows ({d1 + d2} dropped as longer than {a.max_len} tokens)")
    if not len(train_ds):
        sys.exit("nothing to train on: raise --max-len or collect shorter trajectories")

    fields = SFTConfig.__dataclass_fields__
    cfg = dict(dataset_text_field="text", per_device_train_batch_size=1, gradient_accumulation_steps=8,
               num_train_epochs=a.epochs, learning_rate=a.lr, lr_scheduler_type="cosine", warmup_ratio=0.05,
               weight_decay=0.01, optim="adamw_8bit", logging_steps=5, seed=3407, output_dir="outputs",
               report_to="none", bf16=is_bf16_supported(), fp16=not is_bf16_supported(), save_strategy="no")
    cfg["max_length" if "max_length" in fields else "max_seq_length"] = a.max_len
    if val_ds is not None and len(val_ds):
        cfg["eval_strategy" if "eval_strategy" in fields else "evaluation_strategy"] = "epoch"
    trainer_kw = dict(model=model, train_dataset=train_ds, eval_dataset=val_ds if val_ds is not None and len(val_ds) else None,
                      args=SFTConfig(**cfg))
    trainer_kw["processing_class" if "processing_class" in inspect.signature(SFTTrainer.__init__).parameters else "tokenizer"] = tok
    trainer = SFTTrainer(**trainer_kw)
    # Learn only SEEK's own turns; system prompt, user messages and tool results are context.
    # (Qwen's template renders tool results inside user turns, so they are masked too.)
    if "qwen" in a.base.lower():
        trainer = train_on_responses_only(trainer, instruction_part="<|im_start|>user\n", response_part="<|im_start|>assistant\n")
    trainer.train()

    model.save_pretrained(a.out)
    tok.save_pretrained(a.out)
    print(f"LoRA adapter saved to {a.out}/")
    if a.gguf:
        model.save_pretrained_gguf(a.gguf, tok, quantization_method=a.quant)
        ggufs = sorted(Path(".").rglob("*.gguf"), key=lambda p: p.stat().st_mtime)
        print("GGUF written:", ", ".join(str(p) for p in ggufs[-3:]) or f"(look in {a.gguf}/)")
        print("Download it, then on your PC: bash training/install_model.sh <file.gguf> seek-1 <ollama base, e.g. qwen3:4b>")


if __name__ == "__main__":
    main()

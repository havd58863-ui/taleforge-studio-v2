#!/usr/bin/env python3
"""Light QLoRA fine-tune for the Gemma writer (stage 2/3).

This is deliberately a small, resumable job: one GPU, 4-bit weights, gradient
checkpointing, paged AdamW and 1-2 epochs.  It writes an adapter plus a GGUF
Q4_K_M export for Ollama, but it never promotes that model automatically.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Dict, List

DEFAULT_BASE = "unsloth/gemma-3-12b-it-bnb-4bit"


def _records(path: Path, standard: Path | None) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    for source in (path, standard):
        if source is None or not source.exists():
            continue
        for line in source.read_text(encoding="utf-8").splitlines():
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if not isinstance(item, dict):
                continue
            if all(str(item.get(key, "")).strip() for key in ("system", "user", "assistant")):
                records.append(item)
    return records


def _messages(record: Dict[str, Any]) -> List[Dict[str, str]]:
    return [
        {"role": "system", "content": str(record["system"]).strip()},
        {"role": "user", "content": str(record["user"]).strip()},
        {"role": "assistant", "content": str(record["assistant"]).strip()},
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description="Train a writer QLoRA adapter")
    parser.add_argument("--data", default="data/writer_feedback.jsonl")
    parser.add_argument("--standard-examples", default="")
    parser.add_argument("--out", default="weights/writer")
    parser.add_argument("--base-model", default=DEFAULT_BASE)
    parser.add_argument("--stage", type=int, default=2)
    parser.add_argument("--epochs", type=float, default=1.5)
    parser.add_argument("--max-seq-length", type=int, default=4096)
    parser.add_argument("--gguf", action="store_true", help="also export Q4_K_M GGUF for Ollama")
    args = parser.parse_args()

    standard = Path(args.standard_examples) if args.standard_examples else None
    records = _records(Path(args.data), standard)
    if len(records) < 30:
        raise SystemExit(f"need at least 30 real examples, found {len(records)}")

    try:
        from datasets import Dataset
        from trl import SFTTrainer, SFTConfig
        from unsloth import FastLanguageModel
    except Exception as exc:  # noqa: BLE001 - actionable dependency error
        raise SystemExit(
            "Unsloth/TRL is unavailable; install unsloth, trl, datasets, peft, accelerate, bitsandbytes"
        ) from exc

    model, tokenizer = FastLanguageModel.from_pretrained(
        model_name=args.base_model,
        max_seq_length=args.max_seq_length,
        dtype=None,
        load_in_4bit=True,
    )
    model = FastLanguageModel.get_peft_model(
        model,
        r=16,
        lora_alpha=32,
        lora_dropout=0.0,
        bias="none",
        use_gradient_checkpointing="unsloth",
        random_state=3407,
        use_rslora=False,
        loftq_config=None,
    )
    rows = []
    for record in records:
        text = tokenizer.apply_chat_template(
            _messages(record),
            tokenize=False,
            add_generation_prompt=False,
        )
        rows.append({"text": text})
    dataset = Dataset.from_list(rows)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    trainer = SFTTrainer(
        model=model,
        tokenizer=tokenizer,
        train_dataset=dataset,
        args=SFTConfig(
            output_dir=str(out / "checkpoints"),
            dataset_text_field="text",
            max_seq_length=args.max_seq_length,
            per_device_train_batch_size=1,
            gradient_accumulation_steps=4,
            num_train_epochs=args.epochs,
            learning_rate=1e-4,
            logging_steps=5,
            save_steps=50,
            save_total_limit=2,
            optim="paged_adamw_8bit",
            fp16=True,
            report_to="none",
        ),
    )
    trainer.train()
    model.save_pretrained(str(out / "adapter"))
    tokenizer.save_pretrained(str(out / "adapter"))
    manifest = {
        "schema": "taleforge.writer_lora.v1",
        "stage": args.stage,
        "base_model": args.base_model,
        "records": len(records),
        "epochs": args.epochs,
        "adapter": str(out / "adapter"),
        "gguf": None,
    }
    if args.gguf:
        try:
            gguf_dir = out / "gguf"
            model.save_pretrained_gguf(str(gguf_dir), tokenizer, quantization_method="q4_k_m")
            manifest["gguf"] = str(gguf_dir)
            (out / "Modelfile").write_text(
                "FROM ./model.Q4_K_M.gguf\n"
                "PARAMETER temperature 0.8\n"
                "PARAMETER top_p 0.95\n"
                "PARAMETER stop \"<end_of_turn>\"\n",
                encoding="utf-8",
            )
        except Exception as exc:  # noqa: BLE001 - adapter remains usable
            manifest["gguf_error"] = f"{type(exc).__name__}: {exc}"
    (out / "training_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

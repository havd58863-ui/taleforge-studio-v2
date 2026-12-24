# Kaggle writer self-training job

Staged learning from real editor -> writer repairs in
`youssine/taleforge-writer-data`:

1. **1-29 records:** write `dynamic_few_shot.json`; no model training yet.
2. **30-99 records:** light Unsloth QLoRA 4-bit training on real repairs plus
   curated standard examples, 1-2 epochs.
3. **100+ records:** train on real repairs only.

The job writes `training_report.json`, `dynamic_few_shot.json`, and adapter
weights, but never replaces the live Ollama model. Promotion requires a
separate evaluation gate. The GitHub Action only pushes the kernel and exits;
the kernel uploads stage-1 data and weights when the Kaggle secrets dataset
provides `HF_TOKEN`.

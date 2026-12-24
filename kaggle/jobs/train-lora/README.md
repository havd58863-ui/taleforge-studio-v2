# Kaggle LoRA self-training job

This GPU job turns the reference images in `training/characters/<hero>/` into
SDXL character LoRAs, and the gate-passing scene art in `training/style/` into a
drawing/lighting/color style LoRA:

1. unpack the private TaleForge code dataset (including `training/characters/`
   and `training/style/`);
2. validate and caption 10–20 images per hero, or 8–16 approved scenes;
3. install Kohya `sd-scripts` and train `sdxl_train_network.py` when a GPU is
   available (otherwise it writes a ready-to-run package);
4. write `training_report.json` and place `.safetensors` weights in
   `/kaggle/working/weights`.

The `Train LoRA` GitHub Action downloads the newest approved reference pack
and the newest publication-ready run, builds `training/style/` from
gate-passing scene images only, pushes the Kaggle kernel, and exits without
waiting. The kernel uploads weights to a private Hugging Face model repository
(`HF_LORA_REPO`, default `<hf-user>/taleforge-loras`) when the Kaggle secrets
dataset provides `HF_TOKEN`.

## Environment

- `TRAIN_LORA_EXECUTE=1` (default) trains on a GPU; set `0` to prepare only.
- `HF_TOKEN` and `HF_LORA_REPO` are read from the attached Kaggle secrets
  dataset. Without them the kernel prepares weights but does not upload.

## GitHub Actions secrets

- `KAGGLE_API_TOKEN` (recommended; token-only auth resolves the account name), or
  `KAGGLE_USERNAME` + `KAGGLE_KEY` for legacy key auth
- `HF_TOKEN` (write scope on model repos)
- `HF_LORA_REPO` (optional, defaults to `<hf-user>/taleforge-loras`)
- `TALEFORGE_KAGGLE_SECRETS_DATASET` (private dataset with `secrets.json`
  containing `HF_TOKEN` and optional `HF_LORA_REPO`); defaults to
  `<kaggle-user>/taleforge-secrets` when the GitHub secret is empty

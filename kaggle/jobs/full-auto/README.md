# Kaggle full-auto job

This job runs the production path: market evidence -> a brand-new idea ->
manuscript -> reference pack -> SDXL art -> visual review -> KDP/PDF-X/EPUB
pack -> publication gate. Set `TALEFORGE_KAGGLE_DEMO=true` only for the
offline demo, which always reports `publication_ready=false`.

It is a batch job, not a dashboard host. The GitHub workflow now uploads the
repository as a private Kaggle dataset, attaches the portable Ollama shelf
dataset, pushes the kernel, and exits without waiting. The kernel uploads an
approved pack to Hugging Face when `TALEFORGE_KAGGLE_SECRETS_DATASET` provides
`HF_TOKEN` and `HF_REPO_ID`.

Download an existing kernel output without spending GitHub Actions minutes:

```bash
python scripts/kaggle_runner.py --fetch-only \
  --kernel-id "<kaggle-user>/taleforge-full-auto" \
  --download-dir kaggle_output
```

## Required GitHub Actions secrets

- `KAGGLE_USERNAME`
- `KAGGLE_API_TOKEN` (recommended; create it at Kaggle settings -> API. Legacy
  `KAGGLE_KEY` credentials can read but are rejected for dataset/kernel uploads.)
- `TALEFORGE_OLLAMA_SHELF_DATASET` (required for automatic publication runs)
- `HF_TOKEN` inside the Kaggle secrets dataset (write scope; output, reference,
  and writer-feedback mirroring)
- `HF_REPO_ID` (optional, defaults to `<hf-user>/taleforge-outputs`)
- `HF_REFERENCES_REPO` (optional, defaults to `<hf-user>/taleforge-references`)
- `TALEFORGE_KAGGLE_SECRETS_DATASET` (private dataset with `secrets.json`
  containing `HF_TOKEN` and optional `HF_*_REPO` values). If the GitHub secret
  is empty, the workflow uses `<kaggle-user>/taleforge-secrets`.

Do not put credentials in `main.py` or `kernel-metadata.json`.

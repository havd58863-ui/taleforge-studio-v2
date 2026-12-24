# Character reference images (self-training)

Drop one folder per hero character here. Each folder must contain **10–20 clean
images** (15–20 recommended) with a mix of close-up, medium and full-body shots.
The scheduled `Train LoRA` workflow packages this folder, validates the images,
trains an SDXL character LoRA and uploads the weights to a private Hugging Face
model repository.

```text
training/characters/
  luna/
    close_01.png
    medium_01.png
    full_01.png
    ...
  pip/
    ...
```

The folder name becomes the character slug. Do not commit private reference
images to a public repository: the Kaggle code dataset and the Hugging Face
model repository are both created as private resources.

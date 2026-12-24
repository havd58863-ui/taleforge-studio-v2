# TaleForge Art Direction Reference

Detailed notes for the `taleforge-art-direction` skill.

## Color script

`ArtDirectionService.build()` writes a page-level color script before image
generation. Each page records:

- `beat`
- `temperature`
- `colors`
- `lighting_direction`
- `text_quadrant`
- `negative_space_quadrant`
- `silent`

The prompt compiler turns the quadrant into negative space, and the visual gate
checks that the text area stays readable. Keep the dramatic curve aligned with
the story beats instead of choosing colors page by page.

## Style bible

Use the brief's `style_bible` fields:

- `label`, `line`, `texture`, `lighting`, `faces`
- `palette`
- `references`
- `font_body`, `font_title`
- `moods`, `style_preset`, `style_key`
- `max_sentences_per_page`

The default TaleForge look is warm watercolour and gouache on cold-press paper:
soft graphite linework, visible paper grain, warm dappled light, round cheeks,
wide expressive eyes, and a restrained five-to-seven colour palette.

## Reference pack

`CharacterReferenceService` creates four close-up, four waist-up, and four
full-body variants per character. It measures every view with `QualityService`
and composites approved views into `reference_sheet.png`.

Approval requires:

- at least three passing images per view;
- at least ten passing images per character;
- an approved sheet that exists on disk.

Scenes use one approved full-body image as the identity anchor. The multi-panel
sheet is for approval and review, not scene conditioning.

## Provider configuration

Production on Kaggle:

```env
IMAGE_PROVIDER=diffusers
IMAGE_MODEL=stabilityai/stable-diffusion-xl-base-1.0
IMAGE_IP_ADAPTER=h94/IP-Adapter
IMAGE_IP_ADAPTER_WEIGHTS=ip-adapter-plus_sdxl_vit-h.safetensors
IMAGE_IP_ADAPTER_SCALE=0.75
IMAGE_DEVICE=cuda
IMAGE_DTYPE=float16
IMAGE_MAX_SIDE=2048
IMAGE_OFFLOAD=model
IMAGE_REQUIRE_GPU=1
```

Current diffusers exposes VAE slicing on `pipe.vae` and requires an IP-Adapter
image on every call. For `ip-adapter-plus_sdxl_vit-h`, load
`models/image_encoder` (ViT-H, 1280) separately; `sdxl_models/image_encoder`
is ViT-bigG (1664) and causes a matrix-dimension mismatch.

Hugging Face Inference Providers return HTTP 402 on this account; they are not
a production image path. The HF token is write-capable for repository writes,
not a substitute for GPU inference.

## Super-resolution and print

SDXL generates inside a 1024 px window on a 16 GB T4. `ImageEngineService`
unloads the diffusers pipeline, then `SuperResolutionService` runs Real-ESRGAN
x4 through `spandrel` in overlapping tiles and Lanczos-resizes to the exact
300 DPI print size.

Do not install the `realesrgan` package: it imports the broken
`basicsr`/`torchvision` stack. Install `spandrel` + `einops` from
`requirements-optional.txt`, or set `IMAGE_SUPERRES_MODEL` to a local `.pth`.

The strict sharpness/print-score gate is unchanged; a soft upscale must fail.
If the reference pack is not approved, the Kaggle job stops with
`status: blocked` and does not start the 24-page visual review.

## Visual gate

`PublicationGateService` requires:

- `kdp_margins`
- `art_present`
- `reference_sheet`
- `reference_approval`
- `production_art`
- `dpi_300`
- `character_consistency`
- `scene_consistency`
- `visual_review`
- `proofreading`
- `epub`
- `demo_excluded`

A pack without `visual_review` can never pass strict production. A placeholder
provider or missing art manifest is a failure, not a warning.

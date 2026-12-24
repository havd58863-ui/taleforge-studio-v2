---
name: taleforge-art-direction
description: This skill should be used when the user asks to "fix TaleForge art direction", "generate character references", "debug SDXL or IP-Adapter", "improve scene consistency", "tune the color script", "run print super-resolution", or mentions image_engine_service.py, book_art_service.py, character_reference_service.py, render_service.py, or 300 DPI art.
---

# TaleForge Art Direction

Keep every illustration consistent with the approved character references,
style bible, color script, scene cue, and print requirements. Use this skill
for reference packs, SDXL generation, scene consistency, visual review, and
print-resolution work.

## Read first

- `AGENTS.md` for permanent repository rules.
- `app/services/art_direction_service.py` for the color script.
- `app/services/character_reference_service.py` for reference approval.
- `app/services/image_engine_service.py` for provider behavior.
- `references/guide.md` for detailed provider, identity, and super-resolution
  notes.

## Art order

1. Build the style bible and palette from the book brief.
2. Build the color script before generating images: beat lighting, temperature,
   palette slice, and a reserved text quadrant per page.
3. Compile the scene prompt from the manuscript scene cue, character cards,
   style bible, color script, and negative-space quadrant.
4. Generate and approve the character reference pack.
5. Generate scene art with one approved full-body character image as the
   identity anchor.
6. Run scene alignment, visual review, and print super-resolution.
7. Reject placeholder or low-resolution art; do not let it reach the gate.

## Identity and consistency

- A character pack needs close-up, waist-up, and full-body views.
- A pack is approved only when each view has at least three passing images and
  the character has at least ten passing images.
- Use `reference_sheet.png` for review, not as scene conditioning.
- Keep faces and key objects off the gutter; honour `gutter_safe` and the
  reserved text quadrant.
- Preserve character name, species, hair, clothing, palette, and scale across
  pages.

## Image engine rules

- Production uses `IMAGE_PROVIDER=diffusers` with SDXL and IP-Adapter on Kaggle
  GPU.
- Use `IMAGE_IP_ADAPTER=h94/IP-Adapter` with
  `ip-adapter-plus_sdxl_vit-h.safetensors`.
- For that adapter, load `models/image_encoder` (ViT-H, 1280), not
  `sdxl_models/image_encoder` (ViT-bigG, 1664).
- Send an identity image on every call; use a neutral image with scale 0 for
  the first call when the pipeline requires it.
- Do not install `realesrgan`; use `spandrel` + `einops`, or a local
  `IMAGE_SUPERRES_MODEL`.
- Do not use Hugging Face Inference Providers as the production image path when
  the account returns HTTP 402.

## Print rules

- Target 300 DPI at the exact trim size.
- Run super-resolution after SDXL, then Lanczos-resize to the print pixel size.
- Keep the strict sharpness and print-score gate; a soft upscale must fail.
- Do not use placeholder art in strict production.

## Additional resources

- `references/guide.md` — provider configuration, reference-pack details,
  super-resolution notes, and gate expectations.

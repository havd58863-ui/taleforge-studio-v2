---
paths:
  - app/services/art_direction_service.py
  - app/services/book_art_service.py
  - app/services/character_reference_service.py
  - app/services/image_engine_service.py
  - app/services/image_prompt_compiler.py
  - app/services/render_service.py
  - app/services/scene_alignment_service.py
  - app/services/super_resolution_service.py
  - scripts/generate_references.py
  - scripts/produce_full_book.py
---

# TaleForge art-direction path rules

- Keep the color script, text quadrant, gutter safety, character identity, and
  style bible aligned; do not generate a page without them.
- Never accept placeholder art or a soft upscale in strict production.
- Use one approved full-body character image as the scene identity anchor.
- For `ip-adapter-plus_sdxl_vit-h`, load the ViT-H image encoder; do not use
  the ViT-bigG encoder.
- Do not install `realesrgan`; use `spandrel` + `einops` or a local
  `IMAGE_SUPERRES_MODEL`.
- Preserve 300 DPI print sizing and the sharpness/print-score gate.

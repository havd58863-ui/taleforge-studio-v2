# Human review of character references

Automated image-quality checks do **not** approve character references. A generated
pack remains in `pending_human_review` until a person inspects the labeled sheet
and the individual close, medium, and full-body views for every character.

## Review procedure

1. Open `reference_sheet_labeled.png` and inspect every character row.
2. Inspect the individual images in each character folder, including all passing
   close, medium, and full-body variants. Confirm identity, clothing, age cues,
   anatomy, pose, and style consistency.
3. Reject the pack and regenerate any view that is visibly wrong. Do not approve
   a pack merely because the automated quality report passed.
4. After inspection, record the accountable reviewer and explicit confirmation:

```bash
python scripts/approve_references.py \
  --manifest output/full_book/references/reference_manifest.json \
  --reviewer "Reviewer name or role" \
  --confirm-visual-review
```

Generated images are not copied into the LoRA training dataset before approval.
Add `--copy-to-training` to the approval command only if the reviewed views should
be exported for training.

The command refuses missing reviewer identity, incomplete view coverage, failed
sheet quality, or missing files. It records a SHA-256 fingerprint of every
passing view and the reference sheet. Any later edit or replacement invalidates
the approval and blocks publication until the changed assets are reviewed again.

## Resume production after approval

Once the manifest is approved, rerun the book production using the approved reference
folder so the publication gate verifies the same reviewed assets:

```bash
python scripts/produce_full_book.py \\
  --manuscript output/full_book/manuscript.json \\
  --references-dir output/full_book/references \\
  --out output/full_book/production
```

Use the same manuscript and the same reference directory. Do not copy an unreviewed
or modified reference pack into the production folder; its fingerprint must match.

The `--approve` option on reference generation only records that a review was
requested; it never substitutes for this human approval step.

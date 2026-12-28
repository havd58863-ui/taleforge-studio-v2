# Bandit security triage policy

## Blocking rule

The unified local/CI verifier stores the complete Bandit JSON report at
`output/verification/bandit_full.json`. The full report is retained as
diagnostic evidence. CI blocks on every Bandit finding at Medium or High
severity (`bandit -ll`). Low-severity findings remain visible in the report
and are reviewed during security maintenance. No rule or source directory is
globally excluded.

## Findings repaired in the 2026-12-28 quality-gate repair

- **B314 — untrusted XML:** uploaded DOCX and EPUB XML is parsed with
  `defusedxml.ElementTree`; DTDs and entity declarations become domain-level
  ingestion/validation errors.
- **B615 — mutable Hugging Face references:** model and dataset downloads use
  a 40-character commit SHA. Strict production resolves a SHA once via the
  Hub API when no explicit SHA is configured, then reuses it for file listing
  and every download in that operation. A branch or tag name is rejected in
  strict mode.
- **B310 — URL openers:** network clients validate schemes and destinations,
  apply explicit timeouts, and refuse redirects. Catalogue ingestion has a
  fixed HTTPS host allowlist. Ollama and Prefect URLs are operator-configured
  HTTP(S) authorities without credentials, paths, queries, or fragments.
  GitHub repository selectors are restricted to an owner/repository token
  before the fixed HTTPS API host is constructed.
- **B113 — timeout:** the model-list request has a hard 15-second timeout.
  The inline exception is narrow and backed by a regression test.
- **B324 — non-cryptographic identifiers:** SHA-1 thumbnail cache keys and
  MD5 feature-hash token buckets are deterministic non-security identifiers.
  Their calls explicitly set `usedforsecurity=False`; the resulting digest
  and bucket mapping are unchanged.

## Review rule

Any future `# nosec` annotation must identify a single Bandit rule, explain
why the call is safe in its exact context, and be covered by a focused
regression test. Blanket suppressions, threshold changes that ignore Medium
or High findings, and silent omissions from the report are prohibited.

# Bandit security finding policy

TaleForge stores the complete Bandit JSON output in
`output/verification/bandit_full.json` and uploads it with the CI release
evidence. The complete scan is retained even where individual observations
are not release-blocking.

## Blocking policy

- Every Bandit finding of **Medium** or **High** severity blocks CI.
- Low-severity findings remain visible in the full report and are reviewed
  during security maintenance; they are not silently filtered from evidence.
- No Bandit rule or source directory is globally disabled.
- The full-report invocation uses `--exit-zero` only so the complete report
  can be written. A separate `-ll` gate runs immediately afterwards and
  returns a failing status for Medium/High findings.

## Reviewed low-severity patterns

The baseline has included the following categories. These labels describe
why Bandit may flag code; they are not blanket approvals for future findings.

- **B105/B107:** story identity cues, prompt tokens, and intentionally empty
  optional credential defaults may resemble passwords. Any new credential
  literal still requires investigation.
- **B404/B603/B607:** subprocess modules and calls are flagged generically.
  Each call must continue using argument arrays, no shell interpolation, a
  bounded timeout where appropriate, and validated executable/input paths.
- **B110/B112:** optional-data fallbacks and record-skipping paths can hide
  faults. They must never bypass editorial, art, print, or publication gates.
- **B311:** non-cryptographic random values used for placeholder artwork or
  visual variation must never be reused for secrets, tokens, or security.
- **B405:** untrusted EPUB and DOCX XML is parsed only through
  `defusedxml.ElementTree`; the application no longer imports the standard
  library ElementTree parser in those paths.
- **B603 (Ghostscript):** PDF inspection passes `-dSAFER` for both ink coverage
  and TIFF separation commands; a regression test checks both invocations.

## Specific justified exception

`app/services/llm_client.py` passes
`timeout=min(self.timeout, 15)` for model discovery. Bandit 1.9.x has
reported B113 on this call despite the explicit timeout argument. The inline
exception is narrow to B113 on that call only, and
`test_llm_model_list_request_has_a_fixed_timeout` asserts the 15-second cap
when the global LLM timeout is much higher.

New findings must be investigated at their exact source location; do not add
`# nosec` annotations merely to make CI pass.

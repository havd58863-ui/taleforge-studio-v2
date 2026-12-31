# The CodeQL gate

GitHub's CodeQL check reports every alert on every run, so a repository that
already carries findings can never turn it green. `scripts/codeql_gate.py`
compares the candidate SARIF with `security/codeql-baseline.json` and fails only
on alerts the baseline does not contain.

## What the gate decides

| Bucket | Meaning | Effect |
| --- | --- | --- |
| unchanged | same rule, file and CodeQL line hash | ignored |
| moved | same rule and file, different hash (analyzer drift) | ignored |
| new | anything else | blocks at `--fail-on` (default `high`) |
| allowlisted | new, but listed with a reason, owner and expiry | ignored until the expiry |
| expired | an allowlist entry past its date | blocks |
| stale | an allowlist entry that matches nothing | blocks with `--strict-allowlist` |

## Regenerating the baseline

Do this only when `main` itself changes the finding set, and review the diff:

```bash
codeql database create /tmp/db --language=python --overwrite --source-root=.
codeql database analyze /tmp/db --format=sarif-latest --output=/tmp/main.sarif \
  codeql/python-queries:codeql-suites/python-security-extended.qls
python scripts/codeql_gate.py --baseline /tmp/main.sarif \
  --write-baseline security/codeql-baseline.json
```

## Adding an allowlist entry

An entry is a claim that the finding is real but safe by construction. It needs
evidence, not an opinion: name the helper or test that makes it safe.

```json
{
  "rule": "py/path-injection",
  "file": "app/services/storage_paths.py",
  "line": 188,
  "identity": "py/path-injection|app/services/storage_paths.py|660e418af741f1b8:1",
  "severity": "high",
  "reason": "resolved by authorize_existing, which re-derives each component from the directory listing",
  "owner": "taleforge maintainers",
  "expires": "2027-06-30"
}
```

`identity` is the exact key the gate compares; `line` is informational. Prefer
`identity`, because a line number changes with any edit above it.

## Running it locally

```bash
python scripts/codeql_gate.py \
  --baseline security/codeql-baseline.json \
  --candidate /tmp/head.sarif \
  --allowlist security/codeql-allowlist.json \
  --strict-allowlist
```

Exit status is 0 only when nothing new, expired or stale blocks.

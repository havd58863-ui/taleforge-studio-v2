# Workflow orchestration for TaleForge Studio

## Decision (December 2026)

**Prefect is the primary workflow orchestrator.** TaleForge is a Python pipeline, so its production stages are registered as Python tasks and executed by Prefect flows. The local server stores run history and task states in the Prefect database under `TALEFORGE_HOME/prefect`; the UI/API runs on port 4200. The Colab bootstrap installs Prefect and starts the local server when the studio starts.

The current `JobManager` remains the only GPU queue with `ThreadPoolExecutor(max_workers=1)`. Prefect's stage runner is also constrained to one worker. This is intentional: orchestration must not start two model/image/prepress jobs on a limited GPU at once.

Prefect is a **monitor and scheduler**, not an editorial authority. Market scoring remains in `MarketResearchService`, story approval remains in `EditorialReviewService`, print geometry remains in `PageLayoutService`/preflight, and release authorization remains in `PublicationGateService`. A failed task stops the flow. Automatic retries are disabled for writing, image generation and publication because repeating those operations can consume credits or create duplicate files.

### What is implemented now

- `app/services/prefect_orchestration_service.py` wraps Full Auto stages as named Prefect tasks.
- A single-worker task runner preserves the current sequential GPU design.
- If Prefect is explicitly disabled or unavailable, the same stages run sequentially in-process; they are not skipped.
- `scripts/start_prefect_server.sh` starts, checks and stops the local Prefect server.
- `scripts/colab_bootstrap.sh` installs Prefect, configures its persistent home and starts its API/UI.
- DeepEval is available as a separate opt-in evaluation profile (`requirements-ai-eval.txt`) and is wired to `scripts/evaluate_manuscript_llm.py` for five advisory G-Eval checks with local Ollama. It is not a publication gate and is not installed in routine runs to avoid adding a heavy dependency set when no model evaluation is being performed.
- Run verification is local through `scripts/verify_local.py`; it does not call GitHub Actions.

**Important limitation:** the Prefect UI records flow/task states, but the current adapter does not yet resume a partially completed book from the last successful stage after a runtime restart. That requires versioned stage artifacts, idempotency keys and a persisted project checkpoint contract. Do not equate task history with automatic recovery.

## Why not put n8n at the centre?

n8n is useful for visual integrations such as Telegram/email notifications, external webhooks and schedules. It should call TaleForge APIs; it must not duplicate market/editorial/print rules. Its Community offering uses the Sustainable Use License (fair-code), not an OSI open-source license. Internal use for the owner's own publishing operation can be permitted under that license, but hosting n8n as a customer-facing workflow service or white-labeling it has different licensing implications. Check the current n8n license before exposing workflow editing to customers.

For this project, n8n would add another persistent service and credentials store to a Colab runtime that can shut down. It is therefore **not installed in the default Colab environment**. Add it later only if external triggers and multi-app integrations become a real operational need, preferably on an always-on host with persistent storage.

## Alternatives

- **Kestra** is a reasonable later option if a drag-and-drop/YAML visual workflow builder becomes mandatory. It is heavier to operate than the Python-native Prefect setup and is not the best first step for a phone-first Colab workflow.
- **LangGraph** is not installed alongside Prefect now. It solves a different problem—stateful agent reasoning and human-in-the-loop graph state—and would duplicate orchestration if added without a dedicated agent use case.

## Run locally / in Colab

```bash
bash scripts/colab_bootstrap.sh setup
bash scripts/start_prefect_server.sh start
bash scripts/start_prefect_server.sh status
python scripts/verify_local.py
```

In Colab, run the following in a notebook cell to open the Prefect dashboard through the Colab proxy:

```python
from google.colab.output import eval_js
print(eval_js("google.colab.kernel.proxyPort(4200)"))
```

To disable Prefect for a diagnostic sequential run:

```bash
TALEFORGE_ORCHESTRATION=sequential python scripts/smoke_test.py
```

## Accuracy and recovery policy

No workflow product can guarantee 100% correctness. TaleForge uses ordered stage contracts, single-writer/GPU execution, explicit failed states, local tests, print/EPUB preflight and human approval before publication. A new run may only be described as publication-ready when `quality_gate.json` and `release_report.json` actually say so and every required check has fresh evidence.

"""Optional Prefect-backed orchestration for sequential TaleForge stages.

The existing JobManager remains the single GPU worker. This adapter adds
observable flow/task runs without moving editorial or publication decisions
out of the domain services. If Prefect is not installed, stages run in order
in-process; no stage is silently skipped.
"""
from __future__ import annotations

import logging
import os
from importlib import import_module
from typing import Any, Callable, Dict, Iterable, List, Tuple
from urllib.parse import urlsplit

LOGGER = logging.getLogger(__name__)
Stage = Tuple[str, Callable[[], Any]]


class PrefectOrchestrationService:
    """Run a list of named stages sequentially, recording them when possible."""

    @staticmethod
    def _prefect_api_reachable(api_url: str) -> bool:
        """Probe a configured Prefect API without following unsafe URL schemes."""
        api_url = api_url.strip().rstrip("/")
        parsed = urlsplit(api_url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
        ):
            return False
        requests = import_module("requests")
        try:
            response = requests.get(
                f"{api_url}/health",
                headers={"User-Agent": "TaleForge-Prefect-Preflight"},
                timeout=1.5,
            )
            return 200 <= response.status_code < 300
        except requests.RequestException:
            return False

    @staticmethod
    def _configured_prefect_api_url() -> str:
        """Read an explicit URL from the environment or Prefect's active profile."""
        api_url = os.getenv("PREFECT_API_URL", "").strip()
        if api_url:
            return api_url
        try:
            setting = import_module("prefect.settings").PREFECT_API_URL
            return str(setting.value() or "").strip()
        except (ImportError, AttributeError):
            return ""

    @classmethod
    def _prefect_available(cls) -> bool:
        try:
            from prefect import flow, task  # noqa: F401
            from prefect.task_runners import ThreadPoolTaskRunner  # noqa: F401
        except ImportError:
            return False

        # Resolve profile settings too: otherwise a saved external API URL can
        # bypass this health check and cause a production job to stall/fail.
        api_url = cls._configured_prefect_api_url()
        if api_url:
            return cls._prefect_api_reachable(api_url)
        # With no configured URL, Prefect may create its ephemeral local API.
        return True

    @classmethod
    def _enabled(cls) -> bool:
        setting = os.getenv("TALEFORGE_ORCHESTRATION", "auto").strip().lower()
        if setting in {"0", "false", "off", "disabled", "sequential"}:
            return False
        # Even an explicit "on" request must fall back cleanly if the package
        # or its task runner is missing from this runtime.
        return cls._prefect_available()

    @classmethod
    def engine_name(cls) -> str:
        return "prefect" if cls._enabled() else "sequential"

    @classmethod
    def run(
        cls,
        *,
        flow_name: str,
        stages: Iterable[Stage],
        flask_app: Any = None,
        log: Callable[[str], None] | None = None,
    ) -> Dict[str, Any]:
        """Execute every stage in order and return its output by stage name.

        Prefect task retries are deliberately disabled: writing, image
        generation and publishing can incur cost or create duplicate assets.
        A failed stage stops the flow; it is never treated as successful.
        """
        stage_list: List[Stage] = list(stages)
        if not stage_list:
            return {}
        names = [name for name, _ in stage_list]
        if len(names) != len(set(names)):
            raise ValueError("workflow stage names must be unique")

        if not cls._enabled():
            if log:
                log("orchestrator: Prefect disabled or unavailable; sequential local runner selected")
            results: Dict[str, Any] = {}
            for name, callback in stage_list:
                if log:
                    log(f"stage start: {name}")
                results[name] = callback()
                if log:
                    log(f"stage complete: {name}")
            return results

        try:
            from prefect import flow, task
            from prefect.task_runners import ThreadPoolTaskRunner
        except ImportError:
            if log:
                log("orchestrator: Prefect import failed; using sequential local runner")
            results = {}
            for name, callback in stage_list:
                results[name] = callback()
            return results

        application = flask_app
        task_functions = []
        for stage_name, callback in stage_list:
            def make_task(name: str, operation: Callable[[], Any]):
                @task(name=name, retries=0, persist_result=False)
                def execute_stage():
                    if application is None:
                        return operation()
                    with application.app_context():
                        return operation()
                return execute_stage

            task_functions.append((stage_name, make_task(stage_name, callback)))

        @flow(
            name=flow_name,
            task_runner=ThreadPoolTaskRunner(max_workers=1),
            log_prints=True,
        )
        def execute_flow() -> Dict[str, Any]:
            output: Dict[str, Any] = {}
            for name, task_function in task_functions:
                if log:
                    log(f"Prefect task start: {name}")
                output[name] = task_function()
                if log:
                    log(f"Prefect task complete: {name}")
            return output

        return execute_flow()

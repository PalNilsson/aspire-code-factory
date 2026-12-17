"""An agent backend that runs each stage in a sandbox (docs/interfaces.md).

For each run it prepares ``<runs>/<run>/{inputs,outputs,workspace,home}``,
starts the sandbox, waits up to the run's timeout, collects the outputs and
removes the sandbox and the directory. The orchestrator then checks the
result as for any backend.

D28: everything text-like in ``/inputs`` (request, prompts, earlier
artifacts) is a redacted copy, filtered for the stage model's
``dataPolicy``; what cannot be scanned (binary files) is withheld. Each
run's redaction is recorded as a ``redaction.applied`` event. Sandboxes still
get no network until the model gateway exists, and workers that declare
secrets or egress are refused.
"""

import logging
import shutil
import stat
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path

from aspire_cf.config import Factory
from aspire_cf.intake import read_intake
from aspire_cf.orchestrator.backend import RunOutput, RunRequest
from aspire_cf.redaction import CORE_RULES, Redactor, Rule, UnscannableError
from aspire_cf.repos import RepoCache
from aspire_cf.runner.base import Limits, Runner, RunnerError, SandboxSpec, SandboxStatus
from aspire_cf.runner.outputs import OutputError, collect_outputs
from aspire_cf.sandbox import (
    ARTIFACTS_DIR,
    TASK_FILE,
    InputArtifact,
    InputRepository,
    ModelInfo,
    SandboxTask,
)
from aspire_cf.store import RedactionApplied, Store

log = logging.getLogger(__name__)

MAX_INPUT_BYTES = 256 << 20
DEFAULT_LIMITS = Limits()

Environment = Callable[[RunRequest], Mapping[str, str]]


def sandbox_unsupported(factory: Factory) -> list[str]:
    """Worker settings sandboxes cannot honour yet (D28)."""
    problems: list[str] = []
    for name, worker in sorted(factory.workers.items()):
        if worker.spec.secrets:
            problems.append(f"worker {name!r}: sandboxes hold no credentials (D28)")
        if worker.spec.egress:
            problems.append(f"worker {name!r}: sandbox egress comes with the model gateway")
    return problems


def _remove_tree(path: Path) -> None:
    """Remove a run directory, including read-only parts a sandbox left behind."""

    def fix(function: Callable[..., object], target: str, _: BaseException) -> None:
        item = Path(target)
        item.parent.chmod(stat.S_IRWXU)
        if item.is_dir() and not item.is_symlink():
            item.chmod(stat.S_IRWXU)
        function(target)

    if path.exists():
        shutil.rmtree(path, onexc=fix)


def _share_with_group(root: Path) -> None:
    """Let the sandbox's group (0, any UID) write where the run's owner can."""
    for path in [root, *root.rglob("*")]:
        if path.is_symlink():
            continue
        mode = path.stat().st_mode
        path.chmod(mode | ((mode & 0o700) >> 3))


class SandboxBackend:
    name = "sandbox"

    def __init__(
        self,
        store: Store,
        factory: Factory,
        runner: Runner,
        *,
        image: str,
        command: Sequence[str],
        runs_dir: Path,
        repos: RepoCache,
        limits: Limits = DEFAULT_LIMITS,
        environment: Environment | None = None,
        rules: Iterable[Rule] = CORE_RULES,
        poll_seconds: float = 0.5,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        problems = sandbox_unsupported(factory)
        if problems:
            raise RunnerError("; ".join(problems))
        self.name = f"sandbox/{runner.name}"
        self._store = store
        self._runner = runner
        self._image = image
        self._command = tuple(command)
        self._runs_dir = runs_dir.resolve()
        self._repos = repos
        self._limits = limits
        self._environment = environment
        self._rules = tuple(rules)
        self._poll = poll_seconds
        self._sleep = sleep
        self._monotonic = monotonic

    def run(self, request: RunRequest) -> RunOutput:
        root = self._runs_dir / request.run
        _remove_tree(root)  # a leftover from an interrupted attempt
        dirs = {name: root / name for name in ("inputs", "outputs", "workspace", "home")}
        try:
            for path in dirs.values():
                path.mkdir(parents=True)
            (dirs["outputs"] / ARTIFACTS_DIR).mkdir()
            task = self._write_inputs(request, dirs["inputs"])
            for repo in task.repositories:
                self._repos.checkout(repo.id, repo.url, repo.sha, dirs["workspace"] / repo.path)
            _share_with_group(root)
            workdir = "/workspace"
            if len(task.repositories) == 1:
                workdir += "/" + task.repositories[0].path
            spec = SandboxSpec(
                run=request.run,
                task=request.task,
                image=self._image,
                command=self._command,
                inputs=dirs["inputs"],
                outputs=dirs["outputs"],
                workspace=dirs["workspace"],
                home=dirs["home"],
                workdir=workdir,
                env=dict(self._environment(request)) if self._environment else {},
                limits=self._limits,
            )
            return self._execute(spec, request.timeout.total_seconds())
        finally:
            _remove_tree(root)

    def discard(self, run: str) -> None:
        """Remove what a lost run left behind: its sandbox and its directory."""
        self._runner.cleanup(run)
        _remove_tree(self._runs_dir / run)

    def _execute(self, spec: SandboxSpec, timeout: float) -> RunOutput:
        started = self._monotonic()
        self._runner.start(spec)
        try:
            status = self._wait(spec.run, timeout)
            logs = self._runner.logs(spec.run)
        finally:
            self._runner.cleanup(spec.run)
        seconds = self._monotonic() - started
        header = f"runner {self._runner.name}  image {spec.image}  {seconds:.1f} s  "
        if status is None:
            header += f"timed out after {timeout:.0f} s\n"
            return RunOutput(status="timed_out", log=(header + "---\n").encode() + logs)
        header += f"exit code {status.exit_code}\n"
        try:
            result, files = collect_outputs(spec.outputs)
        except OutputError as exc:
            note = f"{header}outputs refused: {exc}\n---\n".encode()
            return RunOutput(status="failed", log=note + logs)
        return RunOutput(
            status="completed" if status.exit_code == 0 else "failed",
            result_json=result,
            files=files if status.exit_code == 0 else {},
            log=(header + "---\n").encode() + logs,
        )

    def _wait(self, run: str, timeout: float) -> SandboxStatus | None:
        """The final status, or None after cancelling at the timeout."""
        deadline = self._monotonic() + timeout
        while True:
            status = self._runner.status(run)
            if not status.running:
                return status
            remaining = deadline - self._monotonic()
            if remaining <= 0:
                self._runner.cancel(run)
                log.info("%s: timed out after %.0f s", run, timeout)
                return None
            self._sleep(min(self._poll, remaining))

    def _write_inputs(self, request: RunRequest, inputs: Path) -> SandboxTask:
        """Write ``/inputs``: redacted copies, recorded as one ``redaction.applied``."""
        policy = request.model.data_policy
        redactor = Redactor(
            lambda items: self._store.placeholders(request.task, items), self._rules
        )
        counts: Counter[str] = Counter()

        def clean(text: str) -> str:
            redacted = redactor.redact(text, policy)
            counts.update(redacted.counts)
            return redacted.text

        record = read_intake(self._store, request.snapshot)
        stage_of = {r.id: r.stage for r in self._store.runs(request.task)}
        total = 0
        artifacts: list[InputArtifact] = []
        withheld: list[str] = []
        (inputs / ARTIFACTS_DIR).mkdir()
        for item in (a for a in request.inputs if a.kind != "snapshot"):
            data = self._store.artifacts.read(item.digest)
            total += len(data)
            if total > MAX_INPUT_BYTES:
                raise RunnerError(f"inputs for {request.run} exceed {MAX_INPUT_BYTES} bytes")
            try:
                redacted = redactor.redact_bytes(data, policy)
            except UnscannableError:
                withheld.append(item.name)
                continue
            counts.update(redacted.counts)
            file = f"{ARTIFACTS_DIR}/{len(artifacts):03d}-{item.name}"
            (inputs / file).write_text(redacted.text, encoding="utf-8")
            artifacts.append(
                InputArtifact(
                    file=file,
                    digest=item.digest,
                    kind=item.kind,
                    name=item.name,
                    media_type=item.media_type,
                    run=item.run,
                    stage=stage_of.get(item.run) if item.run else None,
                )
            )
        repositories: list[InputRepository] = []
        for repo in record.repositories:
            if repo.sha is None:
                raise RunnerError(
                    f"task {request.task} has no pinned commit for {repo.id}; "
                    "submit it with a sandbox backend"
                )
            repositories.append(
                InputRepository(id=repo.id, url=repo.url, sha=repo.sha, path=repo.id)
            )
        model = request.model
        task = SandboxTask(
            task=request.task,
            run=request.run,
            stage=request.stage,
            attempt=request.attempt,
            outcomes=dict(request.spec.outcomes),
            deliverable=list(request.spec.deliverable or []),
            worker=request.worker.name,
            backend=request.worker.spec.backend,
            model=ModelInfo(
                profile=request.spec.model,
                provider=model.provider,
                model=model.model,
                family=model.family,
                data_policy=model.data_policy,
            ),
            timeout_seconds=int(request.timeout.total_seconds()),
            snapshot=request.snapshot,
            artifacts=artifacts,
            withheld=withheld,
            repositories=repositories,
        )
        (inputs / task.prompt).write_text(clean(request.prompt), encoding="utf-8")
        role = clean(request.worker.role_prompt + "\n")
        (inputs / task.role).write_text(role, encoding="utf-8")
        (inputs / task.request).write_text(clean(record.request), encoding="utf-8")
        (inputs / TASK_FILE).write_text(task.model_dump_json(indent=2) + "\n", encoding="utf-8")
        self._store.append(
            request.task,
            "runner",
            RedactionApplied(
                run=request.run,
                target="inputs",
                policy=policy,
                counts=dict(counts),
                withheld=len(withheld),
            ),
        )
        return task

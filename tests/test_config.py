import copy
import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from aspire_cf import cli
from aspire_cf.config import FactoryConfig, FactoryConfigError, json_schema, load_factory
from aspire_cf.config.yamlio import YamlError, parse_yaml, read_yaml, split_front_matter

ROOT = Path(__file__).resolve().parents[1]
HELLO = ROOT / "examples" / "hello"


@pytest.fixture
def raw() -> dict[str, Any]:
    """The hello factory.yaml as a dict, to mutate per test."""
    data: dict[str, Any] = copy.deepcopy(read_yaml(HELLO / "factory.yaml"))
    return data


@pytest.fixture
def factory_dir(tmp_path: Path) -> Path:
    target = tmp_path / "hello"
    shutil.copytree(HELLO, target)
    return target


def invalid(raw: dict[str, Any], *fragments: str) -> None:
    with pytest.raises(ValidationError) as excinfo:
        FactoryConfig.model_validate(raw)
    text = str(excinfo.value)
    for fragment in fragments:
        assert fragment in text, text


# ------------------------------------------------------------------ YAML


def test_duplicate_keys_rejected() -> None:
    with pytest.raises(YamlError, match="line 2: duplicate key 'a'"):
        parse_yaml("a: 1\na: 2\n")


def test_invalid_yaml_rejected() -> None:
    with pytest.raises(YamlError):
        parse_yaml("a: [1, 2\n")


def test_unsafe_tags_rejected() -> None:
    with pytest.raises(YamlError):
        parse_yaml("!!python/object/apply:os.system ['true']\n")


@pytest.mark.parametrize(
    ("text", "message"),
    [("no front matter", "missing front matter"), ("---\na: 1\n", "not closed")],
)
def test_front_matter_errors(text: str, message: str) -> None:
    with pytest.raises(YamlError, match=message):
        split_front_matter(text)


def test_front_matter_split() -> None:
    assert split_front_matter("---\na: 1\n---\nbody\n") == ({"a": 1}, "body\n")


# ---------------------------------------------------------------- schema


def test_hello_is_valid(raw: dict[str, Any]) -> None:
    config = FactoryConfig.model_validate(raw)
    assert config.id == "hello"
    assert config.packs == []
    assert list(config.blueprint.stages) == ["triage", "implement", "deliver"]
    assert config.defaults.limits.max_runs_per_stage == 3


def test_unknown_field_rejected(raw: dict[str, Any]) -> None:
    raw["blueprint"]["stages"]["triage"]["trnsitions"] = {}
    invalid(raw, "trnsitions", "Extra inputs are not permitted")


def test_wrong_schema_version(raw: dict[str, Any]) -> None:
    raw["schemaVersion"] = "acf/v1"
    invalid(raw, "schemaVersion")


def test_outcome_without_transition(raw: dict[str, Any]) -> None:
    del raw["blueprint"]["stages"]["triage"]["transitions"]["needs_info"]
    invalid(raw, "outcomes without a transition: needs_info")


def test_transition_for_undeclared_outcome(raw: dict[str, Any]) -> None:
    raw["blueprint"]["stages"]["deliver"]["transitions"]["oops"] = "done"
    invalid(raw, "transitions for undeclared outcomes: oops")


def test_unknown_transition_target(raw: dict[str, Any]) -> None:
    raw["blueprint"]["stages"]["implement"]["transitions"]["ready"] = "review"
    invalid(raw, "unknown target 'review'")


@pytest.mark.parametrize("name", ["done", "needs_human", "route"])
def test_reserved_stage_names(raw: dict[str, Any], name: str) -> None:
    raw["blueprint"]["stages"][name] = raw["blueprint"]["stages"]["deliver"]
    invalid(raw, "reserved names used as stages")


def test_start_route_needs_router(raw: dict[str, Any]) -> None:
    del raw["router"]
    invalid(raw, "no router section")


def test_router_needs_start_route(raw: dict[str, Any]) -> None:
    raw["blueprint"]["start"] = "triage"
    invalid(raw, "blueprint.start is not 'route'")


def test_start_at_stage_without_router(raw: dict[str, Any]) -> None:
    del raw["router"]
    raw["blueprint"]["start"] = "triage"
    FactoryConfig.model_validate(raw)


def test_router_target_must_be_stage(raw: dict[str, Any]) -> None:
    raw["router"]["default"] = "done"
    invalid(raw, "router: target 'done' is not a stage")


def test_router_rule_needs_criteria(raw: dict[str, Any]) -> None:
    raw["router"]["rules"][0]["match"] = {}
    invalid(raw, "must match on source, labels or both")


def test_undefined_model_profile(raw: dict[str, Any]) -> None:
    raw["blueprint"]["stages"]["triage"]["model"] = "gpt"
    invalid(raw, "model profile 'gpt' is not defined")


def test_unreachable_stage(raw: dict[str, Any]) -> None:
    raw["blueprint"]["stages"]["orphan"] = raw["blueprint"]["stages"]["deliver"]
    invalid(raw, "not reachable from the start: orphan")


def test_no_path_to_done(raw: dict[str, Any]) -> None:
    raw["blueprint"]["stages"]["deliver"]["transitions"]["delivered"] = "needs_human"
    raw["blueprint"]["stages"]["triage"]["transitions"]["not_actionable"] = "needs_human"
    invalid(raw, "no path from the start reaches 'done'")


def test_endpoint_required_for_openai_compatible(raw: dict[str, Any]) -> None:
    del raw["models"]["profiles"]["local"]["endpoint"]
    invalid(raw, "need an endpoint")


@pytest.mark.parametrize(
    ("fallback", "message"),
    [("nope", "is not defined"), ("local", "fallback cycle"), ("claude", "has dataPolicy")],
)
def test_fallback_rules(raw: dict[str, Any], fallback: str, message: str) -> None:
    raw["models"]["profiles"]["local"]["fallback"] = fallback
    invalid(raw, message)


def add_review(raw: dict[str, Any], model: str) -> None:
    stages = raw["blueprint"]["stages"]
    stages["implement"]["transitions"]["ready"] = "review"
    stages["review"] = {
        "worker": "reporter",
        "model": model,
        "prompt": "stages/deliver.md",
        "independence": {"differentFamilyFrom": ["implement"]},
        "outcomes": {"approve": "Fine.", "changes_required": "Fix it."},
        "transitions": {"approve": "deliver", "changes_required": "implement"},
        "maxRuns": 2,
    }


def test_independent_reviewer_accepted(raw: dict[str, Any]) -> None:
    add_review(raw, "local")  # nvidia vs anthropic
    config = FactoryConfig.model_validate(raw)
    assert config.blueprint.stages["review"].max_runs == 2


def test_reviewer_same_family_rejected(raw: dict[str, Any]) -> None:
    add_review(raw, "claude")
    invalid(raw, "different model family from 'implement'", "anthropic")


def test_reviewer_fallback_into_builder_family_rejected(raw: dict[str, Any]) -> None:
    raw["models"]["profiles"]["claude-local"] = {
        "provider": "openai-compatible",
        "endpoint": "http://localhost:4000/v1",
        "model": "claude-proxy",
        "family": "anthropic",
        "dataPolicy": "internal",
    }
    raw["models"]["profiles"]["local"]["fallback"] = "claude-local"
    add_review(raw, "local")
    invalid(raw, "fallbacks included")


def test_independence_unknown_stage(raw: dict[str, Any]) -> None:
    add_review(raw, "local")
    raw["blueprint"]["stages"]["review"]["independence"]["differentFamilyFrom"] = ["build"]
    invalid(raw, "unknown stage 'build'")


def test_pull_request_needs_branch_push(raw: dict[str, Any]) -> None:
    raw["blueprint"]["stages"]["deliver"]["deliverable"] = ["report", "pull-request"]
    invalid(raw, "branch-push")
    raw["repositories"][0]["access"] = "branch-push"
    FactoryConfig.model_validate(raw)


@pytest.mark.parametrize("url", ["http://github.com/x/y", "git@github.com:x/y", "github.com/x"])
def test_repository_url_scheme(raw: dict[str, Any], url: str) -> None:
    raw["repositories"][0]["url"] = url
    invalid(raw, "must be a https or file URL")


def test_duplicate_repository_ids(raw: dict[str, Any]) -> None:
    raw["repositories"].append(dict(raw["repositories"][0]))
    invalid(raw, "ids must be unique")


@pytest.mark.parametrize("path", ["/etc/passwd", "../outside.md", "stages/../../x.md"])
def test_prompt_paths_stay_inside(raw: dict[str, Any], path: str) -> None:
    raw["blueprint"]["stages"]["triage"]["prompt"] = path
    invalid(raw, "relative path inside the factory directory")


def test_snake_case_names_also_accepted(raw: dict[str, Any]) -> None:
    raw["schema_version"] = raw.pop("schemaVersion")
    FactoryConfig.model_validate(raw)


# ---------------------------------------------------------------- loader


def test_load_hello() -> None:
    factory = load_factory(HELLO)
    assert set(factory.workers) == {"builder", "reporter"}
    assert factory.workers["builder"].spec.backend == "coding-agent"
    assert factory.workers["reporter"].role_prompt.startswith("You write concise reports")
    assert set(factory.prompts) == {"triage", "implement", "deliver"}


def test_missing_factory_file(tmp_path: Path) -> None:
    with pytest.raises(FactoryConfigError, match=r"factory\.yaml not found"):
        load_factory(tmp_path)


def test_all_file_problems_reported_together(factory_dir: Path) -> None:
    (factory_dir / "workers" / "reporter.md").unlink()
    (factory_dir / "stages" / "triage.md").write_text("  \n", encoding="utf-8")
    (factory_dir / "workers" / "builder.md").write_text(
        "---\nbackend: shell\nsecret: [X]\n---\nhi\n", encoding="utf-8"
    )
    with pytest.raises(FactoryConfigError) as excinfo:
        load_factory(factory_dir)
    problems = "\n".join(excinfo.value.problems)
    assert "workers/reporter.md: file not found" in problems
    assert "stages.triage.prompt (stages/triage.md): file is empty" in problems
    assert "workers/builder.md: backend:" in problems
    assert "secret: Extra inputs are not permitted" in problems


def test_prompt_symlink_outside_directory_rejected(factory_dir: Path, tmp_path: Path) -> None:
    outside = tmp_path / "secret.md"
    outside.write_text("leak", encoding="utf-8")
    link = factory_dir / "stages" / "triage.md"
    link.unlink()
    link.symlink_to(outside)
    with pytest.raises(FactoryConfigError, match="points outside the factory directory"):
        load_factory(factory_dir)


def test_worker_secret_names_validated(factory_dir: Path) -> None:
    (factory_dir / "workers" / "reporter.md").write_text(
        "---\nbackend: direct-model\nsecrets: [github-token]\n---\nhi\n", encoding="utf-8"
    )
    with pytest.raises(FactoryConfigError, match=r"secrets\.0"):
        load_factory(factory_dir)


def test_packs_must_be_installed(factory_dir: Path) -> None:
    path = factory_dir / "factory.yaml"
    path.write_text(path.read_text(encoding="utf-8").replace("packs: []", "packs: [panda]"))
    with pytest.raises(FactoryConfigError, match="'panda' is not installed"):
        load_factory(factory_dir, available_packs=[])
    assert load_factory(factory_dir, available_packs=["panda"]).config.packs == ["panda"]


def test_yaml_errors_reported_with_file(factory_dir: Path) -> None:
    (factory_dir / "factory.yaml").write_text("id: a\nid: b\n", encoding="utf-8")
    with pytest.raises(FactoryConfigError, match=r"factory\.yaml: line 2: duplicate key"):
        load_factory(factory_dir)


# ------------------------------------------------------- schema file, CLI


def test_committed_json_schema_is_current() -> None:
    committed = (ROOT / "schema" / "factory.schema.json").read_text(encoding="utf-8")
    assert committed == json_schema(), "regenerate: uv run acf schema > schema/factory.schema.json"


def test_json_schema_uses_yaml_names() -> None:
    schema = json.loads(json_schema())
    assert {"schemaVersion", "blueprint", "models"} <= set(schema["properties"])
    assert "schemaVersion" in schema["required"]


def test_cli_validate(capsys: pytest.CaptureFixture[str], factory_dir: Path) -> None:
    assert cli.main(["validate", str(HELLO)]) == 0
    assert "factory 'hello' is valid (3 stages, packs: none)" in capsys.readouterr().out
    (factory_dir / "workers" / "builder.md").unlink()
    assert cli.main(["validate", str(factory_dir)]) == 1
    assert "workers/builder.md: file not found" in capsys.readouterr().err


def test_cli_schema(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["schema"]) == 0
    assert json.loads(capsys.readouterr().out)["title"] == "FactoryConfig"

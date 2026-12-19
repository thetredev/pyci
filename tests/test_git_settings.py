import pytest

from pyci import GitStrategy, Registry, SubmoduleStrategy
from pyci.git_settings import GitSettings, ResolvedGitSettings


def test_unset_settings_resolve_to_gitlab_defaults() -> None:
    assert not GitSettings().is_set
    assert GitSettings().resolve() == ResolvedGitSettings(GitStrategy.FETCH, None, SubmoduleStrategy.NONE, None)


def test_job_settings_override_base_per_field() -> None:
    base = GitSettings(GitStrategy.CLONE, 5, SubmoduleStrategy.NORMAL, 3)
    merged = GitSettings(depth=1, submodule_strategy=SubmoduleStrategy.RECURSIVE).merged_over(base)
    assert merged == GitSettings(GitStrategy.CLONE, 1, SubmoduleStrategy.RECURSIVE, 3)
    assert merged.is_set


@pytest.mark.parametrize("depth", [-1, 1.5, "1", True])
def test_invalid_depth_is_rejected(depth: object) -> None:
    with pytest.raises(ValueError, match="non-negative integer"):
        GitSettings(depth=depth)  # ty: ignore[invalid-argument-type]
    with pytest.raises(ValueError, match="submodule depth"):
        GitSettings(submodule_depth=depth)  # ty: ignore[invalid-argument-type]


@pytest.mark.parametrize("value", ["clone", 1, GitStrategy])
def test_strategy_must_be_a_constant(value: object) -> None:
    with pytest.raises(TypeError, match="git strategy"):
        GitSettings(strategy=value)  # ty: ignore[invalid-argument-type]


@pytest.mark.parametrize("value", ["normal", 1])
def test_submodule_strategy_must_be_a_constant(value: object) -> None:
    with pytest.raises(TypeError, match="submodule strategy"):
        GitSettings(submodule_strategy=value)  # ty: ignore[invalid-argument-type]


def test_constants_on_git_config() -> None:
    git = Registry().git
    assert tuple(GitStrategy) == (git.CLONE, git.FETCH, git.NONE, git.EMPTY)
    assert tuple(SubmoduleStrategy) == (git.submodules.NONE, git.submodules.NORMAL, git.submodules.RECURSIVE)


def test_pipeline_wide_assignment_sets_defaults() -> None:
    registry = Registry()
    assert registry.git.strategy is None
    registry.git.strategy = registry.git.CLONE
    registry.git.depth = 1
    registry.git.submodules.strategy = registry.git.submodules.NORMAL
    registry.git.submodules.depth = 2
    assert (registry.git.strategy, registry.git.depth) == (GitStrategy.CLONE, 1)
    assert (registry.git.submodules.strategy, registry.git.submodules.depth) == (SubmoduleStrategy.NORMAL, 2)
    with pytest.raises(TypeError):
        registry.git.strategy = "clone"  # ty: ignore[invalid-assignment]
    with pytest.raises(ValueError, match="git depth"):
        registry.git.depth = -1

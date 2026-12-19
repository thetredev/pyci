"""Git checkout settings (GitLab Runner's GIT_STRATEGY & co.), set from Python instead of environment variables.

Two ways to set them, both resolved per job (job settings override pipeline-wide ones):

    pyci.git.strategy = pyci.git.CLONE            # pipeline-wide defaults
    pyci.git.submodules.depth = 1

    @pyci.job.git.strategy(pyci.git.CLONE)         # one job
    @pyci.job.git.depth(1)
    def x(ctx): ...
"""

from dataclasses import dataclass, replace
from enum import StrEnum


class GitStrategy(StrEnum):
    """GIT_STRATEGY: how a job gets its working tree."""

    CLONE = "clone"  # fresh clone every time
    FETCH = "fetch"  # reuse the job's workspace and fetch (clones if it does not exist yet)
    NONE = "none"  # reuse the job's workspace as it is, no git operations
    EMPTY = "empty"  # a new empty directory


class SubmoduleStrategy(StrEnum):
    """GIT_SUBMODULE_STRATEGY."""

    NONE = "none"
    NORMAL = "normal"
    RECURSIVE = "recursive"


@dataclass(frozen=True, slots=True)
class ResolvedGitSettings:
    """Concrete settings for one job. A depth of None (or 0) means a full clone."""

    strategy: GitStrategy = GitStrategy.FETCH
    depth: int | None = None
    submodule_strategy: SubmoduleStrategy = SubmoduleStrategy.NONE
    submodule_depth: int | None = None


def _check_depth(value: int | None, what: str) -> None:
    if value is not None and (not isinstance(value, int) or isinstance(value, bool) or value < 0):
        raise ValueError(f"{what} must be a non-negative integer or None, got {value!r}")


@dataclass(frozen=True, slots=True)
class GitSettings:
    """Settings as declared: a field left at None was not set."""

    strategy: GitStrategy | None = None
    depth: int | None = None
    submodule_strategy: SubmoduleStrategy | None = None
    submodule_depth: int | None = None

    def __post_init__(self) -> None:
        if self.strategy is not None and not isinstance(self.strategy, GitStrategy):
            raise TypeError(f"git strategy must be a pyci.git strategy constant, got {self.strategy!r}")
        if self.submodule_strategy is not None and not isinstance(self.submodule_strategy, SubmoduleStrategy):
            raise TypeError(
                f"submodule strategy must be a pyci.git.submodules constant, got {self.submodule_strategy!r}"
            )
        _check_depth(self.depth, "git depth")
        _check_depth(self.submodule_depth, "submodule depth")

    @property
    def is_set(self) -> bool:
        return any(
            value is not None for value in (self.strategy, self.depth, self.submodule_strategy, self.submodule_depth)
        )

    def merged_over(self, base: GitSettings) -> GitSettings:
        """These settings, with `base` filling every field that is not set here."""
        return GitSettings(
            strategy=self.strategy if self.strategy is not None else base.strategy,
            depth=self.depth if self.depth is not None else base.depth,
            submodule_strategy=self.submodule_strategy
            if self.submodule_strategy is not None
            else base.submodule_strategy,
            submodule_depth=self.submodule_depth if self.submodule_depth is not None else base.submodule_depth,
        )

    def resolve(self) -> ResolvedGitSettings:
        defaults = ResolvedGitSettings()
        return ResolvedGitSettings(
            strategy=self.strategy or defaults.strategy,
            depth=self.depth,
            submodule_strategy=self.submodule_strategy or defaults.submodule_strategy,
            submodule_depth=self.submodule_depth,
        )


class SettingsBox:
    """Mutable holder of the pipeline-wide defaults, shared between a Registry and its `git` config."""

    def __init__(self) -> None:
        self.value = GitSettings()


class SubmoduleConfig:
    """`pyci.git.submodules`: pipeline-wide submodule defaults."""

    NONE = SubmoduleStrategy.NONE
    NORMAL = SubmoduleStrategy.NORMAL
    RECURSIVE = SubmoduleStrategy.RECURSIVE

    def __init__(self, box: SettingsBox) -> None:
        self._box = box

    @property
    def strategy(self) -> SubmoduleStrategy | None:
        return self._box.value.submodule_strategy

    @strategy.setter
    def strategy(self, value: SubmoduleStrategy | None) -> None:
        self._box.value = replace(self._box.value, submodule_strategy=value)

    @property
    def depth(self) -> int | None:
        return self._box.value.submodule_depth

    @depth.setter
    def depth(self, value: int | None) -> None:
        self._box.value = replace(self._box.value, submodule_depth=value)


class GitConfig:
    """`pyci.git`: the strategy constants and the pipeline-wide defaults."""

    CLONE = GitStrategy.CLONE
    FETCH = GitStrategy.FETCH
    NONE = GitStrategy.NONE
    EMPTY = GitStrategy.EMPTY

    def __init__(self, box: SettingsBox) -> None:
        self._box = box
        self.submodules = SubmoduleConfig(box)

    @property
    def strategy(self) -> GitStrategy | None:
        return self._box.value.strategy

    @strategy.setter
    def strategy(self, value: GitStrategy | None) -> None:
        self._box.value = replace(self._box.value, strategy=value)

    @property
    def depth(self) -> int | None:
        return self._box.value.depth

    @depth.setter
    def depth(self, value: int | None) -> None:
        self._box.value = replace(self._box.value, depth=value)

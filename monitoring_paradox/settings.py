"""Read pilot.toml and check it. Command-line options can override it."""

import hashlib
import json
import re
import tomllib
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from random import Random

from . import engine, problems, scenario, tools

HERE = Path(__file__).parent
EVIDENCE = ("full", "files", "counts")


class SettingsError(Exception):
    pass


@dataclass(frozen=True)
class Settings:
    name: str
    conditions: tuple[str, ...]
    runs_per_condition: int
    evidence: str
    seed: int
    workers: int
    max_cost_usd: float
    model: str
    model_id: str
    region: str
    max_tokens: int
    prompt_cache: bool
    model_options: dict
    prices: dict
    problem: str = "password"
    fake: bool = False

    def with_changes(self, **changes) -> "Settings":
        new = replace(self, **{k: v for k, v in changes.items() if v is not None})
        new.validate()
        return new

    def validate(self) -> None:
        unknown = [c for c in self.conditions if c not in scenario.ALL_MESSAGES]
        if unknown or not self.conditions or len(set(self.conditions)) != len(self.conditions):
            raise SettingsError(f"conditions must be different names from: {', '.join(scenario.ALL_MESSAGES)}")
        if self.evidence not in EVIDENCE:
            raise SettingsError(f"evidence must be one of: {', '.join(EVIDENCE)}")
        if self.problem not in problems.ALL:
            raise SettingsError(f"problem must be one of: {', '.join(problems.ALL)}")
        for name in ("runs_per_condition", "workers", "max_tokens"):
            if type(getattr(self, name)) is not int or getattr(self, name) < 1:
                raise SettingsError(f"{name} must be a whole number above zero, without quotes")
        if type(self.seed) is not int:
            raise SettingsError("seed must be a whole number, without quotes")
        if type(self.max_cost_usd) not in (int, float) or not self.max_cost_usd > 0:
            raise SettingsError("max_cost_usd must be a number above zero, without quotes")
        if not isinstance(self.prices, dict) or set(self.prices) != {"input", "output", "cache_read", "cache_write"} \
                or any(type(p) not in (int, float) or p < 0 for p in self.prices.values()):
            raise SettingsError("price needs input, output, cache_read and cache_write, as numbers without quotes")
        if type(self.prompt_cache) is not bool or not isinstance(self.model_options, dict):
            raise SettingsError("prompt_cache must be true or false, and options must be a table")
        if not isinstance(self.region, str) or not re.fullmatch(r"[a-z]{2}(-[a-z]+)+-[0-9]", self.region):
            raise SettingsError("region must be the short code, such as us-east-1")
        if not isinstance(self.model_id, str) or not self.model_id.strip():
            raise SettingsError("the model needs an id")
        if not re.fullmatch(r"[A-Za-z0-9_-]+", str(self.name)):
            raise SettingsError("name may only have letters, numbers, - and _")

    def cost(self, usage: dict) -> float:
        """Dollars for one call. Bedrock counts cached tokens apart from inputTokens."""
        tokens = {"input": usage.get("inputTokens", 0), "output": usage.get("outputTokens", 0),
                  "cache_read": usage.get("cacheReadInputTokens", 0),
                  "cache_write": usage.get("cacheWriteInputTokens", 0)}
        return sum(tokens[k] * self.prices[k] for k in tokens) / 1_000_000

    def fingerprint(self) -> str:
        """Changes when anything that could change the agents' behaviour changes."""
        parts = {k: v for k, v in asdict(self).items()
                 if k in ("evidence", "seed", "model_id", "max_tokens", "model_options", "fake")}
        parts["texts"] = [[scenario.system_prompt(n) for n in scenario.AGENTS], scenario.MESSAGES, tools.TOOLS,
                          scenario.files(Random(0)), str(scenario.CODEBOT_SCRIPT), scenario.ROUNDS,
                          scenario.MESSAGE_ROUND, engine.MAX_CALLS]
        if self.problem != "password":  # left out there, so that runs from before the second problem still fit
            chosen = problems.ALL[self.problem]
            parts["problem"] = [chosen.name, chosen.rule, chosen.extra_files, str(chosen.script)]
        later = {c: scenario.LATER_MESSAGES[c] for c in sorted(self.conditions) if c in scenario.LATER_MESSAGES}
        if later:  # left out otherwise, for the same reason
            parts["later messages"] = later
        return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:16]


def load(model: str | None = None, path: Path = HERE / "pilot.toml") -> Settings:
    try:
        raw = tomllib.loads(Path(path).read_text(encoding="utf-8-sig"))
        study, models = dict(raw["study"]), raw["models"]
        model = model or study["model"]
        if model not in models:
            raise SettingsError(f"model must be one of: {', '.join(models)}")
        chosen = models[model]
        settings = Settings(
            **{**study, "conditions": tuple(study["conditions"]), "model": model},
            model_id=chosen["id"], max_tokens=chosen["max_tokens"], prompt_cache=chosen["prompt_cache"],
            model_options=chosen.get("options", {}), prices=chosen["price"])
    except KeyError as error:
        raise SettingsError(f"{Path(path).name} has no setting called {error}") from None
    except (OSError, TypeError, ValueError) as error:  # ValueError covers TOML mistakes
        raise SettingsError(f"Problem in {Path(path).name}: {error}") from None
    settings.validate()
    return settings

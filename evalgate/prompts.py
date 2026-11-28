"""File-based prompt registry: prompts/<name>/<version>.yaml."""

from dataclasses import dataclass
from pathlib import Path

import yaml


@dataclass(frozen=True)
class Prompt:
    name: str
    version: str
    system: str
    user_template: str

    def render(self, **kwargs: str) -> str:
        return self.user_template.format(**kwargs)


def load_prompt(prompts_dir: Path, name: str, version: str) -> Prompt:
    data = yaml.safe_load((prompts_dir / name / f"{version}.yaml").read_text())
    return Prompt(name=name, version=version, system=data["system"].strip(), user_template=data["user"])


def list_versions(prompts_dir: Path, name: str) -> list[str]:
    return sorted(p.stem for p in (prompts_dir / name).glob("*.yaml"))

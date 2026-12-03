"""The bundled skill and its immutable Enterprise deployment snapshot."""
from dataclasses import dataclass, field
import hashlib
from pathlib import Path

import yaml
from deepagents.backends.utils import create_file_data
from deepagents.middleware.skills import MAX_SKILL_DESCRIPTION_LENGTH, MAX_SKILL_FILE_SIZE

SKILL_NAME = "customer-support-readonly"
SKILL_SOURCE = "/skills"
SKILL_PATH = f"{SKILL_SOURCE}/{SKILL_NAME}/SKILL.md"
SKILL_FILE = Path(__file__).parent / "assets" / SKILL_PATH.lstrip("/")


@dataclass(frozen=True)
class SkillSnapshot:
    content: bytes = field(repr=False)
    sha256: str = field(init=False)
    text: str = field(init=False, repr=False)

    def __post_init__(self):
        if not isinstance(self.content, bytes) or len(self.content) > MAX_SKILL_FILE_SIZE:
            raise ValueError("Invalid Enterprise skill file")
        text = self.content.decode("utf-8")
        lines = text.splitlines()
        if not lines or lines[0] != "---" or "---" not in lines[1:]:
            raise ValueError("Enterprise skill requires YAML frontmatter")
        end = lines.index("---", 1)
        frontmatter = yaml.safe_load("\n".join(lines[1:end]))
        if (not isinstance(frontmatter, dict) or set(frontmatter) != {"name", "description"}
                or frontmatter["name"] != SKILL_NAME
                or not isinstance(frontmatter["description"], str)
                or not 0 < len(frontmatter["description"].strip()) <= MAX_SKILL_DESCRIPTION_LENGTH
                or not any(line.strip() for line in lines[end + 1:])):
            raise ValueError("Enterprise skill accepts only the bundled name, description and instructions")
        object.__setattr__(self, "text", text)
        object.__setattr__(self, "sha256", hashlib.sha256(self.content).hexdigest())

    def identity(self) -> dict:
        return {"source": SKILL_SOURCE, "path": SKILL_PATH, "sha256": self.sha256,
                "read_only": True, "dynamic_tools": False}

    def files(self) -> dict:
        return {SKILL_PATH: create_file_data(self.text)}

    def matches(self, files: dict | None) -> bool:
        saved = (files or {}).get(SKILL_PATH)
        return isinstance(saved, dict) and saved.get("encoding") == "utf-8" and saved.get("content") == self.text


def load_skill(path: Path = SKILL_FILE) -> SkillSnapshot:
    return SkillSnapshot(path.read_bytes())

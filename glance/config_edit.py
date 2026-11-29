"""Edit config.yaml in place, keeping every comment and every other setting.

The installers and scripts/model.py change a handful of keys in a file the
user may already have edited by hand, so a YAML round-trip (which drops
comments and reflows the long prompts) is not an option.
"""
from __future__ import annotations

import re
import shutil
from pathlib import Path


def set_key(text: str, section: str, key: str, value: str) -> str:
    """Replace `key:` inside the top-level `section:` block.

    A commented-out `# key:` line is uncommented in place; a missing key is
    added at the top of the block; a missing section is appended.
    """
    block = re.compile(rf"(?ms)^{section}:\n(.*?)(?=^\S|\Z)")
    m = block.search(text)
    if not m:
        return text.rstrip("\n") + f"\n\n{section}:\n  {key}: {value}\n"
    body = m.group(1)
    line = re.compile(rf"(?m)^(\s+)#?\s*{key}:[^\n#]*(#.*)?$")
    if line.search(body):
        new_body = line.sub(
            lambda lm: f"{lm.group(1)}{key}: {value}"
            + (f"  {lm.group(2)}" if lm.group(2) else ""),
            body,
            count=1,
        )
    else:
        new_body = f"  {key}: {value}\n" + body
    return text[: m.start(1)] + new_body + text[m.end(1):]


def update(root: Path, changes: list[tuple[str, str, str]]) -> Path:
    """Apply (section, key, value) changes to root/config.yaml.

    Creates config.yaml from config.example.yaml first if there is none.
    """
    cfg = root / "config.yaml"
    if not cfg.exists():
        shutil.copyfile(root / "config.example.yaml", cfg)
    text = cfg.read_text(encoding="utf-8")
    for section, key, value in changes:
        text = set_key(text, section, key, value)
    cfg.write_text(text, encoding="utf-8")
    return cfg


def set_env(root: Path, name: str, value: str) -> Path:
    """Set NAME=value in root/.env, replacing any earlier line for NAME."""
    env = root / ".env"
    lines = env.read_text(encoding="utf-8").splitlines() if env.exists() else []
    lines = [ln for ln in lines if not ln.startswith(f"{name}=")]
    lines.append(f"{name}={value}")
    env.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return env

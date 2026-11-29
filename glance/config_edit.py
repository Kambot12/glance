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


#: Solve mode's CASE 1 paragraph, as shipped in config.example.yaml.
#: tests/test_local_model.py fails if the example file drifts from this.
SOLVE_ANSWER_FIRST = (
    "Answer the question shown on screen. Lead with the answer itself: no",
    "description of the screen, no restating of the question, no preamble, no",
    '"the screen shows". Give it in full, never just a label: for multiple',
    "choice give the option letter AND its text, and for a value include its",
    "units. Then at most three sentences of reasoning, only where they",
    "justify the answer. If there is no question on screen, reply with only:",
    "no question on screen.",
)

#: The same paragraph for models that must work it out before answering
#: (Tier.reason_first). Measured on qwen3-vl:2b: answer-first led with "112"
#: for 12 x 8 and only reached 96 in the reasoning after it; reason-first got
#: three quiz screens out of three.
SOLVE_REASON_FIRST = (
    "Answer the question shown on screen. Work it out FIRST, then answer.",
    "Start with at most three short lines of working - the calculation or the",
    "key reason, nothing else: no description of the screen, no restating of",
    'the question, no preamble, no "the screen shows". Then end with one',
    "final line in exactly this form: Answer: <the answer in full>. Never",
    "just a label: for multiple choice give the option letter AND its text,",
    'for example "Answer: C - 42 km", and for a value include its units. The',
    "final line must agree with your working. If there is no question on",
    "screen, reply with only: no question on screen.",
)


def _paragraph_re(lines: tuple[str, ...]) -> re.Pattern:
    # Whitespace-tolerant, so a re-wrapped copy still matches; anchored at
    # the line start so the indentation can be kept.
    words = " ".join(lines).split()
    return re.compile(r"(?m)^(?P<ind>[ \t]+)" + r"\s+".join(map(re.escape, words)))


def set_solve_style(root: Path, reason_first: bool) -> str:
    """Switch solve mode between answer-first and reason-first in config.yaml.

    Returns 'changed', 'already' or 'custom'. A solve prompt matching
    neither shipped wording has been edited by hand and is left alone.
    """
    cfg = root / "config.yaml"
    text = cfg.read_text(encoding="utf-8")
    want, other = ((SOLVE_REASON_FIRST, SOLVE_ANSWER_FIRST) if reason_first
                   else (SOLVE_ANSWER_FIRST, SOLVE_REASON_FIRST))
    if _paragraph_re(want).search(text):
        return "already"
    m = _paragraph_re(other).search(text)
    if not m:
        return "custom"
    ind = m.group("ind")
    replacement = "\n".join(ind + line for line in want)
    cfg.write_text(text[: m.start()] + replacement + text[m.end():], encoding="utf-8")
    return "changed"


def set_env(root: Path, name: str, value: str) -> Path:
    """Set NAME=value in root/.env, replacing any earlier line for NAME."""
    env = root / ".env"
    lines = env.read_text(encoding="utf-8").splitlines() if env.exists() else []
    lines = [ln for ln in lines if not ln.startswith(f"{name}=")]
    lines.append(f"{name}={value}")
    env.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return env

"""The skill's own files follow Anthropic's skill authoring best practices
(https://platform.claude.com/docs/en/agents-and-tools/agent-skills/best-practices): limits on the
frontmatter, a short SKILL.md that points to reference files one level deep, contents lists in the
longer references, forward slashes, nothing that ages, and at least three evaluations."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

SKILL_DIR = Path(__file__).resolve().parents[1]
SKILL = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
REFERENCES = sorted((SKILL_DIR / "references").glob("*.md"))


def _frontmatter() -> dict[str, str]:
    block = SKILL.split("---")[1]
    name = re.search(r"^name:\s*(.+)$", block, re.M).group(1).strip()
    desc = re.search(r"^description: >\n((?:  .*\n)+)", block, re.M).group(1)
    return {"name": name, "description": " ".join(line.strip() for line in desc.splitlines())}


def test_frontmatter_limits():
    fm = _frontmatter()
    assert re.fullmatch(r"[a-z0-9-]{1,64}", fm["name"]) and "claude" not in fm["name"] and "anthropic" not in fm["name"]
    desc = fm["description"]
    assert 0 < len(desc) <= 1024, f"description has {len(desc)} characters, the limit is 1024"
    assert "<" not in desc and ">" not in desc
    assert "Use when" in desc, "the description says what the skill does AND when to use it"
    assert not re.search(r"\b(I can|I will|you can|your)\b", desc, re.I), "third person only"


def test_skill_body_is_short_and_points_one_level_deep():
    body = SKILL.split("---", 2)[2]
    assert len(body.splitlines()) < 500
    for ref in REFERENCES:
        assert f"references/{ref.name}" in body, f"{ref.name} is not linked from SKILL.md"
    for ref in REFERENCES:
        for target in re.findall(r"references/([\w\-]+\.md)", ref.read_text(encoding="utf-8")):
            assert f"references/{target}" in body, f"{ref.name} points to {target}, which SKILL.md does not link itself"


@pytest.mark.parametrize("ref", REFERENCES, ids=lambda p: p.name)
def test_longer_references_start_with_a_contents_list(ref):
    text = ref.read_text(encoding="utf-8")
    if len(text.splitlines()) <= 100:
        pytest.skip("short enough to be read whole")
    head = "\n".join(text.splitlines()[:30])
    assert "## Contents" in head, f"{ref.name} has more than 100 lines and no '## Contents' at the top"
    listed = re.findall(r"\]\(#([\w\-]+)\)", head)
    anchors = {re.sub(r"[^\w\- ]", "", h.lower()).strip().replace(" ", "-") for h in re.findall(r"^## (.+)$", text, re.M)}
    assert listed and all(a in anchors for a in listed), f"{ref.name}: contents entries without a heading: {set(listed) - anchors}"


def test_no_windows_paths_and_nothing_that_ages():
    for path in [SKILL_DIR / "SKILL.md", *REFERENCES]:
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"\b(scripts|references|tests)\\\w", text), f"{path.name}: use forward slashes in paths"
        for stale in ("not built yet", "planned for", "adapter planned", "in v1", "so far:", "coming soon"):
            assert stale not in text, f"{path.name}: '{stale}' will be wrong one day; say what is, not what is planned"
    from rce import identify
    notes = [info.note or "" for info in list(identify.CLASSES.values()) + list(identify.GENERIC.values())]
    assert not [n for n in notes if "planned" in n or "v1" in n]


def test_at_least_three_evaluations_with_graders():
    cases = [d for d in (SKILL_DIR / "evals").iterdir() if d.is_dir()]
    assert len(cases) >= 3
    for case in cases:
        assert (case / "case.yaml").exists() and (case / "prompt.md").exists(), case.name
        assert list((case / "graders").glob("*.md")), f"{case.name} has no grader"
        prompt = (case / "prompt.md").read_text(encoding="utf-8")
        assert "192.168.178." not in prompt, f"{case.name}: the prompt assumes one particular home network"

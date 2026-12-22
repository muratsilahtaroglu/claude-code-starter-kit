"""The team rules (§10.40-42) load only where there is a team, and no citation of a rule dangles.

WHY THIS FILE EXISTS. `rules.md` is paid by every session; its team part (~12 KB) was a third of it and
bound nobody on a solo project. It moved to `rules-team.md`, imported by CLAUDE.md on team projects only.
Two ways that can rot: a team that silently runs WITHOUT its rules (CLAUDE.md is project-owned, so an
update cannot add the import), and a `§10.41` somewhere that points at a number nobody wrote.
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

KIT = Path(__file__).resolve().parents[2]
HOOK = KIT / ".claude" / "hooks" / "session-start-reground.sh"
IMPORT = re.compile(r"^@(?:\./)?rules-team\.md\s*$", re.M)
SOLO_CLAUDE = "# CLAUDE.md\n\n@rules.md\n@HANDOVER.md\n\nA team project also imports `@rules-team.md`.\n"
TEAM_CLAUDE = SOLO_CLAUDE.replace("@rules.md\n", "@rules.md\n@rules-team.md\n", 1)


def items(name):
    text = (KIT / name).read_text(encoding="utf-8")
    return [int(n) for n in re.findall(r"^(\d+)\. ", text, re.M)]


def is_template():
    return "(TEMPLATE)" in (KIT / "CLAUDE.md").read_text(encoding="utf-8").splitlines()[0]


@pytest.fixture
def project(tmp_path):
    for c in (["init", "-q"], ["config", "user.name", "own"], ["config", "user.email", "o@example.invalid"]):
        subprocess.run(["git", "-C", str(tmp_path), *c], check=True)
    (tmp_path / ".claude" / "agents").mkdir(parents=True)
    (tmp_path / "CLAUDE.md").write_text(SOLO_CLAUDE)
    (tmp_path / "rules.md").write_text("# rules\n")
    (tmp_path / "rules-team.md").write_text("# team rules\n")
    return tmp_path


def reground(project, source="startup"):
    env = {**os.environ, "CLAUDE_PROJECT_DIR": str(project)}
    p = subprocess.run(["bash", str(HOOK)], input=json.dumps({"source": source, "session_id": "s1"}),
                       capture_output=True, text=True, env=env, cwd=str(project))
    assert p.returncode == 0, p.stderr
    return p.stdout


def test_every_rule_number_is_still_in_rules_md_once_and_the_team_file_holds_40_to_42():
    if not (KIT / "rules-team.md").exists():
        pytest.skip("this project keeps its own rules layout")
    got = items("rules.md")
    assert len(got) == len(set(got)), "a rule number appears twice"
    if is_template():       # a project prunes rules it does not need and adds its own
        assert sorted(got) == list(range(0, 43)), got
        assert items("rules-team.md") == [40, 41, 42]


def test_every_cited_rule_number_exists():
    if not is_template():
        pytest.skip("a project may prune rules the kit's own files still cite")
    have = {str(n) for n in items("rules.md")}
    bad = []
    files = [*KIT.glob("*.md"), *(KIT / "docs").glob("*.md"), *(KIT / ".claude").rglob("*.md"),
             *(KIT / ".claude" / "hooks").glob("*.*"), *(KIT / ".claude").glob("*.py")]
    for f in files:
        for sec, n in re.findall(r"§(\d+)\.(\d+)", f.read_text(encoding="utf-8", errors="replace")):
            if int(sec) <= 10 and n not in have:
                bad.append(f"{f.relative_to(KIT)}: §{sec}.{n}")
    assert not bad, bad


@pytest.mark.parametrize("source", ["startup", "resume", "compact"])
@pytest.mark.parametrize("marker", ["charter", "owner"])
def test_a_team_without_the_import_is_told_to_read_the_rules_at_every_start(project, source, marker):
    if marker == "charter":
        (project / ".claude/agents/team-bob.md").write_text("Role: worker\n")
    else:
        (project / ".claude/project-owner").write_text("own\n")
    out = reground(project, source)
    assert "READ rules-team.md now" in out and "'@rules-team.md'" in out


@pytest.mark.parametrize("source", ["startup", "resume", "compact"])
def test_a_solo_project_and_a_correctly_wired_team_hear_nothing(project, source):
    assert "rules-team.md" not in reground(project, source)          # solo
    (project / ".claude/agents/team-bob.md").write_text("Role: worker\n")
    (project / "CLAUDE.md").write_text(TEAM_CLAUDE)
    assert "rules-team.md" not in reground(project, source)          # team, imported


def test_an_inline_import_counts_and_a_mention_in_backticks_does_not(project):
    (project / ".claude/project-owner").write_text("own\n")
    (project / "CLAUDE.md").write_text("# C\n- team rules: @rules-team.md\n")
    assert "rules-team.md" not in reground(project)
    (project / "CLAUDE.md").write_text("# C\n- team rules: `@rules-team.md`\n")
    assert "READ rules-team.md now" in reground(project)


def test_an_import_whose_file_is_missing_is_reported(project):
    (project / ".claude/project-owner").write_text("own\n")
    (project / "CLAUDE.md").write_text(TEAM_CLAUDE)
    (project / "rules-team.md").unlink()
    assert "file is MISSING" in reground(project)


def test_a_team_that_took_the_short_rules_but_not_the_new_file_is_told(project):
    (project / ".claude/project-owner").write_text("own\n")
    (project / "rules-team.md").unlink()
    assert "rules-team.md" not in reground(project)      # old rules.md: 40-42 are still in it, in full
    (project / "rules.md").write_text("40. **Team** — full text: `rules-team.md`\n")
    assert "rules-team.md is MISSING" in reground(project)


def test_the_kit_ships_solo_and_both_wizards_add_the_import():
    skills = KIT / ".claude" / "skills"
    for name in ("keel-team", "keel-agent-team-create", "keel-update"):
        assert "`@rules-team.md`" in (skills / name / "SKILL.md").read_text(encoding="utf-8"), name
    if is_template():                          # an adopted project may be a team
        assert not IMPORT.search((KIT / "CLAUDE.md").read_text(encoding="utf-8"))


def test_the_size_gate_counts_the_team_rules_only_when_they_are_imported(project):
    (project / "rules-team.md").write_text("x" * 40 + "\n" + "y\n" * 5000)
    run = lambda: subprocess.run([sys.executable, str(KIT / ".claude/keel-compact-check.py")], text=True,
                                 capture_output=True, cwd=str(project),
                                 env={**os.environ, "CLAUDE_PROJECT_DIR": str(project)}).stdout
    assert "rules-team.md" not in run()
    (project / "CLAUDE.md").write_text(TEAM_CLAUDE)
    assert re.search(r"PASS rules-team\.md\s+9\.8/48 KB, imported", run())
    assert "rules-team.md is" not in reground(project)
    (project / ".claude/keel-caps").write_text("RULES_KB=5\n")        # the same cap key as rules.md
    assert re.search(r"RED\s+rules-team\.md", run())
    assert "rules-team.md is 9 KB (cap 5 KB" in reground(project)

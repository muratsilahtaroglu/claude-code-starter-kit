"""/keel-adopt copies the kit's discipline into a project, never the kit's own history or local files.

WHY THIS FILE EXISTS. The documented command used to rsync a kit WORKING folder: a dry run carried 432 files,
268 of them unknown to git (settings.local.json, the ritual-log, snapshots of the kit's memory, test logs),
plus the kit's own reports. The command in the skill is run here exactly as written.

KIT-OWNED FILE (`/keel-update` TOOLING exception, `tests/unit/test_keel_*.py`).
"""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

KIT = Path(__file__).resolve().parents[2]
SKILL = KIT / ".claude" / "skills" / "keel-adopt" / "SKILL.md"


@pytest.mark.skipif(not shutil.which("rsync"), reason="no rsync here")
def test_the_adopt_command_brings_the_discipline_and_nothing_of_the_kit_itself(tmp_path):
    kit = tmp_path / "kit"
    files = ["rules.md", "CLAUDE.md", "README.md", "LICENSE", ".gitignore", ".claude/settings.json", "docs/security.md",
             ".claude/hooks/block-dangerous.sh", "reports/README.md", "reports/team/README.md",
             "reports/2026-01-01-kit-history.md", "research/README.md", "research/web/findings.md",
             "tests/README.md", ".claude/last-audit"]
    local = [".claude/settings.local.json", ".claude/ritual-log", ".claude/snapshots/a-HANDOVER.md",
             "reports/tests/2026-01-01/1-pytest.log"]
    for f in files + local:
        (kit / f).parent.mkdir(parents=True, exist_ok=True)
        (kit / f).write_text("kit\n")
    (kit / ".gitignore").write_text(".claude/settings.local.json\n.claude/ritual-log*\n.claude/snapshots/\nreports/tests/*/\n")
    g = ["git", "-C", str(kit), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    for args in (["init", "-q"], ["add", "."], ["commit", "-qm", "kit"]):
        subprocess.run(g + args, check=True)

    project = tmp_path / "project"
    (project / ".git").mkdir(parents=True)
    (project / "CLAUDE.md").write_text("mine\n")
    command = re.search(r"```bash\n(rm -rf <scratch>/keel-latest.*?)```", SKILL.read_text(encoding="utf-8"), re.S).group(1)
    command = command.replace("<scratch>/keel-latest", str(tmp_path / "clone")).replace("<keel>", "file://" + str(kit))
    subprocess.run(["bash", "-ec", command], cwd=project, check=True, capture_output=True)

    got = {str(p.relative_to(project)) for p in project.rglob("*") if p.is_file()}
    assert got == set(files) - {"README.md", "LICENSE", "reports/2026-01-01-kit-history.md", "research/web/findings.md",
                               ".claude/last-audit"}
    assert (project / "CLAUDE.md").read_text() == "mine\n"
    assert not list((project / ".git").iterdir()), "the kit's git history came along"


def test_the_readme_leaves_the_same_paths_out_as_the_skill():
    def excludes(text):
        m = re.search(r"^rsync -av --ignore-existing (?:.*\\\n)*.*$", text, re.M)
        return set(re.findall(r"--exclude='?([^'\s]+)", m.group(0))) if m else None

    readme = excludes((KIT / "README.md").read_text(encoding="utf-8"))
    if readme is None:
        pytest.skip("this project has its own README")
    assert readme == excludes(SKILL.read_text(encoding="utf-8")) != set()


def test_a_failed_clone_never_copies_a_leftover_folder(tmp_path):
    for name, path, old in (("README.md", KIT / "README.md", "/tmp/keel/"), ("skill", SKILL, "<scratch>/keel-latest/")):
        blocks = [b for b in re.findall(r"```bash\n(.*?)```", path.read_text(encoding="utf-8"), re.S) if "--ignore-existing" in b]
        if not blocks:
            continue
        left, project = tmp_path / (name + "-left"), tmp_path / (name + "-project")
        (left / "x").mkdir(parents=True)
        project.mkdir()
        block = blocks[0].replace("/path/to/your-project/", f"{project}/").replace(old.rstrip("/"), str(left))
        block = re.sub(r"https://\S+|<keel>", "file:///nonexistent-kit", block).replace("rm -rf", "true")
        subprocess.run(["bash", "-c", block], cwd=project, capture_output=True)
        assert not list(project.iterdir()), name

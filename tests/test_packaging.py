"""test_packaging.py - Goal 1 packaging smoke (pyproject + SKILL.md + scripts package)"""
from pathlib import Path
import tomllib

ROOT = Path(__file__).resolve().parent.parent


def test_pyproject_toml_exists_and_valid():
    p = ROOT / "pyproject.toml"
    assert p.exists(), "pyproject.toml missing"
    data = tomllib.loads(p.read_text(encoding="utf-8"))
    proj = data["project"]
    assert proj["name"] == "video-summary", f"name is {proj.get('name')!r}"
    assert proj["version"].startswith("1."), f"version is {proj.get('version')!r}"
    deps = "\n".join(proj.get("dependencies", []))
    assert "yaml" in deps.lower() or "pyyaml" in deps.lower(), "must declare PyYAML"
    # entry point exists
    scripts = proj.get("scripts", {})
    assert "video-summary" in scripts, f"scripts entry missing - got {list(scripts)}"
    assert scripts["video-summary"] == "scripts.dispatch:main"


def test_skill_md_has_frontmatter():
    p = ROOT / "SKILL.md"
    assert p.exists(), "SKILL.md missing"
    txt = p.read_text(encoding="utf-8")
    assert txt.startswith("---\n"), "must start with YAML frontmatter"
    assert "name: video-summary" in txt, "name field missing"
    assert "description:" in txt, "description field missing"
    desc_line = txt.split("description:", 1)[1].split("\n", 1)[0].strip()
    assert len(desc_line) > 50, f"description too short for trigger ({len(desc_line)} chars)"


def test_scripts_is_package():
    assert (ROOT / "scripts" / "__init__.py").exists(), \
        "scripts/__init__.py needed for [project.scripts] entry point"
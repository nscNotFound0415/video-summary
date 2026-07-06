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


def test_pyproject_declares_openai_dep():
    """#A: openai must be declared as dep (defensive — even if LLMConfig uses urllib)."""
    p = ROOT / "pyproject.toml"
    data = tomllib.loads(p.read_text(encoding="utf-8"))
    deps = data["project"].get("dependencies", [])
    assert any("openai" in d.lower() for d in deps), \
        f"pyproject.toml dependencies must include 'openai>=1.0', got {deps}"


def test_pyproject_includes_references_in_package_data():
    """#A: [tool.setuptools.package-data] must include references/**/*.md so summarize.md ships in pip install."""
    p = ROOT / "pyproject.toml"
    data = tomllib.loads(p.read_text(encoding="utf-8"))
    pkg_data = data.get("tool", {}).get("setuptools", {}).get("package-data", {})
    # flatten all string-list values into one big string
    flat = " ".join(
        item
        for v in pkg_data.values()
        for item in (v if isinstance(v, list) else [v])
    )
    assert "references" in flat and "*.md" in flat, \
        f"package-data must include references/**/*.md, got {pkg_data!r}"


def test_skill_md_has_disable_model_invocation_explicit():
    """#C: frontmatter must explicitly declare disable-model-invocation: false (OpenCode best practice)."""
    p = ROOT / "SKILL.md"
    txt = p.read_text(encoding="utf-8")
    assert txt.startswith("---\n"), "frontmatter missing"
    fm = txt.split("---", 2)[1]
    assert "disable-model-invocation:" in fm, \
        f"frontmatter must explicitly set 'disable-model-invocation: false', got:\n{fm}"
    val = [l for l in fm.splitlines() if l.strip().startswith("disable-model-invocation:")][0]
    assert val.split(":", 1)[1].strip().lower() == "false", \
        f"disable-model-invocation must be 'false' (skill is user-invoked), got: {val!r}"
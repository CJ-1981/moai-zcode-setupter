"""Port moai-adk Claude Code assets into ZCode-compatible project files.

Supports two moai-adk generations:

- v3.x (Go binary, "moai" / "moai-adk" on PATH): runs
  `moai init --non-interactive --force`, then ports the project-deployed
  `.claude/skills` + `.claude/commands/moai`. If no v3 binary is installed,
  falls back to a shallow GitHub clone of modu-ai/moai-adk (read-only port,
  no init).
- v0.x / v1.x (legacy Python package via `uv tool install moai-adk`): runs
  `moai-adk init -y --force` and ports templates from the uv site-packages
  path.

What gets written for ZCode:
- `.zcode/skills/<skill>/` — moai skills (frontmatter cleaned)
- `.zcode/skills/moai-cmd-<name>/SKILL.md` — the slash commands converted
  into ZCode skills
- `AGENTS.md` (v3 init creates it natively; legacy path creates it from the
  CLAUDE.md template; never overwritten)
- a small ZCode section in `.gitignore`
"""

from __future__ import annotations

import glob
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field

LEGACY_MOAI_BIN = os.path.expanduser("~/.local/bin/moai-adk")
CLONE_CACHE = os.path.expanduser("~/.moai-zcode-setupter/moai-adk-src")
MOAI_REPO = "https://github.com/modu-ai/moai-adk.git"
SETUPTER_VERSION = "0.6.2"

# Title of the 0.34-era CLAUDE.md; used to detect a legacy file that v3 init
# preserved instead of replacing.
LEGACY_CLAUDE_MARKER = "Mr. Alfred Execution Directive"


@dataclass
class SetupReport:
    target: str
    steps: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    copied_skills: list = field(default_factory=list)
    converted_commands: list = field(default_factory=list)

    def log(self, msg: str) -> None:
        self.steps.append(msg)


# ---------------------------------------------------------------------------
# Locate moai-adk: v3 binary > legacy python tool
# ---------------------------------------------------------------------------


def _run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=kw.pop("timeout", 180), **kw)


def find_moai() -> tuple[str | None, str]:
    """Return (kind, version): kind in {"v3", "v4", "legacy", None}.

    Explicit ~/.local/bin paths are checked because GUI apps launched from
    Finder get a minimal PATH that doesn't include it.
    """
    kind, version, _ = _locate_moai()
    return kind, version


def _locate_moai() -> tuple[str | None, str, str | None]:
    """Return (kind, version, binary path); kind in {"v3", "v4", "legacy", None}.

    v4 (the Rust edition) is only reported when nothing usable comes after it:
    this setupter cannot drive it (no `moai init`, another skill layout).
    """
    moai_candidates = [shutil.which("moai"), os.path.expanduser("~/.local/bin/moai")]
    if os.name == "nt":
        moai_candidates += [
            os.path.expandvars(r"%LOCALAPPDATA%\Programs\moai\moai.exe"),
            os.path.expanduser("~/.local/bin/moai.exe"),
        ]
    candidates = [
        ("moai", p) for p in moai_candidates
    ] + [("moai-adk", p) for p in (shutil.which("moai-adk"), LEGACY_MOAI_BIN)]
    v4: tuple[str, str] | None = None
    for name, path in candidates:
        if not (path and os.path.isfile(path) and os.access(path, os.X_OK)):
            continue
        try:
            proc = _run([path, "--version"])
        except Exception:
            continue
        out = proc.stdout + proc.stderr
        m = re.search(r"(\d+\.\d+(?:\.\d+)?)", out)
        if not m:
            continue
        major = int(m.group(1).split(".")[0])
        version = m.group(1)
        if "(rust)" in out:
            v4 = v4 or (version, path)
        elif major >= 2:
            return "v3", version, path
        elif name == "moai-adk":
            return "legacy", version, path
    if v4:
        return "v4", v4[0], v4[1]
    return None, "", None


def _version_tuple(v: str) -> tuple[int, ...]:
    return tuple(int(p) for p in re.findall(r"\d+", v)[:3])


def _tag_version(tag: str) -> str | None:
    """Bare version from a release tag ('moai-adk-v4.2.0' / 'v0.6.1' -> '4.2.0' / '0.6.1')."""
    m = re.search(r"v?(\d+\.\d+(?:\.\d+)?)\s*$", tag.strip())
    return m.group(1) if m else None

SETUPTER_REPO = "CJ-1981/moai-zcode-setupter"
MOAI_REPO_SLUG = "modu-ai/moai-adk"
MOAI_RAW_BASE = f"https://raw.githubusercontent.com/{MOAI_REPO_SLUG}"

# v3 is the generation this setupter works with: v4 (the Rust edition) has no
# `moai init` and ships one `moai` skill instead of the moai-* skill folders.
# v3 releases are plain `v3.x` tags, but /releases/latest and the installer
# served at adk.mo.ai.kr can name v4 — so both the version check and the
# installer are pinned to the v3 line. MOAI_V3_TAG is the tag whose installer
# script and templates (the clone fallback) are used.
MOAI_V3_TAG = "v3.1.2"
_V3_TAG_RE = re.compile(r"^v3\.\d+(?:\.\d+)?$")


def get_latest_setupter_version() -> str | None:
    """Latest setupter release tag from the GitHub API (None if unreachable)."""
    import json
    import urllib.request

    url = f"https://api.github.com/repos/{SETUPTER_REPO}/releases/latest"
    req = urllib.request.Request(url, headers={"User-Agent": "moai-zcode-setupter"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            tag = json.load(resp).get("tag_name", "")
    except Exception:
        return None
    return m.group(1) if m else None


def download_setupter_update(report: SetupReport) -> str | None:
    """Download the latest setupter release archive to ~/Downloads.

    Returns the saved path (the user replaces the installed app manually —
    a running app cannot safely overwrite itself).
    """
    import urllib.request

    asset = (
        "MoAI-ZCode-Setupter-windows.zip"
        if os.name == "nt"
        else "MoAI-ZCode-Setupter-macos.zip"
    )
    url = f"https://github.com/{SETUPTER_REPO}/releases/latest/download/{asset}"
    dst = os.path.expanduser(f"~/Downloads/{asset}")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "moai-zcode-setupter"})
        with urllib.request.urlopen(req, timeout=120) as resp, open(dst, "wb") as f:
            while True:
                chunk = resp.read(1 << 16)
                if not chunk:
                    break
                f.write(chunk)
    except Exception as exc:
        report.warnings.append(f"Download failed: {exc}")
        return None
    report.log(f"Downloaded latest setupter to {dst}")
    report.log(
        "Quit this app, replace the installed copy with the downloaded one, "
        "and relaunch."
    )
    return dst


def get_latest_moai_version() -> str | None:
    """Newest stable v3.x moai-adk release (None if unreachable).

    Read from the release list: /releases/latest can name a v4 release.
    """
    import json
    import urllib.request

    req = urllib.request.Request(
        f"https://api.github.com/repos/{MOAI_REPO_SLUG}/releases?per_page=30",
        headers={"User-Agent": "moai-zcode-setupter"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            releases = json.load(resp)
    except Exception:
        return None
    tags = [
        r.get("tag_name", "") for r in releases
        if _V3_TAG_RE.match(r.get("tag_name", ""))
        and not r.get("draft") and not r.get("prerelease")
    ]
    if not tags:
        return None
    return max(tags, key=_version_tuple).lstrip("v")


def moai_install_cmd(version: str) -> list[str]:
    """Command that runs the v3 installer (from the pinned tag) for `version`.

    On Windows the script is saved first: a piped `irm | iex` gets no
    arguments, and without --version the v3 installer resolves v4 as latest.
    """
    if os.name == "nt":
        import tempfile
        import urllib.request

        url = f"{MOAI_RAW_BASE}/{MOAI_V3_TAG}/install.ps1"
        req = urllib.request.Request(url, headers={"User-Agent": "moai-zcode-setupter"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            script = resp.read()
        fd, path = tempfile.mkstemp(suffix=".ps1")
        with os.fdopen(fd, "wb") as f:
            f.write(script)
        return [
            "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
            "-File", path, "--version", version,
        ]
    return [
        "bash", "-c",
        f"curl -fsSL {MOAI_RAW_BASE}/{MOAI_V3_TAG}/install.sh | bash -s -- --version {version}",
    ]


def install_or_update_moai(report: SetupReport) -> bool:
    """Run the v3 moai-adk installer. Returns True on success."""
    version = get_latest_moai_version() or MOAI_V3_TAG.lstrip("v")
    before = _locate_moai()[1]
    report.log(f"Installing moai-adk v3 ({version}; currently: {before or 'not installed'}) ...")
    try:
        proc = _run(moai_install_cmd(version), timeout=600)
    except Exception as exc:
        report.warnings.append(f"Installer failed to run: {exc}")
        return False
    out = (proc.stdout + proc.stderr).strip()
    if out:
        report.log(f"installer output (tail):\n{out[-1200:]}")
    after = _locate_moai()
    if after[0] != "v3":
        report.warnings.append(
            "Installer finished but no v3 moai binary detected afterwards; "
            "you may need to open a new terminal so PATH refreshes."
        )
        return False
    report.log(f"moai-adk now: {after[1]}")
    return True


def ensure_clone(report: SetupReport) -> str | None:
    """Shallow-clone (or refresh) the moai-adk repo at the pinned v3 tag as a
    template source (main holds v4, whose layout this setupter cannot port)."""
    marker = os.path.join(CLONE_CACHE, ".git")
    if os.path.isdir(marker):
        report.log(f"Refreshing cached clone at {CLONE_CACHE} ({MOAI_V3_TAG}) ...")
        proc = _run([
            "git", "-C", CLONE_CACHE, "fetch", "-q", "--depth", "1",
            "origin", f"refs/tags/{MOAI_V3_TAG}:refs/tags/{MOAI_V3_TAG}",
        ])
        if proc.returncode == 0:
            _run(["git", "-C", CLONE_CACHE, "reset", "-q", "--hard", MOAI_V3_TAG])
            return CLONE_CACHE
        report.warnings.append("Could not refresh clone; using existing copy.")
        return CLONE_CACHE
    os.makedirs(os.path.dirname(CLONE_CACHE), exist_ok=True)
    report.log(f"Cloning {MOAI_REPO} at {MOAI_V3_TAG} (shallow) ...")
    proc = _run(
        ["git", "clone", "-q", "--depth", "1", "--branch", MOAI_V3_TAG, MOAI_REPO, CLONE_CACHE],
        timeout=300)
    if proc.returncode != 0:
        report.warnings.append(
            f"git clone failed: {(proc.stderr or proc.stdout).strip()[:200]}"
        )
        return None
    return CLONE_CACHE


# ---------------------------------------------------------------------------
# Frontmatter / body conversion (shared by both generations)
# ---------------------------------------------------------------------------

_FRONTMATTER_RE = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)


def _parse_frontmatter(text: str) -> tuple[dict, str]:
    m = _FRONTMATTER_RE.match(text)
    if not m:
        return {}, text
    meta: dict[str, str] = {}
    for line in m.group(1).splitlines():
        if ":" in line:
            k, _, v = line.partition(":")
            meta[k.strip()] = v.strip().strip('"').strip("'")
    return meta, text[m.end():]


def clean_skill_md(text: str) -> str:
    """Rewrite frontmatter as guaranteed-valid YAML (name + description only).

    Some upstream SKILL.md files carry extra frontmatter keys that are not
    valid YAML (empty tags: with unindented continuation lines). Strict
    parsers (Antigravity) reject those, so only the two standard keys are
    kept, with the description sanitized onto one quoted line.
    """
    meta, body = _parse_frontmatter(text)
    body = convert_claude_mechanics(body)
    name = meta.get("name", "").strip()
    description = meta.get("description", "").strip()
    # Fold multi-line descriptions and strip characters that break one-line YAML.
    description = " ".join(description.split()).replace('"', "'")
    if not name:
        return body
    fm = (
        "---\n"
        f"name: {name}\n"
        f'description: "{description}"\n'
        "---\n"
    )
    return fm + body


def convert_claude_mechanics(body: str) -> str:
    # !command (or !`command`) pre-execution lines -> run instructions.
    body = re.sub(
        r"^!?`?(.+?)`?$",
        lambda m: (
            f"- Run in the project shell: `{m.group(1).strip()}`"
            if m.group(0).startswith("!")
            else m.group(0)
        ),
        body,
        flags=re.MULTILINE,
    )
    # @file includes -> read instructions (only bare @path lines).
    body = re.sub(r"^@(\S+)$", r"- Read this file first: `\1`", body, flags=re.MULTILINE)
    body = body.replace("$ARGUMENTS", "<the user's arguments to this skill>")
    return body


def convert_command(text: str, filename: str) -> str:
    """Convert a Claude Code command file into a ZCode SKILL.md."""
    meta, body = _parse_frontmatter(text)
    slug = filename.removesuffix(".md")
    skill_name = "moai-cmd-" + slug
    body = convert_claude_mechanics(body)
    description = meta.get("description", f"MoAI-ADK {slug} step (ported from Claude Code)")
    header = (
        f"---\nname: {skill_name}\n"
        f'description: "MoAI workflow step (ported from Claude Code). {description}"\n'
        "---\n\n"
        f"# Ported Claude Code command: /moai {slug}\n\n"
        "Converted from a Claude Code slash command; `!cmd` context, `@file` "
        "includes and `$ARGUMENTS` were rewritten as instructions. Follow them "
        "literally before continuing.\n\n"
    )
    return header + body


# ---------------------------------------------------------------------------
# Skill categories
# ---------------------------------------------------------------------------

SKILL_CATEGORIES = {
    "foundation": "moai-foundation-* (TRUST-5, SPEC-First TDD core) — required",
    "workflow": "moai-workflow-* (spec/testing workflow + core agents) — required",
    "domain": "moai-domain-* (backend/frontend/database/design)",
    "ref": "moai-ref-* (reference playbooks: security, testing, patterns)",
    # v3 no longer ships these; kept for legacy (v0.x) installs only.
    "lang": "moai-lang-* (languages, legacy v0.x only)",
    "platform": "moai-platform-* (supabase/vercel/..., legacy v0.x only)",
    "library": "moai-library-* (mermaid/nextra/..., legacy v0.x only)",
    "mcp": "moai-mcp-* (figma/notion, legacy v0.x only)",
}
REQUIRED_CATEGORIES = {"foundation", "workflow"}

# 0.34-era skills that no longer exist in v3 but survive in projects
# (v3 init preserves existing files); never port them.
LEGACY_STALE_SKILLS = {
    "moai-foundation-claude",
    "moai-foundation-context",
    "moai-foundation-philosopher",
    "moai-workflow-jit-docs",
    "moai-workflow-templates",
}

# Core single-instance v3 skills (no category prefix beyond "moai-");
# always included alongside the required categories.
CORE_SINGLE_SKILLS = {
    "moai",
    "moai-factory-foreman",
    "moai-harness-learner",
    "moai-jev-skill-suggestion",
    "moai-lane-watchdog",
    "moai-meta-harness",
}


def _skill_category(name: str) -> str | None:
    if not name.startswith("moai-"):
        return None
    if name in CORE_SINGLE_SKILLS:
        return "workflow"
    rest = name.removeprefix("moai-")
    for cat in SKILL_CATEGORIES:
        if rest.startswith(cat + "-"):
            return cat
    return None


def copy_skills_from(
    src_root: str, target: str, categories: set[str], report: SetupReport,
    dst_subdir: str = os.path.join(".zcode", "skills"),
) -> None:
    """Copy moai skills from a .claude/skills (or templates) root.

    Also removes stale moai-* skills in the destination that no longer exist
    in the source (e.g. 0.34-era skills after upgrading to v3).
    """
    dst_root = os.path.join(target, *dst_subdir.split("/"))
    if not os.path.isdir(src_root):
        report.warnings.append(f"Skills source not found: {src_root}")
        return
    source_names = set()
    for name in sorted(os.listdir(src_root)):
        if name in LEGACY_STALE_SKILLS:
            continue
        cat = _skill_category(name)
        if cat is None:  # uncategorized (e.g. the "moai" dispatcher is handled too)
            cat = "workflow" if name == "moai" else None
        if cat is None:
            continue
        if cat not in categories and cat not in REQUIRED_CATEGORIES:
            continue
        source_names.add(name)
        src = os.path.join(src_root, name)
        dst = os.path.join(dst_root, name)
        if os.path.isdir(src):
            shutil.copytree(src, dst, dirs_exist_ok=True)
            skill_md = os.path.join(dst, "SKILL.md")
            if os.path.isfile(skill_md):
                with open(skill_md) as f:
                    text = f.read()
                with open(skill_md, "w") as f:
                    f.write(clean_skill_md(text))
            report.copied_skills.append(name)
    # Drop stale moai-* skills (from an older moai-adk generation) that the
    # current source no longer ships. Never touches non-moai skills.
    stale = []
    if os.path.isdir(dst_root):
        for name in sorted(os.listdir(dst_root)):
            if name.startswith("moai-") and name not in source_names:
                shutil.rmtree(os.path.join(dst_root, name), ignore_errors=True)
                stale.append(name)
    if stale:
        report.log(f"Removed {len(stale)} stale skills: {', '.join(stale)}")
    report.log(f"Copied {len(report.copied_skills)} skills to {dst_subdir}")


def convert_commands_from(
    src_root: str, target: str, report: SetupReport,
    dst_subdir: str = os.path.join(".zcode", "skills"),
) -> None:
    dst_root = os.path.join(target, *dst_subdir.split("/"))
    if not os.path.isdir(src_root):
        report.warnings.append(f"Commands source not found: {src_root}")
        return
    converted = set()
    for filename in sorted(os.listdir(src_root)):
        if not filename.endswith(".md"):
            continue
        # 0.34-era numbered commands (0-project.md, 1-plan.md, ...) that v3
        # init preserved in the project; their v3 replacements exist.
        if re.match(r"^\d+-", filename):
            report.log(f"Skipped legacy 0.34 command file: {filename}")
            continue
        with open(os.path.join(src_root, filename)) as f:
            text = f.read()
        slug = filename.removesuffix(".md")
        skill_dir = os.path.join(dst_root, f"moai-cmd-{slug}")
        os.makedirs(skill_dir, exist_ok=True)
        with open(os.path.join(skill_dir, "SKILL.md"), "w") as f:
            f.write(convert_command(text, filename))
        report.converted_commands.append(f"moai-cmd-{slug}")
        converted.add(f"moai-cmd-{slug}")
    # Drop stale moai-cmd-* skills (e.g. 0.34-era numbered commands).
    stale = []
    if os.path.isdir(dst_root):
        for name in sorted(os.listdir(dst_root)):
            if name.startswith("moai-cmd-") and name not in converted:
                shutil.rmtree(os.path.join(dst_root, name), ignore_errors=True)
                stale.append(name)
    if stale:
        report.log(f"Removed {len(stale)} stale command skills: {', '.join(stale)}")
    report.log(
        f"Converted {len(report.converted_commands)} commands to skills: "
        + ", ".join(report.converted_commands)
    )


# ---------------------------------------------------------------------------
# gitignore
# ---------------------------------------------------------------------------

ZCODE_GITIGNORE_BLOCK = """\
# ---------------------------------------------
# ZCode (ported MoAI-ADK skills are tracked; local state ignored)
# ---------------------------------------------
.zcode/settings.local*
.zcode/*.local.*

# Ported skills secrets (mirror moai-adk's .claude/skills rules)
.zcode/skills/*/.env*
.zcode/skills/*/secrets/
.zcode/skills/*/*/*secret*
.zcode/skills/*/*/*key*
.zcode/skills/*/*/*token*
.agents/skills/*/.env*
.agents/skills/*/secrets/
.agents/skills/*/*/*secret*
.agents/skills/*/*/*key*
.agents/skills/*/*/*token*
"""


def update_gitignore(target: str, report: SetupReport) -> None:
    path = os.path.join(target, ".gitignore")
    existing = ""
    if os.path.isfile(path):
        with open(path) as f:
            existing = f.read()
        if "# ZCode (ported MoAI-ADK skills" in existing:
            report.log(".gitignore already has a ZCode section; left untouched.")
            return
    with open(path, "a") as f:
        if existing and not existing.endswith("\n"):
            f.write("\n")
        f.write("\n" + ZCODE_GITIGNORE_BLOCK)
    report.log("Appended ZCode section to .gitignore (skills tracked, local state/secrets ignored)")


AGENTS_NOTE = (
    "<!-- Derived from CLAUDE.md by MoAI-ZCode-Setupter for ZCode. `/moai <cmd>` "
    "slash commands map to the `moai-cmd-*` skills in .zcode/skills/. -->\n\n"
)


def derive_agents_md(target: str, report: SetupReport) -> None:
    """(Re)build AGENTS.md from the project's CLAUDE.md if it is stale."""
    agents = os.path.join(target, "AGENTS.md")
    claude = os.path.join(target, "CLAUDE.md")
    if not os.path.isfile(claude):
        return
    with open(claude) as f:
        text = f.read()
    if os.path.isfile(agents):
        with open(agents) as f:
            current = f.read()
        if LEGACY_CLAUDE_MARKER not in text and LEGACY_CLAUDE_MARKER not in current:
            report.log("AGENTS.md already present and current; left as is.")
            return
    with open(agents, "w") as f:
        f.write(AGENTS_NOTE + text)
    report.log("Created/refreshed AGENTS.md (derived from project CLAUDE.md)")


def refresh_legacy_claude_md(target: str, binpath: str, report: SetupReport) -> None:
    """If v3 init preserved a 0.34-era CLAUDE.md, replace it with the v3 one.

    v3 init keeps an existing CLAUDE.md, so projects ported in the 0.34 days
    keep outdated instructions. The old file is backed up as
    CLAUDE.md.moai034.bak before replacement.
    """
    claude = os.path.join(target, "CLAUDE.md")
    if not os.path.isfile(claude):
        return
    with open(claude) as f:
        text = f.read()
    if LEGACY_CLAUDE_MARKER not in text:
        return
    import tempfile

    with tempfile.TemporaryDirectory(prefix="moai-fresh-") as tmp:
        _run(["git", "init", "-q"], cwd=tmp)
        proc = _run([binpath, "init", "--non-interactive"], cwd=tmp)
        fresh = os.path.join(tmp, "CLAUDE.md")
        if proc.returncode != 0 or not os.path.isfile(fresh):
            report.warnings.append(
                "Project CLAUDE.md is the legacy 0.34 version and a fresh v3 "
                "copy could not be generated; left as is."
            )
            return
        backup = os.path.join(target, "CLAUDE.md.moai034.bak")
        if not os.path.exists(backup):
            shutil.copy2(claude, backup)
        shutil.copy2(fresh, claude)
    report.log(
        "Replaced legacy 0.34 CLAUDE.md with v3 version (old file: CLAUDE.md.moai034.bak)"
    )


# ---------------------------------------------------------------------------
# Setup orchestration
# ---------------------------------------------------------------------------


def _find_legacy_templates() -> str:
    pattern = os.path.expanduser(
        "~/.local/share/uv/tools/moai-adk/lib/python*/site-packages/moai_adk/templates"
    )
    matches = sorted(glob.glob(pattern))
    if not matches:
        raise FileNotFoundError(
            "moai-adk v3 binary not found and legacy templates not found. "
            "Install moai-adk (v3: curl -fsSL https://adk.mo.ai.kr/install.sh | bash) "
            "or `uv tool install moai-adk` for the legacy version."
        )
    return matches[-1]


# Skill destination subdirs (relative to project root) per tool target.
SKILL_TARGET_DIRS = {
    "zcode": os.path.join(".zcode", "skills"),
    "antigravity": os.path.join(".agents", "skills"),
}


def git_init(target: str, report: SetupReport) -> bool:
    """Initialize a git repo in an empty (or non-repo) project folder."""
    proc = _run(["git", "init"], cwd=target)
    if proc.returncode == 0:
        report.log("Initialized git repository (git init).")
        return True
    report.warnings.append(f"git init failed: {(proc.stderr or '').strip()[:200]}")
    return False


def setup_project(
    target: str, categories: set[str], skill_targets: set[str] | None = None
) -> SetupReport:
    skill_targets = skill_targets or {"zcode"}
    unknown = skill_targets - set(SKILL_TARGET_DIRS)
    if unknown:
        raise ValueError(f"Unknown skill targets: {sorted(unknown)}")
    dst_subdirs = [SKILL_TARGET_DIRS[t] for t in sorted(skill_targets)]
    report = SetupReport(target=target)
    if not os.path.isdir(target):
        raise NotADirectoryError(target)
    if not os.path.exists(os.path.join(target, ".git")):
        report.warnings.append("Target is not a git repository root (no .git found).")

    kind, version, binpath = _locate_moai()

    if kind == "v3":
        # Existing v3 projects get the preservation-first template merge
        # (moai update --project, v3.2+); fresh ones get a full init.
        already_v3 = os.path.isfile(
            os.path.join(target, ".moai", "config", "sections", "system.yaml")
        )
        if already_v3:
            report.log("Existing v3 project; running moai update --project ...")
            proc = _run([binpath, "update", "--project", "--yes"], cwd=target)
            if proc.returncode != 0:
                report.log(
                    "update --project failed; falling back to init --force "
                    "(a backup is made)."
                )
                proc = _run([binpath, "init", "--non-interactive", "--force"], cwd=target)
        else:
            report.log(f"Found moai-adk v3 binary ({version}); running moai init ...")
            proc = _run([binpath, "init", "--non-interactive", "--force"], cwd=target)
        out = (proc.stdout + proc.stderr).strip()
        if out:
            report.log(f"moai init:\n{out[-1500:]}")
        if proc.returncode != 0:
            report.warnings.append(f"`moai init` exited with {proc.returncode}")
        src_skills = os.path.join(target, ".claude", "skills")
        src_cmds = os.path.join(target, ".claude", "commands", "moai")
        # Also include user-folder skills deployed by init (~/.claude/skills),
        # since common moai skills live there in v3.
        user_skills = os.path.expanduser("~/.claude/skills")
        if os.path.isdir(src_skills) or os.path.isdir(user_skills):
            src = src_skills if os.path.isdir(src_skills) else user_skills
            if src == user_skills:
                report.log("Project had no skills; using ~/.claude/skills")
            for d in dst_subdirs:
                copy_skills_from(src, target, categories, report, dst_subdir=d)
        else:
            report.warnings.append("No .claude/skills in project after init.")
        for d in dst_subdirs:
            convert_commands_from(src_cmds, target, report, dst_subdir=d)
        refresh_legacy_claude_md(target, binpath, report)
        derive_agents_md(target, report)
    elif kind == "legacy":
        report.log(f"Found legacy moai-adk ({version}); running init ...")
        proc = _run([LEGACY_MOAI_BIN, "init", "-y", "--force"], cwd=target)
        out = (proc.stdout + proc.stderr).strip()
        if out:
            report.log(f"moai-adk init:\n{out[-1500:]}")
        if proc.returncode != 0:
            report.warnings.append(f"`moai-adk init` exited with {proc.returncode}")
        templates = _find_legacy_templates()
        report.log(f"Using legacy templates from {templates}")
        # AGENTS.md from CLAUDE.md template
        src = os.path.join(templates, "CLAUDE.md")
        dst = os.path.join(target, "AGENTS.md")
        if os.path.exists(dst):
            report.warnings.append("AGENTS.md already exists; left untouched.")
        elif os.path.isfile(src):
            with open(src) as f:
                text = f.read()
            note = (
                "<!-- Ported from moai-adk CLAUDE.md template for ZCode. References to "
                "`/moai:*` slash commands map to the `moai-cmd-*` skills in .zcode/skills/. -->\n\n"
            )
            with open(dst, "w") as f:
                f.write(note + text)
            report.log("Created AGENTS.md (from CLAUDE.md template)")
        for d in dst_subdirs:
            copy_skills_from(
                os.path.join(templates, ".claude", "skills"), target, categories, report, dst_subdir=d
            )
            convert_commands_from(
                os.path.join(templates, ".claude", "commands", "moai"), target, report, dst_subdir=d
            )
    else:
        # No moai-adk installed: read-only port from a GitHub clone.
        report.log("No usable moai-adk installation found; porting from GitHub clone (no init).")
        if kind == "v4":
            report.warnings.append(
                f"Only moai-adk v4 (Rust edition, {version}) was found. v4 has no `moai init` "
                "and this setupter does not support it; v3 templates were ported instead."
            )
        report.warnings.append(
            "moai-adk not installed: only skills/commands were ported from the repo; "
            "run `moai init` yourself later for .moai scaffolding."
        )
        clone = ensure_clone(report)
        if clone is None:
            raise RuntimeError("Could not clone moai-adk repo and no local install exists.")
        report.log(f"Using templates from clone at {clone}")
        for d in dst_subdirs:
            copy_skills_from(
                os.path.join(clone, ".claude", "skills"), target, categories, report, dst_subdir=d
            )
            convert_commands_from(
                os.path.join(clone, ".claude", "commands", "moai"), target, report, dst_subdir=d
            )
        if not os.path.exists(os.path.join(target, "AGENTS.md")):
            tmpl = os.path.join(clone, "internal", "template", "templates", "AGENTS.md.tmpl")
            if os.path.isfile(tmpl):
                shutil.copy(tmpl, os.path.join(target, "AGENTS.md"))
                report.log("Copied AGENTS.md template (raw .tmpl; review placeholders)")
        if not os.path.exists(os.path.join(target, ".moai")):
            report.warnings.append(
                ".moai/ scaffolding missing — the ported skills expect it. "
                "Install moai-adk and run `moai init` in this project."
            )

    update_gitignore(target, report)

    if kind == "v3":
        report.log("Running moai doctor ...")
        proc = _run([binpath, "doctor"], cwd=target)
        out = (proc.stdout + proc.stderr).strip()
        if out:
            report.log(f"moai doctor (tail):\n{out[-1800:]}")
    return report


# ---------------------------------------------------------------------------
# Suspend / resume moai in Claude Code (context-pressure relief)
# ---------------------------------------------------------------------------

# Files renamed to <name>.off while suspended so Claude Code's startup scan
# skips them. Hooks/settings/commands stay active (light bypass).
# AGENTS.md is deliberately NOT suspended: ZCode reads it, and keeping it
# costs Claude only ~20k while leaving ZCode's moai support fully intact.
SUSPEND_PATHS = (
    ".claude/rules",
    "CLAUDE.md",
)


def claude_suspended(target: str) -> bool:
    """True if any suspend marker (.off) exists in the project."""
    return any(
        os.path.exists(os.path.join(target, p + ".off")) for p in SUSPEND_PATHS
    )


def claude_running() -> bool:
    """Best-effort check for a running Claude Code process."""
    try:
        proc = subprocess.run(
            ["pgrep", "-fl", "claude"], capture_output=True, text=True, timeout=10
        )
        return proc.returncode == 0
    except Exception:
        return False


def suspend_moai_claude(target: str, report: SetupReport) -> None:
    if claude_suspended(target):
        report.warnings.append("Already suspended; nothing to do.")
        return
    for p in SUSPEND_PATHS:
        src = os.path.join(target, p)
        if os.path.exists(src):
            os.rename(src, src + ".off")
            report.log(f"Renamed {p} -> {p}.off")
    report.log(
        "Suspended. Start a NEW Claude Code session to get the light context; "
        "rename back (Resume button) before doing moai workflow work."
    )


def resume_moai_claude(target: str, report: SetupReport) -> None:
    if not claude_suspended(target):
        report.warnings.append("Not suspended; nothing to do.")
        return
    for p in SUSPEND_PATHS:
        src = os.path.join(target, p)
        off = src + ".off"
        if os.path.exists(off):
            os.rename(off, src)
            report.log(f"Renamed {p}.off -> {p}")
    report.log("Resumed. New Claude Code sessions load the full moai instructions again.")


# ---------------------------------------------------------------------------
# Clean / uninstall (unchanged behavior)
# ---------------------------------------------------------------------------

CLEAN_ITEMS = {
    "skills": ("ZCode skills (.zcode/skills/moai-*)", "safe"),
    "agents_md": ("AGENTS.md (ZCode instructions)", "safe"),
    "gitignore": ("ZCode section in .gitignore", "safe"),
    "claude_dir": (".claude/ (Claude Code commands/hooks/skills)", "claude"),
    "claude_md": ("CLAUDE.md (Claude Code instructions)", "claude"),
    "moai_dir": (".moai/ (specs, config, memory - your SPEC content!)", "claude"),
    "moai_backups": (".moai-backups/ (init backups)", "claude"),
}


def _skill_is_moai(name: str) -> bool:
    return name == "moai" or name.startswith("moai-")


def clean_project(target: str, items: set[str]) -> SetupReport:
    """Remove selected moai-adk artifacts from a project.

    Only moai-prefixed skills are deleted from .zcode/skills/ — any other
    skills you keep there are untouched. The .zcode directory itself is
    removed if it ends up empty.
    """
    report = SetupReport(target=target)
    if not os.path.isdir(target):
        raise NotADirectoryError(target)
    unknown = items - set(CLEAN_ITEMS)
    if unknown:
        raise ValueError(f"Unknown clean items: {sorted(unknown)}")

    if "skills" in items:
        removed = 0
        for root_rel in ((".zcode", "skills"), (".agents", "skills")):
            skills_dir = os.path.join(target, *root_rel)
            if os.path.isdir(skills_dir):
                for name in sorted(os.listdir(skills_dir)):
                    if _skill_is_moai(name):
                        shutil.rmtree(os.path.join(skills_dir, name), ignore_errors=True)
                        removed += 1
                        report.copied_skills.append(name)
                if not os.listdir(skills_dir):
                    os.rmdir(skills_dir)
                    parent = os.path.join(target, root_rel[0])
                    if os.path.isdir(parent) and not os.listdir(parent):
                        os.rmdir(parent)
        report.log(f"Removed {removed} moai-* skills from .zcode/skills/ and .agents/skills/")

    if "agents_md" in items:
        path = os.path.join(target, "AGENTS.md")
        if os.path.isfile(path):
            with open(path) as f:
                head = f.read(400)
            if "moai" in head.lower():
                os.remove(path)
                report.log("Removed AGENTS.md (created by this setupter)")
            else:
                report.warnings.append(
                    "AGENTS.md exists but has no moai-adk marker; left untouched."
                )
        else:
            report.log("AGENTS.md not present; nothing to do.")

    if "gitignore" in items:
        path = os.path.join(target, ".gitignore")
        if os.path.isfile(path):
            with open(path) as f:
                text = f.read()
            if ZCODE_GITIGNORE_BLOCK.strip() in text:
                text = text.replace("\n" + ZCODE_GITIGNORE_BLOCK, "").replace(
                    ZCODE_GITIGNORE_BLOCK, ""
                )
                with open(path, "w") as f:
                    f.write(text)
                report.log("Removed ZCode section from .gitignore")
            else:
                report.log(".gitignore has no matching ZCode section; left untouched.")

    for key in ("claude_dir", "claude_md", "moai_dir", "moai_backups"):
        if key not in items:
            continue
        rel = CLEAN_ITEMS[key][0].split(" ")[0]
        path = os.path.join(target, rel.rstrip("/"))
        if os.path.isdir(path):
            shutil.rmtree(path)
            report.log(f"Removed {rel}")
        elif os.path.isfile(path):
            os.remove(path)
            report.log(f"Removed {rel}")
        else:
            report.log(f"{rel} not present; nothing to do.")

    report.log("Clean complete.")
    return report

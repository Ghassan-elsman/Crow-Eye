"""What an AI agent remembers or is told, and what it runs on its own, as rows
for AI_Agent_Claw.

Every table is created in AI_Agent_Claw.py (a schema reader reads one
file per family); this module only finds files and reads them. It records what
is on disk and nothing more: whether a file or an automation is a concern is
the analyst's call on the desktop (no verdict column, no rule).

What an agent remembers or is told (ai_agent_memory):

  instructions   CLAUDE.md, CLAUDE.local.md (~\\.claude\\, a project root,
                 <windows_root>\\ProgramData\\ClaudeCode\\ for the enterprise),
                 AGENTS.md (Codex), GEMINI.md (Gemini CLI),
                 .github\\copilot-instructions.md and *.instructions.md (GitHub
                 Copilot), .cursorrules and .cursor\\rules\\*.mdc (Cursor),
                 .windsurfrules and .windsurf\\rules (Windsurf), .clinerules
                 (Cline), .roorules and .roo\\rules (Roo Code), .kilocode\\rules
                 (Kilo Code), .agent\\rules (Antigravity)
  memory         Claude Code's auto-memory, ~\\.claude\\projects\\<project>\\
                 memory\\*.md, and its MEMORY.md index (memory_index); the
                 Cline / Roo memory bank, <project>\\memory-bank\\*.md
  subagent, command, skill, output_style, workflow
                 .claude\\agents\\*.md, .claude\\commands\\**\\*.md,
                 .claude\\skills\\*\\SKILL.md, .claude\\output-styles\\*.md,
                 .claude\\workflows\\** and .agent\\workflows\\*.md
  prompt_file    .github\\prompts\\*.prompt.md, ~\\.codex\\prompts\\*.md

What runs on its own (ai_agent_automations): hooks in the settings files, the
Claude Code scheduled tasks (.claude\\scheduled_tasks.json), plugin hooks, CI
workflow files an agent wrote, and - machine-wide - Windows Scheduled Tasks,
Run keys and services whose command starts an AI CLI or a script that does.

Never opened: credential files, session transcripts (*.jsonl, read
separately), plans, locks and JSON stores (they are not instructions).
"""

import datetime
import glob
import hashlib
import json
import os
import re
import sqlite3
import xml.etree.ElementTree as ET
from typing import Dict, List, Optional, Tuple

from utils.time_utils import format_forensic_timestamp

CLAUDE_CODE, CODEX, GEMINI_CLI = "Claude Code", "Codex", "Gemini CLI"
COPILOT, CURSOR, CLINE = "GitHub Copilot", "Cursor", "Cline"
WINDSURF, ROO, KILO, ANTIGRAVITY = "Windsurf", "Roo Code", "Kilo Code", "Antigravity"

# Never opened, whatever folder they turn up in.
CREDENTIAL_NAMES = {".credentials.json", "credentials.json", "auth.json", "oauth_creds.json",
                    ".audit-key"}
# Not instructions and not memory: transcripts are parsed as sessions, the
# rest are stores and locks.
_NOT_MEMORY_EXT = (".jsonl", ".json", ".lock", ".zst", ".sqlite", ".db", ".vscdb", ".pb")
# Read at most this much of one file (an instruction file is a few KB).
MAX_FILE_BYTES = 20 * 1024 * 1024


def mtime_ts(path) -> str:
    try:
        return format_forensic_timestamp(datetime.datetime.fromtimestamp(
            os.path.getmtime(path), tz=datetime.timezone.utc))
    except (OSError, ValueError, OverflowError):
        return ""


def ctime_ts(path) -> str:
    """When the file was created (Windows keeps the creation time in st_ctime)."""
    try:
        st = os.stat(path)
        when = getattr(st, "st_birthtime", None) or st.st_ctime
        return format_forensic_timestamp(datetime.datetime.fromtimestamp(
            when, tz=datetime.timezone.utc))
    except (OSError, ValueError, OverflowError):
        return ""


def epoch_ts(value) -> str:
    try:
        v = float(value)
        if v > 1e11:
            v /= 1000.0
        return format_forensic_timestamp(datetime.datetime.fromtimestamp(v, tz=datetime.timezone.utc))
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def iso_ts(value) -> str:
    """'YYYY-MM-DD HH:MM:SS' from an ISO 8601 text, as written (a task's dates
    carry no zone; they are kept as recorded)."""
    s = str(value or "").strip()
    m = re.match(r"(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})(:\d{2})?", s)
    if not m:
        return ""
    return "%s %s%s" % (m.group(1), m.group(2), m.group(3) or ":00")


def may_open(path) -> bool:
    return os.path.basename(str(path)).lower() not in CREDENTIAL_NAMES


def read_bytes(path) -> Optional[bytes]:
    if not may_open(path):
        return None
    try:
        with open(path, "rb") as f:
            return f.read(MAX_FILE_BYTES)
    except OSError:
        return None


def decode(data: bytes) -> str:
    if data.startswith(b"\xff\xfe") or data.startswith(b"\xfe\xff"):
        return data.decode("utf-16", errors="replace")
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    return data.decode("utf-8", errors="replace")


def sha256_of(path) -> Tuple[str, int]:
    h = hashlib.sha256()
    n = 0
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
                n += len(chunk)
    except OSError:
        return "", 0
    return h.hexdigest(), n


# ---------------------------------------------------------------- markdown
_FENCE = re.compile(r"^\s{0,3}(```|~~~)")
_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")


def frontmatter(text: str) -> Dict[str, str]:
    """`key: value` pairs of a leading --- block (skills, agents, rules)."""
    if not text.startswith("---"):
        return {}
    lines = text.splitlines()
    out = {}
    for line in lines[1:]:
        if line.strip() == "---":
            return out
        m = re.match(r"^([A-Za-z_][\w-]*)\s*:\s*(.*)$", line)
        if m:
            out[m.group(1).lower()] = m.group(2).strip().strip("'\"")
    return {}


def headings(text: str) -> List[str]:
    """The markdown headings' text, in order, outside code fences and the
    frontmatter."""
    out, fenced = [], False
    lines = text.splitlines()
    start = 0
    if text.startswith("---"):
        for i, line in enumerate(lines[1:], 1):
            if line.strip() == "---":
                start = i + 1
                break
    for line in lines[start:]:
        if _FENCE.match(line):
            fenced = not fenced
            continue
        if fenced:
            continue
        m = _HEADING.match(line)
        if m and m.group(2):
            out.append(m.group(2))
    return out


def line_count(text: str) -> int:
    if not text:
        return 0
    return text.count("\n") + (0 if text.endswith("\n") else 1)


# ---------------------------------------------------------------- finding files
def _files(folder, pattern, recursive=False):
    if not os.path.isdir(folder):
        return []
    return sorted(p for p in glob.glob(os.path.join(folder, pattern), recursive=recursive)
                  if os.path.isfile(p))


def _md(folder, recursive=False):
    return _files(folder, os.path.join("**", "*.md") if recursive else "*.md", recursive)


def _one(path):
    return [path] if os.path.isfile(path) else []


def user_files(profile) -> List[Tuple[str, str, str]]:
    """[(agent, kind, path)] in one profile, scope user."""
    claude = os.path.join(profile, ".claude")
    out = []
    for name in ("CLAUDE.md", "CLAUDE.local.md"):
        out += [(CLAUDE_CODE, "instructions", p) for p in _one(os.path.join(claude, name))]
    out += _claude_folder(claude)
    for mem in sorted(glob.glob(os.path.join(claude, "projects", "*", "memory"))):
        for p in _md(mem):
            kind = "memory_index" if os.path.basename(p).lower() == "memory.md" else "memory"
            out.append((CLAUDE_CODE, kind, p))
    codex = os.path.join(profile, ".codex")
    for name in ("AGENTS.md", "AGENTS.override.md"):
        out += [(CODEX, "instructions", p) for p in _one(os.path.join(codex, name))]
    out += [(CODEX, "prompt_file", p) for p in _md(os.path.join(codex, "prompts"))]
    out += [(GEMINI_CLI, "instructions", p) for p in _one(os.path.join(profile, ".gemini", "GEMINI.md"))]
    out += [(GEMINI_CLI, "command", p) for p in _files(os.path.join(profile, ".gemini", "commands"),
                                                        os.path.join("**", "*.toml"), True)]
    vs = os.path.join(profile, "AppData", "Roaming", "Code", "User", "prompts")
    out += [(COPILOT, "instructions", p) for p in _files(vs, "*.instructions.md")]
    out += [(COPILOT, "prompt_file", p) for p in _files(vs, "*.prompt.md")]
    out += [(WINDSURF, "instructions", p) for p in _one(os.path.join(
        profile, ".codeium", "windsurf", "memories", "global_rules.md"))]
    out += [(CLINE, "instructions", p) for p in _md(os.path.join(profile, "Documents", "Cline", "Rules"))]
    out += [(ROO, "instructions", p) for p in _md(os.path.join(profile, ".roo", "rules"))]
    out += [(KILO, "instructions", p) for p in _md(os.path.join(profile, ".kilocode", "rules"))]
    return out


def _claude_folder(claude) -> List[Tuple[str, str, str]]:
    """A .claude folder's agent definitions (user's or a project's)."""
    out = [(CLAUDE_CODE, "subagent", p) for p in _md(os.path.join(claude, "agents"), True)]
    out += [(CLAUDE_CODE, "command", p) for p in _md(os.path.join(claude, "commands"), True)]
    out += [(CLAUDE_CODE, "skill", p) for p in _files(os.path.join(claude, "skills"),
                                                       os.path.join("*", "SKILL.md"))]
    out += [(CLAUDE_CODE, "output_style", p) for p in _md(os.path.join(claude, "output-styles"))]
    out += [(CLAUDE_CODE, "workflow", p) for p in _files(os.path.join(claude, "workflows"),
                                                          os.path.join("**", "*"), True)]
    return out


def project_files(project) -> List[Tuple[str, str, str]]:
    """[(agent, kind, path)] in one project folder, scope project."""
    out = []
    for name in ("CLAUDE.md", "CLAUDE.local.md", os.path.join(".claude", "CLAUDE.md")):
        out += [(CLAUDE_CODE, "instructions", p) for p in _one(os.path.join(project, name))]
    out += _claude_folder(os.path.join(project, ".claude"))
    for name in ("AGENTS.md", "AGENTS.override.md"):
        out += [(CODEX, "instructions", p) for p in _one(os.path.join(project, name))]
    out += [(GEMINI_CLI, "instructions", p) for p in _one(os.path.join(project, "GEMINI.md"))]
    gh = os.path.join(project, ".github")
    out += [(COPILOT, "instructions", p) for p in _one(os.path.join(gh, "copilot-instructions.md"))]
    out += [(COPILOT, "instructions", p) for p in _files(os.path.join(gh, "instructions"),
                                                          "*.instructions.md")]
    out += [(COPILOT, "prompt_file", p) for p in _files(os.path.join(gh, "prompts"), "*.prompt.md")]
    out += [(CURSOR, "instructions", p) for p in _one(os.path.join(project, ".cursorrules"))]
    rules = os.path.join(project, ".cursor", "rules")
    out += [(CURSOR, "instructions", p) for p in _files(rules, os.path.join("**", "*.mdc"), True)
            + _md(rules, True)]
    out += [(WINDSURF, "instructions", p) for p in _one(os.path.join(project, ".windsurfrules"))
            + _md(os.path.join(project, ".windsurf", "rules"))]
    cline = os.path.join(project, ".clinerules")
    out += [(CLINE, "instructions", p) for p in (_one(cline) or _md(cline, True))]
    out += [(CLINE, "memory", p) for p in _md(os.path.join(project, "memory-bank"))]
    out += [(ROO, "instructions", p) for p in _one(os.path.join(project, ".roorules"))
            + _md(os.path.join(project, ".roo", "rules"), True)]
    out += [(KILO, "instructions", p) for p in _md(os.path.join(project, ".kilocode", "rules"), True)]
    out += [(ANTIGRAVITY, "instructions", p) for p in _md(os.path.join(project, ".agent", "rules"))]
    out += [(ANTIGRAVITY, "workflow", p) for p in _md(os.path.join(project, ".agent", "workflows"))]
    return out


# An instruction file the steps name in a subfolder of a project.
_NAMED_FILES = {"claude.md": (CLAUDE_CODE, "instructions"), "claude.local.md": (CLAUDE_CODE, "instructions"),
                "agents.md": (CODEX, "instructions"), "gemini.md": (GEMINI_CLI, "instructions")}


def named_file(path) -> Optional[Tuple[str, str]]:
    return _NAMED_FILES.get(os.path.basename(str(path)).lower())


def enterprise_files(windows_root) -> List[Tuple[str, str, str]]:
    base = os.path.join(windows_root or "", "ProgramData", "ClaudeCode")
    return [(CLAUDE_CODE, "instructions", p) for p in _one(os.path.join(base, "CLAUDE.md"))]


def is_memory_candidate(path) -> bool:
    low = str(path).lower()
    if not may_open(path) or low.endswith(_NOT_MEMORY_EXT):
        return False
    parts = re.split(r"[\\/]", low)
    return "plans" not in parts[-3:-1]


# ---------------------------------------------------------------- AI CLIs
# The command-line programs of the AI agents, by the name they run under.
AI_CLIS = {"claude": CLAUDE_CODE, "codex": CODEX, "gemini": GEMINI_CLI, "copilot": COPILOT,
           "cursor-agent": CURSOR, "aider": "Aider", "opencode": "OpenCode", "qwen": "Qwen Code"}
# Their npm packages, when a runner (npx, node, bunx) starts them; `npm update
# -g @anthropic-ai/claude-code` installs the CLI and runs nothing.
_PACKAGES = (("@anthropic-ai/claude-code", "claude"), ("claude-code\\cli.js", "claude"),
             ("claude-code/cli.js", "claude"), ("@openai/codex", "codex"),
             ("@google/gemini-cli", "gemini"), ("@github/copilot", "copilot"))
# Words that hand the rest of the line to another program.
_WRAPPERS = {"cmd", "/c", "/k", "/s", "/q", "powershell", "pwsh", "-command", "-c", "-noprofile",
             "-nologo", "-noninteractive", "-executionpolicy", "bypass", "unrestricted",
             "-windowstyle", "hidden", "minimized", "start", "call", "&", ".", "start-process",
             "-filepath", "wsl", "bash", "sh", "-lc", "npx", "bunx", "pnpx", "-y", "--yes", "node",
             "exec", "nohup", "conhost", "--headless", "-wait", "wscript", "cscript", "/b", "/min",
             "/max", "/wait"}
_SCRIPT_EXT = (".ps1", ".bat", ".cmd", ".py", ".sh", ".vbs", ".js", ".psm1")
# Programs that run a script named after them: the script is the program.
_INTERPRETERS = {"node", "python", "python3", "pythonw", "py", "deno", "bun", "powershell", "pwsh",
                 "cmd", "wscript", "cscript", "bash", "sh"}
_RUNNABLE = _SCRIPT_EXT + (".mjs", ".cjs", ".ts", ".pyw")
_TOKEN = re.compile(r'"[^"]*"|\'[^\']*\'|[^\s"\']+')
_SEGMENT = re.compile(r"&&|\|\||[;|\n]|(?<![\w\\/])&(?=\s)")


def _stem(token: str) -> str:
    base = re.split(r"[\\/]", token.strip("\"'"))[-1].lower()
    for ext in (".exe", ".cmd", ".bat", ".ps1"):
        if base.endswith(ext):
            return base[:-len(ext)]
    return base


def _package_cli(word: str) -> str:
    """The CLI an npm package name (@anthropic-ai/claude-code, with or without
    @version) or its cli.js in a claude-code folder names; a folder that only
    contains the name (backup-claude-code) is not it."""
    low = word.lower().replace("/", "\\")
    for pkg, cli in _PACKAGES:
        p = pkg.replace("/", "\\")
        if low == p or low.startswith(p + "@") or (
                p.endswith("cli.js") and (low.endswith("\\" + p) or low == p)):
            return cli
    return ""


def ai_cli_of(command) -> str:
    """The AI CLI a command line starts ('' for none). Only a word in the
    program's place counts - after the wrappers that hand the line on (cmd /c
    start "", powershell -Command, npx) - so `claude` as a folder in a backup
    path, or the CLI's package in an npm update, is not a launch. The Claude
    desktop app (AnthropicClaude\\claude.exe, started --startup at logon) is an
    application, not the CLI."""
    for segment in _SEGMENT.split(str(command or "")):
        toks = _TOKEN.findall(segment)
        for i, tok in enumerate(toks):
            word = tok.strip("\"'")
            if not word:                      # start "" <program>: the window title
                continue
            stem = _stem(word)
            cli = stem if stem in AI_CLIS else _package_cli(word)
            if cli:
                rest = [t.strip("\"'").lower() for t in toks[i + 1:]]
                if cli == "claude" and ("anthropicclaude" in word.lower().replace(" ", "")
                                        or "--startup" in rest):
                    return ""
                return cli
            if word.lower() not in _WRAPPERS and stem not in _WRAPPERS \
                    and not word.startswith("-"):
                break
    return ""


def _program_word(text):
    """(the program's word, the text after it) of a command line. The settings
    join a server's command and arguments with spaces, so a program path with
    a space in it (C:\\Program Files\\nodejs\\node.exe) ends at its extension."""
    m = re.match(r"(?i)^\"?(.+?\.(?:exe|cmd|bat|com|ps1|py|js|mjs|sh))\"?(?=\s|$)", text)
    toks = _TOKEN.findall(text)
    if not toks:
        return "", ""
    first = toks[0].strip("\"'")
    if m and ("\\" in first or "/" in first) and not re.search(
            r"(?i)\.(?:exe|cmd|bat|com|ps1|py|js|mjs|sh)$", first):
        return m.group(1), text[m.end():]
    return first, text[len(toks[0]):]


def program_name(command) -> str:
    """The program a command line starts, named as Prefetch names it
    (node for C:\\Program Files\\nodejs\\node.exe ...), '' for none."""
    word, _rest = _program_word(str(command or "").strip())
    return _stem(word) if word else ""


def program_folder(command) -> str:
    """The folder the command's program starts from (C:\\...\\npm for
    C:\\...\\npm\\codex.cmd), or '' for a program found on the PATH (npx, cmd,
    powershell). Metadata: it stays shown where the command line is withheld."""
    text = str(command or "").strip()
    # The settings join a server's command and arguments with spaces, so a
    # path with a space in it (C:\Program Files\...) ends at its extension.
    m = re.match(r"(?i)^\"?(.+?\.(?:exe|cmd|bat|com|ps1|py|js|mjs|sh))\"?(?=\s|$)", text)
    toks = _TOKEN.findall(text)
    if not m and not toks:
        return ""
    first = toks[0].strip("\"'") if toks else ""
    # the extension match only for a first word that is a path cut at a space
    if m and not (("\\" in first or "/" in first) and not re.search(
            r"(?i)\.(?:exe|cmd|bat|com|ps1|py|js|mjs|sh)$", first)):
        m = None
    exe = m.group(1) if m else first
    # An interpreter runs a script: the script's folder is where the program
    # starts from ("C:\Program Files\nodejs\node.exe" C:\...\Temp\mcp\server.js).
    if _stem(exe) in _INTERPRETERS:
        rest = text[m.end():] if m else text[len(toks[0]):]
        for tok in _TOKEN.findall(rest):
            word = tok.strip("\"'")
            if ("\\" in word or "/" in word) and word.lower().endswith(_RUNNABLE):
                return re.split(r"[\\/](?=[^\\/]*$)", word)[0]
    if "\\" not in exe and "/" not in exe:
        return ""
    return re.split(r"[\\/](?=[^\\/]*$)", exe)[0]


def scripts_in(command) -> List[str]:
    """The script files a command line names (C:\\scripts\\x.ps1)."""
    out = []
    for tok in _TOKEN.findall(str(command or "")):
        word = tok.strip("\"'")
        if word.lower().endswith(_SCRIPT_EXT) and ("\\" in word or "/" in word) and word not in out:
            out.append(word)
    return out


def on_root(path, windows_root) -> str:
    """A Windows path read under windows_root (C:\\x -> <windows_root>\\x)."""
    p = str(path or "").strip("\"'")
    p = re.sub(r"(?i)%(windir|systemroot)%", "C:\\\\Windows", p)
    p = re.sub(r"(?i)%(programdata|allusersprofile)%", "C:\\\\ProgramData", p)
    m = re.match(r"^[A-Za-z]:[\\/](.*)$", p)
    if not m or "%" in p:
        return ""
    return os.path.join(windows_root or "", *re.split(r"[\\/]+", m.group(1)))


def script_cli(script_path, windows_root) -> str:
    """The AI CLI a script starts, read under windows_root ('' for none)."""
    local = on_root(script_path, windows_root)
    if not local or not os.path.isfile(local):
        return ""
    data = read_bytes(local)
    if not data:
        return ""
    for line in decode(data[:1024 * 1024]).splitlines():
        line = line.strip()
        if not line or line.startswith(("#", "rem ", "REM ", "::", "'")):
            continue
        cli = ai_cli_of(line)
        if cli:
            return cli
    return ""


# ---------------------------------------------------------------- hooks
def hook_entries(settings) -> List[Tuple[str, str, str]]:
    """[(event, matcher, command)] in a settings document's `hooks`."""
    out = []
    hooks = settings.get("hooks") if isinstance(settings, dict) else None
    if not isinstance(hooks, dict):
        return out
    for event, entries in hooks.items():
        for entry in entries if isinstance(entries, list) else []:
            if not isinstance(entry, dict):
                continue
            matcher = entry.get("matcher")
            for h in entry.get("hooks") or []:
                if isinstance(h, dict) and h.get("command"):
                    out.append((str(event), "" if matcher is None else str(matcher), str(h["command"])))
    return out


def read_json(path):
    data = read_bytes(path)
    if data is None:
        return None
    try:
        return json.loads(decode(data))
    except ValueError:
        return None


def settings_files(profile, projects) -> List[Tuple[str, str]]:
    """[(scope, settings file)] of Claude Code for a profile and its projects."""
    out = []
    claude = os.path.join(profile, ".claude")
    for name in ("settings.json", "settings.local.json"):
        out += [("user", p) for p in _one(os.path.join(claude, name))]
    for proj in projects:
        for name in ("settings.json", "settings.local.json"):
            out += [("project", p) for p in _one(os.path.join(proj, ".claude", name))]
    return out


def plugin_hook_files(profile) -> List[Tuple[str, str]]:
    """[(plugin, hooks.json)] of the Claude Code plugins installed in the profile."""
    ip = os.path.join(profile, ".claude", "plugins", "installed_plugins.json")
    j = read_json(ip) if os.path.isfile(ip) else None
    out = []
    plugins = j.get("plugins") if isinstance(j, dict) and isinstance(j.get("plugins"), dict) else {}
    home = os.path.normcase(os.path.abspath(profile)) + os.sep
    for name, info in plugins.items():
        for entry in (info if isinstance(info, list) else [info]):
            path = entry.get("installPath") if isinstance(entry, dict) else None
            if not path or not os.path.normcase(os.path.abspath(path)).startswith(home):
                continue
            hp = os.path.join(path, "hooks", "hooks.json")
            if os.path.isfile(hp):
                out.append((str(name), hp))
    return out


def scheduled_task_files(profile, projects) -> List[Tuple[str, str]]:
    """[(scope, scheduled_tasks.json)]: Claude Code's durable scheduled tasks."""
    out = [("user", p) for p in _one(os.path.join(profile, ".claude", "scheduled_tasks.json"))]
    for proj in projects:
        out += [("project", p) for p in _one(os.path.join(proj, ".claude", "scheduled_tasks.json"))]
    return out


_ON = re.compile(r"^on\s*:\s*(.*)$")


def workflow_trigger(path) -> str:
    """The events a GitHub Actions workflow file runs on, in its own words."""
    data = read_bytes(path)
    if not data:
        return ""
    lines = decode(data[:200000]).splitlines()
    for i, line in enumerate(lines):
        m = _ON.match(line) or re.match(r"^['\"]on['\"]\s*:\s*(.*)$", line)
        if not m:
            continue
        inline = m.group(1).strip()
        if inline:
            return inline.strip("[]")
        events = []
        for nxt in lines[i + 1:]:
            if nxt and not nxt[0].isspace():
                break
            mm = re.match(r"^\s{1,4}([A-Za-z_]+)\s*:", nxt)
            if mm and len(nxt) - len(nxt.lstrip()) <= 4:
                events.append(mm.group(1))
        return ", ".join(events)
    return ""


# ---------------------------------------------------------------- Windows tasks
_NS = re.compile(r"^\{[^}]*\}")
_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def _tag(el) -> str:
    return _NS.sub("", el.tag)


def _child(el, name):
    for c in list(el) if el is not None else []:
        if _tag(c) == name:
            return c
    return None


def _text(el, *path) -> str:
    for name in path:
        el = _child(el, name)
        if el is None:
            return ""
    return (el.text or "").strip()


def _trigger_words(trig) -> str:
    kind = _tag(trig)
    start = _text(trig, "StartBoundary")
    at = ""
    if start:
        ts = iso_ts(start)
        at = (" at %s from %s" % (ts[11:16], ts[:10])) if ts else ""
    if kind == "CalendarTrigger":
        day = _child(trig, "ScheduleByDay")
        week = _child(trig, "ScheduleByWeek")
        month = _child(trig, "ScheduleByMonth")
        if day is not None:
            n = _text(day, "DaysInterval") or "1"
            words = "daily" if n == "1" else "every %s days" % n
        elif week is not None:
            days = _child(week, "DaysOfWeek")
            names = [_tag(d) for d in list(days)] if days is not None else []
            words = "weekly" + (" on " + ", ".join(d[:3] for d in names if d in _DAYS) if names else "")
        elif month is not None:
            words = "monthly"
        else:
            words = "on a calendar"
        out = words + at
    elif kind == "TimeTrigger":
        ts = iso_ts(start)
        out = "once at %s on %s" % (ts[11:16], ts[:10]) if ts else "once"
    elif kind == "LogonTrigger":
        out = "at logon" + ((" of " + _text(trig, "UserId")) if _text(trig, "UserId") else "")
    elif kind == "BootTrigger":
        out = "at startup"
    elif kind == "IdleTrigger":
        out = "when idle"
    elif kind == "EventTrigger":
        out = "on an event"
    elif kind == "RegistrationTrigger":
        out = "when registered"
    elif kind == "SessionStateChangeTrigger":
        out = "on a session change (%s)" % _text(trig, "StateChange")
    else:
        out = kind
    every = _text(trig, "Repetition", "Interval")
    if every:
        out += ", repeating every %s" % every
    if _text(trig, "Enabled").lower() == "false":
        out += " (trigger disabled)"
    return out


def read_task(path) -> Optional[dict]:
    """One Task Scheduler XML file (UTF-16, no extension), or None."""
    data = read_bytes(path)
    if not data or len(data) > 2 * 1024 * 1024:
        return None
    text = decode(data)
    text = re.sub(r"^<\?xml[^>]*\?>", "", text.lstrip("\ufeff").lstrip())
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return None
    if _tag(root) != "Task":
        return None
    execs = []
    actions = _child(root, "Actions")
    for a in list(actions) if actions is not None else []:
        if _tag(a) == "Exec":
            execs.append((_text(a, "Command"), _text(a, "Arguments")))
    triggers = _child(root, "Triggers")
    trig = "; ".join(_trigger_words(t) for t in list(triggers)) if triggers is not None else ""
    principal = _child(_child(root, "Principals"), "Principal")
    user = _text(principal, "UserId") or _text(principal, "GroupId")
    enabled = _text(root, "Settings", "Enabled").lower() != "false"
    return {"uri": _text(root, "RegistrationInfo", "URI"), "date": _text(root, "RegistrationInfo", "Date"),
            "author": _text(root, "RegistrationInfo", "Author"), "execs": execs, "trigger": trig,
            "user": user, "enabled": enabled}


def task_files(windows_root) -> List[str]:
    base = os.path.join(windows_root or "", "Windows", "System32", "Tasks")
    out = []
    if not os.path.isdir(base):
        return out
    for folder, _dirs, files in os.walk(base):
        for name in files:
            if may_open(name):
                out.append(os.path.join(folder, name))
    return sorted(out)


def task_name(path, windows_root, uri="") -> str:
    """A task's path in the Task Scheduler (\\Folder\\Name)."""
    base = os.path.join(windows_root or "", "Windows", "System32", "Tasks")
    rel = os.path.relpath(path, base)
    return "\\" + rel.replace("/", "\\") if not rel.startswith("..") else (uri or os.path.basename(path))


def run_as_name(account, sid_map, profile_names) -> str:
    """SYSTEM for the local system account, a profile's folder name for a SID
    the ProfileList names, else the account as written."""
    a = str(account or "").strip()
    low = a.lower()
    if low in ("s-1-5-18", "system", "nt authority\\system", "localsystem"):
        return "SYSTEM"
    if low in ("s-1-5-19", "nt authority\\localservice", "local service"):
        return "LOCAL SERVICE"
    if low in ("s-1-5-20", "nt authority\\networkservice", "network service"):
        return "NETWORK SERVICE"
    for folder, sid in (sid_map or {}).items():
        if sid and sid.lower() == low:
            return profile_names.get(folder.lower(), folder)
    return a


def registry_rows(registry_db, table, columns) -> List[dict]:
    """Rows of Regclaw's registry_data.db, read only; [] when absent."""
    if not registry_db or not os.path.isfile(registry_db):
        return []
    try:
        conn = sqlite3.connect("file:%s?mode=ro" % registry_db.replace("\\", "/"), uri=True)
    except sqlite3.Error:
        return []
    try:
        have = {r[1] for r in conn.execute("PRAGMA table_info(%s)" % table)}
        if not have:
            return []
        cols = [c for c in columns if c in have]
        return [dict(zip(cols, r)) for r in conn.execute(
            "SELECT %s FROM %s" % (", ".join(cols), table))]
    except sqlite3.Error:
        return []
    finally:
        conn.close()


def user_in_path(command, profile_names) -> str:
    """The profile whose folder a command's path runs from (C:\\Users\\<name>\\)."""
    m = re.search(r"(?i)\\users\\([^\\\"']+)\\", str(command or ""))
    if m:
        return profile_names.get(m.group(1).lower(), "")
    return ""


# ---------------------------------------------------------------- the live registry
# The Sentinel agent parses each family in a child of its own and shreds the
# registry family's plaintext there, so no registry_data.db is beside
# ai_agents.db when the AI agents family runs: a live parse then reads the
# Run keys, the services and TaskCache from the registry itself.
_RUN = "Software\\Microsoft\\Windows\\CurrentVersion"
_TASKCACHE = "SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\Schedule\\TaskCache"


def _key_time(winreg, key) -> str:
    try:
        from utils.time_utils import filetime_to_datetime
        ft = winreg.QueryInfoKey(key)[2]
        return format_forensic_timestamp(filetime_to_datetime(ft)) if ft else ""
    except Exception:
        return ""


def _values(winreg, root, path):
    """[(name, data)] of one key, and its last write; ([], '') when absent."""
    try:
        key = winreg.OpenKey(root, path)
    except OSError:
        return [], ""
    out, i = [], 0
    try:
        while True:
            try:
                name, data, _typ = winreg.EnumValue(key, i)
            except OSError:
                break
            out.append((name, data))
            i += 1
        return out, _key_time(winreg, key)
    finally:
        winreg.CloseKey(key)


def _subkeys(winreg, root, path):
    try:
        key = winreg.OpenKey(root, path)
    except OSError:
        return []
    out, i = [], 0
    try:
        while True:
            try:
                out.append(winreg.EnumKey(key, i))
            except OSError:
                break
            i += 1
    finally:
        winreg.CloseKey(key)
    return out


def _value(winreg, root, path, name):
    try:
        key = winreg.OpenKey(root, path)
    except OSError:
        return None
    try:
        return winreg.QueryValueEx(key, name)[0]
    except OSError:
        return None
    finally:
        winreg.CloseKey(key)


def live_run_keys(sid_map) -> List[dict]:
    """HKCU and HKLM Run / RunOnce, and each loaded profile's own (HKU\\<SID>),
    shaped like Regclaw's AutoStartPrograms rows plus the SID they belong to."""
    import winreg
    out = []
    roots = [(winreg.HKEY_CURRENT_USER, "HKCU", "", ""), (winreg.HKEY_LOCAL_MACHINE, "HKLM", "", "")]
    for _folder, sid in sorted((sid_map or {}).items()):
        if sid:
            roots.append((winreg.HKEY_USERS, "HKCU", sid + "\\", sid))
    # (key under the hive, its location as Regclaw names it); the 32-bit view
    # (HKLM32, as Regclaw labels WOW6432Node) is HKLM's only
    places = [(_RUN + "\\Run", "Run"), (_RUN + "\\RunOnce", "RunOnce"),
              (_RUN + "\\Policies\\Explorer\\Run", "Policies\\Explorer\\Run")]
    for root, label, prefix, sid in roots:
        for path, sub in places:
            values, written = _values(winreg, root, prefix + path)
            for name, data in values:
                out.append({"location": "%s %s" % (label, sub), "program_name": str(name or ""),
                            "command": str(data or ""), "last_written": written, "sid": sid})
    wow = "SOFTWARE\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion"
    for sub in ("Run", "RunOnce"):
        values, written = _values(winreg, winreg.HKEY_LOCAL_MACHINE, wow + "\\" + sub)
        for name, data in values:
            out.append({"location": "HKLM32 %s" % sub, "program_name": str(name or ""),
                        "command": str(data or ""), "last_written": written, "sid": ""})
    return out


def live_services() -> List[dict]:
    """Every service's ImagePath, ObjectName (the account) and Start type."""
    import winreg
    base = "SYSTEM\\CurrentControlSet\\Services"
    out = []
    for name in _subkeys(winreg, winreg.HKEY_LOCAL_MACHINE, base):
        path = base + "\\" + name
        image = _value(winreg, winreg.HKEY_LOCAL_MACHINE, path, "ImagePath")
        if not image:
            continue
        out.append({"service_name": name, "image_path": str(image),
                    "object_name": str(_value(winreg, winreg.HKEY_LOCAL_MACHINE, path, "ObjectName") or ""),
                    "start_type": _value(winreg, winreg.HKEY_LOCAL_MACHINE, path, "Start")})
    return out


def _dynamic_last_run(blob) -> str:
    """TaskCache\\Tasks\\{id}\\DynamicInfo: the last run's FILETIME at 12."""
    try:
        if isinstance(blob, (bytes, bytearray)) and len(blob) >= 20:
            ft = int.from_bytes(bytes(blob[12:20]), "little")
            if ft:
                from utils.time_utils import filetime_to_datetime
                return format_forensic_timestamp(filetime_to_datetime(ft))
    except Exception:
        pass
    return ""


def live_taskcache() -> Dict[str, dict]:
    """{lower-case task path: {task_path, task_guid, last_run}} from TaskCache
    Tree (the task's path and Id) and Tasks\\{Id}."""
    import winreg
    out = {}
    stack = [""]
    while stack:
        rel = stack.pop()
        path = _TASKCACHE + "\\Tree" + (("\\" + rel) if rel else "")
        for sub in _subkeys(winreg, winreg.HKEY_LOCAL_MACHINE, path):
            child = (rel + "\\" + sub) if rel else sub
            guid = _value(winreg, winreg.HKEY_LOCAL_MACHINE, path + "\\" + sub, "Id")
            if guid:
                task = _TASKCACHE + "\\Tasks\\" + str(guid)
                name = "\\" + child
                out[name.lower()] = {
                    "task_path": name, "task_guid": str(guid), "command": "", "arguments": "",
                    "last_run": _dynamic_last_run(_value(winreg, winreg.HKEY_LOCAL_MACHINE, task,
                                                         "DynamicInfo"))}
            if len(stack) < 10000:
                stack.append(child)
    return out

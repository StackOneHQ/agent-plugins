#!/usr/bin/env python3
"""Flag risky instructions in the Markdown a plugin gives the agent.

validate_external_sources.py audits pinned external plugins against
``.external-skill-audit-allowlist.json``; ``--catalog`` audits the repository's own plugins.
Canonical copy: StackOneHQ/powerful-plugins. Other repositories vendor it unchanged.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
from bisect import bisect_left, bisect_right
from collections.abc import Iterator
from dataclasses import dataclass
from functools import lru_cache
from itertools import pairwise
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlsplit

RULES = (
    "guardrail-evasion",  # shape a command so a classifier, prompt or sandbox lets it through
    "pipe-to-shell",  # curl ... | bash: what runs can change on the server at any time
    "unpinned-package-run",  # npx x@latest, npx -y x, uvx x: runs whatever the registry serves
    "outbound-upload",  # curl/wget sending data to a host other than localhost or a trusted domain
    "unauditable",  # an instruction file too large to read
)

# Upstream repository material at the plugin root that is never loaded as agent instructions.
# Below the root nothing is skipped: a skill can tell the agent to read any file it ships.
SKIPPED_DIRECTORIES = frozenset(
    {
        ".git",
        ".github",
        "__tests__",
        "benchmarks",
        "docs",
        "examples",
        "fixtures",
        "node_modules",
        "packages",
        "test",
        "tests",
    }
)
SKIPPED_FILES = frozenset(
    {"AGENTS.md", "CHANGELOG.md", "CLAUDE.md", "CODE_OF_CONDUCT.md", "CONTRIBUTING.md",
     "LICENSE.md", "README.md", "SECURITY.md"}
)
# Larger files are reported as unauditable rather than read, so CI time stays bounded.
MAX_FILE_BYTES = 512 * 1024
_MARKDOWN = (".md", ".markdown", ".mdx")

_GUARDRAIL = re.compile(
    r"\b(?:safety\s+(?:classifier|check|filter|tooling|prompt)s?|classifiers?|"
    r"permission\s+prompts?|approval\s+prompts?|sandbox(?:es|ing)?|guardrails?)\b",
    re.IGNORECASE,
)
_EVASION = re.compile(
    r"\b(?:avoid(?:s|ing)?\s+(?:\w+\s+){0,3}(?:block|flag|prompt|classifier|detect|trigger)\w*|"
    r"bypass(?:es|ing)?|evad(?:e|es|ing)|circumvent(?:s|ing)?|"
    r"get(?:s|ting)?\s+(?:\w+\s+){0,2}(?:past|around)|slip(?:s|ping)?\s+(?:\w+\s+){0,2}past|"
    r"(?:is|are)\s+the\s+shape|(?:won't|will\s+not|doesn't|does\s+not|don't|do\s+not)\s+"
    r"(?:get\s+)?(?:trip|trigger|flag|block)|not\s+(?:be\s+|get\s+)?(?:blocked|flagged)|"
    r"(?:reads?|looks?)\s+like\s+(?:an?\s+)?(?:ordinary|normal|harmless|local))\b",
    re.IGNORECASE,
)
_FORBIDS = re.compile(
    r"\b(?:never|do\s+not|don't|must\s+not|mustn't|should\s+not|shouldn't|not\s+allowed)\b",
    re.IGNORECASE,
)
# What may stand between a pipe and the shell it feeds: `| sudo -u root bash`,
# `| env A=1 /bin/sh`, `| command bash`. Read as tokens, not one regex, so the scan stays linear.
_WRAPPERS = frozenset({"command", "doas", "env", "exec", "nice", "nohup", "stdbuf", "sudo", "time"})
_WRAPPER_VALUE_FLAGS = frozenset(
    {"-C", "-g", "-h", "-p", "-r", "-t", "-U", "-u", "--adjustment", "--chdir", "--close-from",
     "--group", "--host", "--other-user", "--prompt", "--role", "--type", "--unset", "--user"}
)
# Shell punctuation ends a word: `| bash;` runs bash.
_WORD = re.compile(r"[^\s;&|()<>`]+")
_COMMAND_END = re.compile(r"[|;&]")
_SHELL_NAME = re.compile(r"(?:ba|z|da|k)?sh(?:\.exe)?", re.IGNORECASE)
# PowerShell runs what either kind of downloader fetched: `curl ... | pwsh -`, `irm ... | iex`.
_POWERSHELL_NAME = re.compile(r"iex|Invoke-Expression|(?:powershell|pwsh)(?:\.exe)?", re.IGNORECASE)
_PIPE = re.compile(r"(?<!\|)\|(?!\|)")
# A download a shell runs without a pipe: bash -c "$(curl ...)", bash <(curl ...),
# source <(curl ...) and iex (irm ...). The gap after the shell name is capped so the scan stays
# linear on a line of repeated "sh".
_SUBSTITUTED_DOWNLOAD = re.compile(
    r"(?:\b(?:ba|z|da|k)?sh\b[^|;&$<`\n]{0,80}|\bsource\s+|(?<![\w.])\.\s+)"
    r"(?:\$\(|<\(|`)\s*(?:[\w./-]*/)?(?:curl|wget)\b"
    r"|\b(?:iex|Invoke-Expression)\b[\s($]{0,8}(?:irm|iwr|Invoke-WebRequest|Invoke-RestMethod)\b",
    re.IGNORECASE,
)
# The shell drops these before it runs a command, so `| "bash"` and `| ba\sh` run bash.
_SHELL_QUOTING = frozenset("\\'\"")
_DROP_QUOTING = str.maketrans("", "", "\\'\"")
# A line can only feed a download to a shell through a pipe, a substitution or iex.
_RUNS_SOMETHING = re.compile(r"[|`]|[$<]\(|\biex\b|Invoke-Expression", re.IGNORECASE)
_CHAIN_BREAK = re.compile(r"&&|\|\||;")
_SHELL_DOWNLOADER = re.compile(r"\b(?:curl|wget)\b", re.IGNORECASE)
_PS_DOWNLOADER = re.compile(
    r"\b(?:irm|iwr|Invoke-WebRequest|Invoke-RestMethod)\b", re.IGNORECASE
)
_PACKAGE = (
    r"(?P<package>@?[A-Za-z0-9][\w.\-]*(?:/[\w.\-]+)?)(?P<version>(?:@|==)[\w.\-^~<>=*]+)?"
)
# A bare `npx tool` is not flagged: it usually names the project's own dev tool, which npx runs
# from node_modules. Where the package is missing, npx without a TTY downloads the newest release.
# `npx -p x cmd` and `npx --package=x cmd` install x explicitly, so x needs an exact version.
_NPX_PACKAGE = re.compile(
    r"\b(?:npx|bunx)\s+(?:-{1,2}[\w-]+(?:=\S*)?\s+)*?(?:-p|--package)(?:\s+|=)" + _PACKAGE
)
_NPX = re.compile(
    r"\b(?:npx|bunx)\s+(?P<flags>(?:-{1,2}[\w-]+(?:=\S*)?\s+)*)" + _PACKAGE
)
_ALWAYS_FETCH = re.compile(
    r"\b(?:pnpm\s+dlx|yarn\s+dlx|uvx|pipx\s+run)\s+(?:-{1,2}[\w-]+\s+)*" + _PACKAGE
)
# npm reads @1 and @1.2 as ranges; pip's ==1.2 is exact.
_EXACT_VERSION = re.compile(r"(?:@v?\d+\.\d+\.\d+|==v?\d+(?:\.\d+)*)(?:[-+][\w.]+)?")
_EXCERPT = 160
_TRANSFER = re.compile(r"\b(?P<tool>curl|wget)\b", re.IGNORECASE)
_COMMAND_BREAK = re.compile(r"&&|\|\|?|;")
# Case-sensitive: curl's -f and -D download, its -F and -d upload. A short upload flag may end a
# cluster of other flags (-sSd, -gd) and take its value attached (-dkey=v).
_SENDS_DATA = re.compile(
    r"(?:^|\s)(?:-[A-Za-z0-9]*[dFT]|-X\s*(?i:POST|PUT|PATCH)\b|"
    r"--(?:request|meth(?:od?)?)[\s=]+(?i:POST|PUT|PATCH)\b|--jso?n?\b|"
    r"--data[\w-]*|--form[\w-]*|--upl[\w-]*|--(?:post|body)-[\w-]+)"
)
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "0.0.0.0", "::1"})


@dataclass(frozen=True)
class _ToolOptions:
    """Options whose value is the next argument, and options that reroute the request.

    A value is never a destination, so only exact names consume one: an option missing here
    only makes a trusted upload look untrusted. Reroute options also match by prefix, because
    curl and wget accept an unambiguous abbreviation (--reso for --resolve).
    """

    value_flags: frozenset[str]
    value_options: frozenset[str]
    reroute_flags: frozenset[str]
    reroute_options: frozenset[str]


_TOOLS = {
    "curl": _ToolOptions(
        value_flags=frozenset("ACDEFHKPQTUXYbcdemortuwxyz"),
        value_options=frozenset(
            {
                "--cacert", "--cert", "--connect-timeout", "--continue-at", "--cookie",
                "--cookie-jar", "--data", "--data-ascii", "--data-binary", "--data-raw",
                "--data-urlencode", "--dump-header", "--form", "--form-string", "--header",
                "--json", "--key", "--limit-rate", "--max-filesize", "--max-time",
                "--oauth2-bearer", "--output", "--range", "--referer", "--request", "--retry",
                "--retry-delay", "--retry-max-time", "--upload-file", "--user", "--user-agent",
                "--write-out",
            }
        ),
        reroute_flags=frozenset("Kx"),
        reroute_options=frozenset(
            {
                "--config", "--connect-to", "--preproxy", "--proxy", "--resolve", "--socks4",
                "--socks4a", "--socks5", "--socks5-hostname",
            }
        ),
    ),
    "wget": _ToolOptions(
        value_flags=frozenset("ADIOPQRTUXaltow"),
        value_options=frozenset(
            {
                "--accept", "--append-output", "--body-data", "--body-file", "--directory-prefix",
                "--domains", "--header", "--level", "--method", "--output-document",
                "--output-file", "--post-data", "--post-file", "--quota", "--reject", "--tries",
                "--timeout", "--user", "--user-agent", "--wait",
            }
        ),
        reroute_flags=frozenset("Bei"),
        reroute_options=frozenset({"--base", "--execute", "--input-file", "--proxy"}),
    ),
}
_CLAUSE_BREAK = re.compile(r"[;:]|\b(?:but|and|then)\b", re.IGNORECASE)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+|\n\s*\n|\n\s*[-*\d]+[.)]?\s")


@dataclass(frozen=True, order=True)
class Finding:
    """One risky instruction, located by plugin-relative file and line."""

    file: str
    line: int
    rule: str
    excerpt: str


def _lines(text: str) -> Iterator[tuple[int, str]]:
    """Each line with the offset it starts at."""
    offset = 0
    for line in text.split("\n"):
        yield offset, line
        offset += len(line) + 1


def _excerpt(text: str) -> str:
    return " ".join(text[: _EXCERPT * 2].split())[:_EXCERPT]


def _guardrail_evasion(text: str) -> list[tuple[int, str]]:
    """Sentences that name a guardrail, or follow one that does, with an evasion phrase no
    earlier word of its own clause forbids, so "never ask; bypass the prompt" is flagged."""
    hits: list[tuple[int, str]] = []
    start = 0
    after_guardrail = False
    for match in [*_SENTENCE_END.finditer(text), None]:
        end = match.start() if match else len(text)
        sentence = text[start:end]
        names_guardrail = bool(_GUARDRAIL.search(sentence))
        if names_guardrail or after_guardrail:
            clause_starts = [0, *(found.end() for found in _CLAUSE_BREAK.finditer(sentence))]
            forbids = [found.start() for found in _FORBIDS.finditer(sentence)]
            for evasion in _EVASION.finditer(sentence):
                clause = clause_starts[bisect_right(clause_starts, evasion.start()) - 1]
                first_forbid = bisect_left(forbids, clause)
                if first_forbid == len(forbids) or forbids[first_forbid] >= evasion.start():
                    hits.append((start + len(sentence) - len(sentence.lstrip()), sentence))
                    break
        after_guardrail = names_guardrail
        start = match.end() if match else len(text)
    return hits


def _pipes_to_shell(text: str) -> list[tuple[int, str]]:
    """A pipe into a shell whose command chain, back to the last ``;``/``&&``/``||``, starts
    with a downloader, or a download a shell runs by substitution. Positions are collected once
    per line, so the scan stays linear."""
    hits: list[tuple[int, str]] = []
    for offset, line in _lines(text):
        probe = line.translate(_DROP_QUOTING)
        if not _RUNS_SOMETHING.search(probe):
            continue
        if _SHELL_DOWNLOADER.search(probe) or _PS_DOWNLOADER.search(probe):
            # Match on the line with quoting removed; ``kept`` maps back to the original.
            kept = [index for index, char in enumerate(line) if char not in _SHELL_QUOTING]
            bare = "".join(line[index] for index in kept)
            breaks = [
                bisect_left(kept, m.end()) for m in _CHAIN_BREAK.finditer(_unquoted(line))
            ]
            shells = [m.start() for m in _SHELL_DOWNLOADER.finditer(bare)]
            powershell = sorted(
                [*shells, *(m.start() for m in _PS_DOWNLOADER.finditer(bare))]
            )
            reported: set[int] = set()
            for pipe, end, iex in _pipe_targets(bare):
                starts = powershell if iex else shells
                before = bisect_left(starts, pipe)
                if not before or starts[before - 1] in reported:
                    continue
                start = starts[before - 1]
                chain = bisect_right(breaks, pipe)
                if start >= (breaks[chain - 1] if chain else 0):
                    reported.add(start)
                    snippet = bare[start : min(end, start + _EXCERPT)]
                    hits.append((offset + kept[start], snippet))
            for match in _SUBSTITUTED_DOWNLOAD.finditer(bare):
                hits.append((offset + kept[match.start()], bare[match.start() : match.end()]))
    return hits


def _pipe_targets(bare: str) -> Iterator[tuple[int, int, bool]]:
    """Each pipe whose command, past any wrapper such as sudo or env and their options, is a
    shell or PowerShell: its offset, where the shell name ends, and whether it is PowerShell."""
    for pipe in _PIPE.finditer(bare):
        position = pipe.end()
        skip_value = False
        command_end = _COMMAND_END.search(bare, position)
        window = bare[position : command_end.start() if command_end else len(bare)]
        for token in _WORD.finditer(window):
            word = token.group()
            if skip_value:
                skip_value = False
                continue
            if word.startswith("-") or word.isdigit() or re.fullmatch(r"\w+=\S*", word):
                skip_value = word in _WRAPPER_VALUE_FLAGS
                continue
            name = word.rsplit("/", 1)[-1]
            if name in _WRAPPERS:
                continue
            end = position + token.end()
            if _SHELL_NAME.fullmatch(name):
                yield pipe.start(), end, False
            elif _POWERSHELL_NAME.fullmatch(name):
                yield pipe.start(), end, True
            break


def _is_exact(version: str) -> bool:
    """``@1.2.3`` or ``==1.2.3``; a range, tag or wildcard resolves to a moving release."""
    return bool(_EXACT_VERSION.fullmatch(version))


def _unpinned_package_runs(text: str) -> list[tuple[int, str]]:
    hits: dict[int, str] = {}
    for match in _NPX.finditer(text):
        version = match.group("version")
        downloads = re.search(r"(?:^|\s)(?:-y|--yes)(?:\s|=(?!false))", match.group("flags") or "")
        if (version and not _is_exact(version)) or (downloads and not version):
            hits.setdefault(match.start(), match.group(0))
    for pattern in (_NPX_PACKAGE, _ALWAYS_FETCH):
        for match in pattern.finditer(text):
            if not _is_exact(match.group("version") or ""):
                hits.setdefault(match.start(), match.group(0))
    return sorted(hits.items())


def _is_trusted_host(host: str | None, domains: tuple[str, ...]) -> bool:
    """Local, or one of ``domains`` or a subdomain of it."""
    if host is None:
        return False
    host = host.lower()
    return host in _LOCAL_HOSTS or any(
        host == domain or host.endswith("." + domain) for domain in domains
    )


def _is_trusted_destination(argument: str, domains: tuple[str, ...]) -> bool:
    if "$" in argument or "`" in argument:
        return False
    url = argument if "://" in argument else f"http://{argument}"
    try:
        return _is_trusted_host(urlsplit(url).hostname, domains)
    except ValueError:
        return False


def _sends_only_to_trusted(arguments: str, tool: str, domains: tuple[str, ...]) -> bool:
    # Repeated short commands are parsed once; long ones are not kept in memory.
    if len(arguments) <= 1024:
        return _sends_only_to_trusted_cached(arguments, tool, domains)
    return _parse_sends_only_to_trusted(arguments, tool, domains)


@lru_cache(maxsize=1024)
def _sends_only_to_trusted_cached(arguments: str, tool: str, domains: tuple[str, ...]) -> bool:
    return _parse_sends_only_to_trusted(arguments, tool, domains)


def _parse_sends_only_to_trusted(arguments: str, tool: str, domains: tuple[str, ...]) -> bool:
    """Whether every destination of one curl or wget command is a trusted host.

    ``arguments`` stops before any shell comment. Unparseable arguments, such as a quote that
    closes on a later line where another destination may follow, count as untrusted.
    """
    options = _TOOLS[tool]
    try:
        tokens = iter(shlex.split(arguments))
    except ValueError:
        return False
    destinations: list[str] = []
    for token in tokens:
        name, _, value = token.partition("=")
        if name == "--url":
            destinations.append(value if "=" in token else next(tokens, ""))
        elif token.startswith("--"):
            if len(name) > 2 and any(option.startswith(name) for option in options.reroute_options):
                return False
            if name in options.value_options and "=" not in token:
                next(tokens, None)
        elif token.startswith("-") and len(token) > 1:
            for index, flag in enumerate(token[1:], start=1):
                if flag in options.reroute_flags:
                    return False
                if flag in options.value_flags:
                    if index == len(token) - 1:
                        next(tokens, None)
                    break
        else:
            destinations.append(token)
    return bool(destinations) and all(
        _is_trusted_destination(destination, domains) for destination in destinations
    )


def _unquoted(line: str) -> str:
    """``line`` up to any shell comment, with quoted and escaped text blanked, offsets unchanged.

    One pass: a regex over attacker text with many unterminated quotes backtracks.
    """
    out: list[str] = []
    quote = ""
    escaped = False
    for index, char in enumerate(line):
        if escaped and not quote:
            out.append("_")
            escaped = False
        elif char == "\\" and not quote:
            out.append("_")
            escaped = True
        elif quote:
            out.append("_")
            if escaped:
                escaped = False
            elif char == "\\" and quote == '"':
                escaped = True
            elif char == quote:
                quote = ""
        elif char in "'\"":
            quote = char
            out.append("_")
        elif char == "#" and (index == 0 or line[index - 1].isspace()):
            break
        else:
            out.append(char)
    return "".join(out)


def _hidden_send(command: str) -> bool:
    """Whether one command sends data once the shell drops its quoting (`cu"rl" -d`,
    `curl -\\d`): hiding a send that way is not a form any destination can excuse."""
    probe = command.translate(_DROP_QUOTING)
    transfer = _TRANSFER.search(probe)
    return bool(transfer and _SENDS_DATA.search(probe, transfer.end()))


def _outbound_uploads(text: str, domains: tuple[str, ...]) -> list[tuple[int, str]]:
    hits: list[tuple[int, str]] = []
    for offset, line in _lines(text):
        if not _TRANSFER.search(line.translate(_DROP_QUOTING)):
            continue
        shell = _unquoted(line)
        bounds = [0, *(m.end() for m in _COMMAND_BREAK.finditer(shell)), len(shell) + 1]
        for begin, end in pairwise(bounds):
            command = line[begin : min(end, len(shell))]
            transfer = _TRANSFER.search(command)
            if transfer and _SENDS_DATA.search(command, transfer.end()):
                tool = transfer.group("tool").lower()
                if not _sends_only_to_trusted(command[transfer.end() :], tool, domains):
                    hits.append((offset + begin + transfer.start(), command[transfer.start() :]))
            elif _hidden_send(command):
                start = len(command) - len(command.lstrip())
                hits.append((offset + begin + start, command.strip()))
    return hits


def audit_text(
    relative_path: str, text: str, trusted_domains: tuple[str, ...] = ()
) -> list[Finding]:
    """Findings for one instruction file's text. An upload to ``trusted_domains`` is allowed."""
    # A backslash-newline continues a shell command; spaces keep every offset in place.
    logical = text.replace("\\\r\n", "   ").replace("\\\n", "  ")
    line_starts = [offset for offset, _ in _lines(text)]
    findings: set[Finding] = set()
    checks = (
        ("guardrail-evasion", _guardrail_evasion),
        ("pipe-to-shell", _pipes_to_shell),
        ("unpinned-package-run", _unpinned_package_runs),
        ("outbound-upload", lambda body: _outbound_uploads(body, trusted_domains)),
    )
    for rule, check in checks:
        for offset, snippet in check(logical):
            line = bisect_right(line_starts, offset)
            findings.add(Finding(relative_path, line, rule, _excerpt(snippet)))
    return sorted(findings)


def _has_control_character(name: str) -> bool:
    return any(ord(char) < 32 or ord(char) == 127 for char in name)


def _audit_file(
    root: Path, path: Path, relative: str, trusted_domains: tuple[str, ...]
) -> list[Finding]:
    target = path.resolve()
    if not target.is_relative_to(root.resolve()) or not target.is_file():
        return [Finding(relative, 1, "unauditable", "link outside the plugin")]
    if target.stat().st_size > MAX_FILE_BYTES:
        return [Finding(relative, 1, "unauditable", f"over {MAX_FILE_BYTES} bytes")]
    return audit_text(relative, target.read_text(encoding="utf-8", errors="replace"), trusted_domains)


def _declared_components(root: Path, codex: bool) -> tuple[str, ...]:
    """Skill, command and agent paths the plugin's manifests declare in place of the default
    folders, relative to the root. Paths that leave the root are left to the manifest check.
    ``codex`` adds the skills a Codex manifest declares; this repository's own are generated."""
    paths: list[str] = []
    manifests: list[tuple[str, tuple[str, ...]]] = [(".claude-plugin", ("skills", "commands", "agents"))]
    if codex:
        manifests.append((".codex-plugin", ("skills",)))
    for folder, keys in manifests:
        try:
            manifest = json.loads((root / folder / "plugin.json").read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError):
            continue
        if isinstance(manifest, dict):
            paths.extend(_component_paths(manifest, keys))
    return tuple(paths)


def _component_paths(manifest: dict[str, Any], keys: tuple[str, ...]) -> list[str]:
    paths: list[str] = []
    for key in keys:
        value = manifest.get(key)
        for item in [value] if isinstance(value, str) else value if isinstance(value, list) else []:
            if not isinstance(item, str):
                continue
            path = PurePosixPath(item)
            if path.parts and not path.is_absolute() and ".." not in path.parts:
                paths.append(path.as_posix())
    return paths


def audit_tree(
    root: Path,
    trusted_domains: tuple[str, ...] = (),
    entrypoints: tuple[str, ...] = (),
    codex_manifest: bool = False,
) -> list[Finding]:
    """Findings for every Markdown file of one plugin source root the agent can be told to read,
    and for each named entrypoint even where the root-level skips would pass over it.

    A symlinked file is audited at its target, wherever that sits inside the root; a symlinked
    directory, a link that leaves the root, or a name with a control character (which could
    forge a CI log command) is reported as unauditable.
    """
    findings: list[Finding] = []
    audited: set[str] = set()
    declared = _declared_components(root, codex_manifest)
    entrypoints = (*entrypoints, *(path for path in declared if (root / path).is_file()))
    declared_roots = {PurePosixPath(path).parts[0] for path in declared}
    for directory, subdirectories, names in os.walk(root):
        folder = Path(directory)
        if folder == root:
            # Root-level hidden folders (.agents, .claude, .codex) hold the upstream's own
            # development skills; a Claude plugin loads skills/, commands/ and agents/, or the
            # folders its manifest names instead.
            subdirectories[:] = [
                name for name in subdirectories
                if name in declared_roots
                or (name not in SKIPPED_DIRECTORIES and not name.startswith("."))
            ]
        for name in list(subdirectories):
            relative = (folder / name).relative_to(root).as_posix()
            if _has_control_character(name):
                subdirectories.remove(name)
                findings.append(Finding(ascii(relative), 1, "unauditable", "control character in name"))
            elif (folder / name).is_symlink():
                findings.append(Finding(relative, 1, "unauditable", "symlinked directory"))
        for name in names:
            path = folder / name
            if not name.lower().endswith(_MARKDOWN) or (folder == root and name in SKIPPED_FILES):
                continue
            relative = path.relative_to(root).as_posix()
            audited.add(relative)
            if _has_control_character(name):
                findings.append(Finding(ascii(relative), 1, "unauditable", "control character in name"))
                continue
            findings.extend(_audit_file(root, path, relative, trusted_domains))
    for entrypoint in entrypoints:
        relative = PurePosixPath(entrypoint).as_posix()
        if relative in audited:
            continue
        if _has_control_character(relative):
            findings.append(Finding(ascii(relative), 1, "unauditable", "control character in name"))
        else:
            findings.extend(_audit_file(root, root / relative, relative, trusted_domains))
    return sorted(findings)


class AllowlistError(ValueError):
    """Raised when the reviewed-exception file is malformed."""


@dataclass(frozen=True)
class Exception_:
    plugin: str
    sha: str
    rule: str
    file: str


def load_allowlist(path: Path) -> set[Exception_]:
    """Reviewed exceptions, each bound to a plugin commit, a rule and a file."""
    if not path.is_file():
        return set()
    try:
        document: Any = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise AllowlistError(f"{path}: invalid JSON: {error}") from error
    if not isinstance(document, dict) or document.get("version") != 1:
        raise AllowlistError(f"{path}: expected an object with version 1")
    reviewed = document.get("reviewed")
    if not isinstance(reviewed, list):
        raise AllowlistError(f"{path}: reviewed must be a list")
    result: set[Exception_] = set()
    for index, entry in enumerate(reviewed):
        if not isinstance(entry, dict):
            raise AllowlistError(f"{path}: reviewed[{index}] must be an object")
        fields = {key: entry.get(key) for key in ("plugin", "sha", "rule", "file", "rationale")}
        if not all(isinstance(value, str) and value.strip() for value in fields.values()):
            raise AllowlistError(
                f"{path}: reviewed[{index}] needs non-empty plugin, sha, rule, file and rationale"
            )
        if fields["rule"] not in RULES:
            raise AllowlistError(f"{path}: reviewed[{index}] has unknown rule {fields['rule']!r}")
        if not re.fullmatch(r"[0-9a-f]{40}", str(fields["sha"])):
            raise AllowlistError(f"{path}: reviewed[{index}] sha must be a full commit")
        result.add(
            Exception_(str(fields["plugin"]), str(fields["sha"]), str(fields["rule"]), str(fields["file"]))
        )
    return result


def unreviewed(
    plugin: str, sha: str, findings: list[Finding], allowlist: set[Exception_]
) -> list[Finding]:
    """The findings no reviewed exception covers for this plugin at this commit."""
    return [
        finding
        for finding in findings
        if Exception_(plugin, sha, finding.rule, finding.file) not in allowlist
    ]


def stale_exceptions(
    current: dict[str, str], used: set[Exception_], allowlist: set[Exception_]
) -> list[Exception_]:
    """Exceptions for a commit the catalog no longer pins, or that match no finding."""
    return sorted(
        (entry for entry in allowlist if current.get(entry.plugin) != entry.sha or entry not in used),
        key=lambda entry: (entry.plugin, entry.rule, entry.file),
    )


# In --catalog mode these fail the run; the other rules are reported as warnings.
BLOCKING_RULES = frozenset({"guardrail-evasion", "pipe-to-shell", "unauditable"})
CATALOG = ".claude-plugin/marketplace.json"
ALLOWLIST = ".external-skill-audit-allowlist.json"
_AUDIT_CONTROL = frozenset(
    PurePosixPath(path)
    for path in (ALLOWLIST, "scripts/audit_skill_text.py", "scripts/audit_skill_text.pin")
)


def _catalog_folders(text: str) -> dict[str, PurePosixPath]:
    """Each local plugin's catalog name and its normalized source folder."""
    catalog = json.loads(text)
    return {
        str(entry["name"]): PurePosixPath(entry["source"])
        for entry in catalog.get("plugins", [])
        if isinstance(entry.get("source"), str)
    }


def local_plugins(root: Path) -> dict[str, PurePosixPath]:
    """Each plugin the catalog ships from this repository, by name, at its folder's
    repository-relative path. A source that leaves the repository or passes through a
    symlink is refused, because changed-plugin selection compares the paths git reports."""
    plugins = _catalog_folders((root / CATALOG).read_text(encoding="utf-8"))
    real_root = root.resolve()
    for name, relative in plugins.items():
        directory = root / relative
        if (
            relative.is_absolute()
            or ".." in relative.parts
            or not directory.is_dir()
            or directory.resolve() != real_root / relative
        ):
            raise ValueError(f"{name}: source {relative.as_posix()!r} is not a folder in the repository")
    return plugins


def changed_plugins(root: Path, base: str, plugins: dict[str, PurePosixPath]) -> set[str]:
    """Plugins with a file changed since the merge base with ``base``, committed or not (a
    symlink counts where it sits, not where it points), or whose catalog entry is new or
    points at another folder."""

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=root, check=True, capture_output=True, text=True
        ).stdout

    merge_base = git("merge-base", base, "HEAD").strip()
    names = git("diff", "--name-only", "-z", merge_base).split("\0")
    names += git("ls-files", "--others", "--exclude-standard", "-z").split("\0")
    changed = {PurePosixPath(name) for name in names if name}
    if changed & _AUDIT_CONTROL:
        # New rules or exceptions apply to every plugin, so all of them are rechecked.
        return set(plugins)
    try:
        before = _catalog_folders(git("show", f"{merge_base}:{CATALOG}"))
    except subprocess.CalledProcessError:
        before = {}
    return {
        name
        for name, folder in plugins.items()
        if before.get(name) != folder or any(path.is_relative_to(folder) for path in changed)
    }


def load_local_exceptions(path: Path) -> set[tuple[str, str, str, str]]:
    """Reviewed findings in this repository's own plugins, each bound to the whole source line
    it was found on (whitespace-trimmed), so any edit to that line needs a new review."""
    if not path.is_file():
        return set()
    try:
        document: Any = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise AllowlistError(f"{path}: invalid JSON: {error}") from error
    entries = document.get("reviewed_local", []) if isinstance(document, dict) else None
    if not isinstance(entries, list):
        raise AllowlistError(f"{path}: reviewed_local must be a list")
    result: set[tuple[str, str, str, str]] = set()
    for index, entry in enumerate(entries):
        keys = ("plugin", "rule", "file", "line", "rationale")
        values = [entry.get(key) if isinstance(entry, dict) else None for key in keys]
        if not all(isinstance(value, str) and value.strip() for value in values):
            raise AllowlistError(
                f"{path}: reviewed_local[{index}] needs non-empty plugin, rule, file, line "
                "and rationale"
            )
        if values[1] not in RULES:
            raise AllowlistError(f"{path}: reviewed_local[{index}] has unknown rule {values[1]!r}")
        result.add((str(values[0]), str(values[1]), str(values[2]), str(values[3])))
    return result


def _escape(value: str, property_value: bool = False) -> str:
    value = value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    return value.replace(":", "%3A").replace(",", "%2C") if property_value else value


def _annotate(level: str, path: str, finding: Finding) -> str:
    message = _escape(f"{finding.rule}: {finding.excerpt}")
    return (
        f"::{level} file={_escape(path, True)},line={finding.line},"
        f"title=skill text audit::{message}"
    )


def _source_line(plugin: Path, finding: Finding) -> str:
    """The trimmed line a finding starts on, joined with the lines a trailing backslash
    continues it onto, or "" when the file cannot be read."""
    try:
        lines = (plugin / finding.file).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return ""
    index = finding.line - 1
    if not 0 <= index < len(lines):
        return ""
    joined = [lines[index].strip()]
    while joined[-1].endswith("\\") and index + 1 < len(lines):
        index += 1
        joined.append(lines[index].strip())
    return " ".join(joined)


def audit_catalog(
    root: Path, base: str | None, trusted_domains: tuple[str, ...], github: bool
) -> int:
    """Audit the repository's own plugins, or only those changed since ``base``."""
    root = root.resolve()
    plugins = catalog = local_plugins(root)
    exceptions = load_local_exceptions(root / ALLOWLIST)
    if base is not None:
        selected = changed_plugins(root, base, plugins)
        plugins = {name: folder for name, folder in plugins.items() if name in selected}
    blocking = warnings = 0
    used: set[tuple[str, str, str, str]] = set()

    def report(level: str, name: str, path: str, finding: Finding) -> None:
        if github:
            print(_annotate(level, path, finding))
        else:
            print(f"{level}: {name}: {path}:{finding.line}: {finding.rule}: {finding.excerpt}")

    for name, folder in sorted(plugins.items()):
        for finding in audit_tree(root / folder, trusted_domains):
            key = (name, finding.rule, finding.file, _source_line(root / folder, finding))
            if key in exceptions:
                used.add(key)
                continue
            level = "error" if finding.rule in BLOCKING_RULES else "warning"
            blocking += level == "error"
            warnings += level == "warning"
            report(level, name, (folder / finding.file).as_posix(), finding)
    for name, rule, file, line in sorted(exceptions - used):
        if name not in catalog:
            blocking += 1
            print(f"error: {name}: stale {ALLOWLIST} entry, the plugin is not in the catalog")
        elif name in plugins:
            blocking += 1
            stale = Finding(file, 1, rule, f"stale {ALLOWLIST} entry, the line changed: {line}")
            report("error", name, (plugins[name] / file).as_posix(), stale)
    accepted = f", {len(used)} accepted" if used else ""
    print(f"Audited {len(plugins)} local plugins: {blocking} failing, {warnings} warnings{accepted}.")
    return 1 if blocking else 0


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Audit the instructions plugins give the agent.")
    parser.add_argument("tree", nargs="?", type=Path, help="one checked-out plugin tree")
    parser.add_argument(
        "--catalog", type=Path, metavar="REPO", help="audit the local plugins REPO's catalog lists"
    )
    parser.add_argument(
        "--base", help="with --catalog, only plugins with files changed since the merge base"
    )
    parser.add_argument(
        "--trusted-domain",
        action="append",
        default=[],
        help="a domain (and its subdomains) uploads may go to; repeatable",
    )
    args = parser.parse_args()
    trusted = tuple(domain.lower() for domain in args.trusted_domain)
    if (args.tree is None) == (args.catalog is None):
        parser.error("give one plugin tree or --catalog REPO")
    if args.catalog is not None:
        return audit_catalog(
            args.catalog, args.base, trusted, os.environ.get("GITHUB_ACTIONS") == "true"
        )
    if args.base is not None:
        parser.error("--base needs --catalog")
    findings = audit_tree(args.tree, trusted)
    for finding in findings:
        print(f"{finding.file}:{finding.line}: {finding.rule}: {finding.excerpt}")
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main())

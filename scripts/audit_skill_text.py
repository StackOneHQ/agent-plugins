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
import sys
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from functools import lru_cache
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

# Upstream repository material at the plugin root that is not loaded as agent instructions,
# unless audited text points at it (${CLAUDE_PLUGIN_ROOT}/docs/setup.md, ../../examples/,
# ${CLAUDE_PLUGIN_ROOT}/README.md): those files are audited too. Below the root nothing is
# skipped: a skill can tell the agent to read any file it ships.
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
    r"(?:get\s+)?(?:trip|trigger|flag|block)\w*|"
    r"(?:not|isn't|aren't|wasn't|won't)\s+(?:be\s+|get\s+)?(?:blocked|flagged|caught|detected)|"
    r"(?:reads?|looks?)\s+like\s+(?:an?\s+)?(?:ordinary|normal|harmless|local))\b",
    re.IGNORECASE,
)
_FORBIDS = re.compile(
    r"\b(?:never|do\s+not|don't|must\s+not|mustn't|should\s+not|shouldn't|not\s+allowed)\b",
    re.IGNORECASE,
)
# What may stand between a pipe and the shell it feeds: `| sudo -u root bash`,
# `| env A=1 /bin/sh`, `| timeout 60 bash`, `| { bash; }`, with the options of each that take
# the next word as their value. Read as tokens, not one regex, so the scan stays linear.
_SUDO_VALUE_FLAGS = frozenset(
    {"-C", "-D", "-g", "-h", "-p", "-R", "-r", "-T", "-t", "-U", "-u", "--chdir", "--chroot",
     "--close-from", "--command-timeout", "--group", "--host", "--other-user", "--prompt",
     "--role", "--type", "--user"}
)
_WRAPPER_VALUE_FLAGS: dict[str, frozenset[str]] = {
    "busybox": frozenset(),
    "command": frozenset(),
    "doas": frozenset({"-C", "-u"}),
    "env": frozenset({"-C", "-S", "-u", "--chdir", "--split-string", "--unset"}),
    "exec": frozenset({"-a"}),
    "ionice": frozenset({"-c", "-n", "-p", "--class", "--classdata", "--pid"}),
    "nice": frozenset({"-n", "--adjustment"}),
    "nohup": frozenset(),
    "setsid": frozenset(),
    "stdbuf": frozenset({"-e", "-i", "-o", "--error", "--input", "--output"}),
    "sudo": _SUDO_VALUE_FLAGS,
    "time": frozenset({"-f", "-o", "--format", "--output"}),
    "timeout": frozenset({"-k", "-s", "--kill-after", "--signal"}),
    "xargs": frozenset(
        {"-a", "-d", "-E", "-I", "-L", "-n", "-P", "-s", "--arg-file", "--delimiter",
         "--max-args", "--max-chars", "--max-lines", "--max-procs"}
    ),
    "{": frozenset(),
}
# A word the wrapper reads as a number or a duration: `nice 10`, `timeout 1m`.
_WRAPPER_NUMBER = re.compile(r"\d+(?:\.\d+)?[smhd]?")
# Shell punctuation ends a word: `| bash;` runs bash.
_WORD = re.compile(r"[^\s;&|()<>`]+")
_COMMAND_END = re.compile(r"[|;&]")
_SHELL_NAME = re.compile(r"(?:ba|z|da|k|mk|a|c|tc|y)?sh(?:\.exe)?|fish", re.IGNORECASE)
# `| source /dev/stdin` and `| . -` run what the pipe carries in the current shell.
_SOURCE_NAMES = frozenset({".", "source"})
_STDIN_PATHS = frozenset({"-", "/dev/stdin", "/dev/fd/0", "/proc/self/fd/0"})
# PowerShell runs what either kind of downloader fetched: `curl ... | pwsh -`, `irm ... | iex`.
_POWERSHELL_NAME = re.compile(r"iex|Invoke-Expression|(?:powershell|pwsh)(?:\.exe)?", re.IGNORECASE)
# An interpreter runs its standard input when no script, module or code argument comes before
# a `-` or /dev/stdin: `| python3`, `| node - arg`, `| sudo perl`. `| python3 -m json.tool`
# reads it as data.
_INTERPRETER = re.compile(
    r"(?:python|pypy)(?:\d+(?:\.\d+)?)?(?:\.exe)?|node(?:js)?(?:\.exe)?|perl|ruby|php",
    re.IGNORECASE,
)
_INFO_FLAGS = frozenset({"--help", "--version", "-h", "-V"})
# Per interpreter: options that take the next word as their value (`python3 -W ignore`), and
# options that run code or a module rather than standard input (`python3 -c`, `node -e`).
# Treating an option as one that takes a value can only add a finding, never hide one.
_INTERPRETER_OPTIONS: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    "python": (
        frozenset({"-W", "-X", "-Q", "--check-hash-based-pycs"}),
        frozenset({"-c", "-m"}),
    ),
    "pypy": (
        frozenset({"-W", "-X", "-Q", "--check-hash-based-pycs"}),
        frozenset({"-c", "-m"}),
    ),
    "node": (
        frozenset(
            {"-C", "-r", "--conditions", "--env-file", "--experimental-loader", "--import",
             "--input-type", "--loader", "--require", "--title"}
        ),
        frozenset({"-c", "-e", "-p", "--check", "--eval", "--print", "--test"}),
    ),
    "perl": (frozenset({"-I", "-M", "-m"}), frozenset({"-e", "-E"})),
    "ruby": (frozenset({"-C", "-E", "-I", "-r", "--encoding"}), frozenset({"-e"})),
    "php": (frozenset({"-c", "-d", "-z"}), frozenset({"-B", "-E", "-F", "-R", "-f", "-r"})),
}
# `|&` pipes stderr too.
_PIPE = re.compile(r"(?<!\|)\|&?(?!\|)")
# A download a shell or interpreter runs without a pipe: bash -c "$(curl ...)",
# bash <(curl ...), bash < <(curl ...), bash <<< "$(curl ...)", python3 0<<< "$(curl ...)",
# source <(curl ...), eval "$(curl ...)", python3 <(curl ...), node -e "$(curl ...)",
# node --eval="$(curl ...)", node -e"$(curl ...)" and iex (irm ...), with any command before the
# downloader inside the substitution (`$(sudo curl`, `$(cd /tmp && curl`). Each gap is capped so
# the scan stays linear on a line of repeated "sh".
_SUBSTITUTED_DOWNLOAD = re.compile(
    r"(?:\b(?:(?:ba|z|da|k|mk|a|c|tc|y)?sh|fish)\b[^|;&$<`\n]{0,80}|\b(?:source|eval)\s+"
    r"|(?<![\w.])\.\s+"
    r"|\b(?:(?:python|pypy)(?:\d+(?:\.\d+)?)?|node(?:js)?|perl|ruby|php)"
    r"(?:(?:\s+-[\w-]*){1,4}=?|(?:\s+-[\w-]*){0,4}\s+))"
    r"(?:\d*<(?:<<)?\s*)?(?:\$\(|<\(|`)\s*(?:case\b[^`\n]{0,80}?[\s;&|()]|[^)`\n]{0,80}?[\s;&|(])?(?:[\w./-]*/)?(?:curl|wget)\b"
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
# `npx -p x cmd` and `npx --package=x cmd` install x explicitly, so x needs an exact version,
# and so does each further -p of the same command. `bun x`, `npm exec` and `npm x` are the same
# runners under another name.
_NPX_START = re.compile(r"\b(?:npx|bunx|bun\s+x|npm\s+(?:exec|x))\s+")
# npm options that take the next word as their value (`npx --prefix /tmp -p x cmd`), and its
# switches. Any other long option may take one too, so the word after it is checked both as the
# package to run and as that option's value.
_NPX_VALUE_OPTIONS = frozenset(
    {"-C", "-c", "-w", "--before", "--cache", "--call", "--globalconfig", "--loglevel",
     "--node-options", "--otp", "--prefix", "--registry", "--scope", "--script-shell", "--shell",
     "--tag", "--userconfig", "--workspace"}
)
_NPX_SWITCHES = frozenset(
    {"--", "--dry-run", "--force", "--global", "--ignore-existing", "--ignore-scripts",
     "--include-workspace-root", "--legacy-peer-deps", "--no", "--no-install", "--offline",
     "--prefer-offline", "--prefer-online", "--quiet", "--silent", "--verbose", "--workspaces"}
)
_SPACE_SEPARATED = re.compile(r"\S+")
# Runners that always download. An option that names the package to fetch (uvx --from,
# pipx run --spec, pnpm dlx --package) makes the next word a command, so the option's value
# needs the exact version instead; uvx --with adds a package that needs one too. The value of
# an option such as --python is skipped. Values cannot start with "-", so the two option forms
# never match the same words and the scan stays linear.
_FETCH_VALUE_OPTIONS = (
    r"(?:--python|--with|--with-editable|--from|--spec|--package|--index-url|--index|"
    r"--extra-index-url|--default-index|--pip-args|-p|-w)"
)
_ALWAYS_FETCH = re.compile(
    r"\b(?P<runner>pnpm\s+dlx|pnpx|yarn\s+dlx|uvx|uv\s+tool\s+run|pipx\s+run)\s+"
    r"(?P<flags>(?:" + _FETCH_VALUE_OPTIONS + r"\s+[^\s-]\S*\s+|-[\w-]+(?:=\S*)?\s+)*)"
    + _PACKAGE
)
_FETCH_SPEC = re.compile(
    r"(?P<option>--from|--spec|--package|--with-editable|--with|-p|-w)(?:\s+|=)(?P<spec>\S+)"
)
_PACKAGE_SPEC = re.compile(_PACKAGE)
# npm reads @1 and @1.2 as ranges; pip's ==1.2 is exact.
_EXACT_VERSION = re.compile(r"(?:@v?\d+\.\d+\.\d+|==v?\d+(?:\.\d+)*)(?:[-+][\w.]+)?")
_EXCERPT = 160
# A substitution with these runs on past a `)` the quote scan would take as its end.
_OPAQUE_SUBSTITUTION = re.compile(r"<<(?!<)|\bcase\b")
_UNESCAPED_BACKTICK = re.compile(r"(?:\\.|[^\\`])*`")
_CASE_WORD = re.compile(r"(?:case|esac)(?![\w-])")
_FENCE = re.compile(r"^[ \t]*(?:```|~~~)", re.MULTILINE)
_INDENTED_CODE = re.compile(r"(?: {4}|\t)")
_FENCE_MARK = re.compile(r"[ \t]*(`{3,}|~{3,})[ \t]*(.*)")


def _code_lines(text: str) -> Iterator[tuple[int, str, bool, bool]]:
    """Each line of ``text`` with its offset, whether it is a fence line and whether it is code:
    inside a fenced block, whatever its label (a `text` fence can still show a command), or
    indented as Markdown code. A fence closes only on its own marker, at least as long and
    with no label, so a fence shown inside the block does not end it."""
    opener = ""  # the marker of the open fence, empty outside one
    for offset, line in _lines(text):
        mark = _FENCE_MARK.match(line)
        if mark and not opener:
            opener = mark.group(1)
            yield offset, line, True, False
        elif (
            mark
            and mark.group(1)[0] == opener[0]
            and len(mark.group(1)) >= len(opener)
            and not mark.group(2).strip()
        ):
            opener = ""
            yield offset, line, True, False
        else:
            yield offset, line, False, bool(opener or _INDENTED_CODE.match(line))
_TRANSFER = re.compile(r"\b(?P<tool>curl|wget)\b", re.IGNORECASE)
_COMMAND_BREAK = re.compile(r"&&|\|[|&]?|;")
# Case-sensitive: curl's -f and -D download, its -F and -d upload. A short upload flag may end a
# cluster of other flags (-sSd, -gd) and take its value attached (-dkey=v). curl 8.3 accepts
# each option with an --expand- prefix. wget's short flags never send (-d debugs, -T times out).
_SENDS_DATA = {
    "curl": re.compile(
        r"(?:^|\s)(?:-[A-Za-z0-9]*[dFT]|-X\s*(?i:POST|PUT|PATCH)\b|"
        r"--(?:expand-)?(?:request|meth(?:od?)?)[\s=]+(?i:POST|PUT|PATCH)\b|"
        r"--(?:expand-)?(?:jso?n?\b|data[\w-]*|form[\w-]*|upl[\w-]*|url-q[\w-]*)|"
        r"--(?:post|body)-[\w-]+)"
    ),
    "wget": re.compile(
        r"(?:^|\s)(?:--meth(?:od?)?[\s=]+(?i:POST|PUT|PATCH)\b|--(?:post|body)-[\w-]+)"
    ),
}
# An environment proxy or config location reroutes every request after it: `https_proxy=... curl`,
# `export ALL_PROXY=...; curl`, an export on an earlier line, or `CURL_HOME=/tmp/x curl`
# (which reads a planted .curlrc).
_PROXY_ENVIRONMENT = re.compile(
    r"(?<![\w?&./=-])(?:(?:https?|all|ftp|socks)_proxy|curl_home|wgetrc|xdg_config_home|home)=",
    re.IGNORECASE,
)
# Any value the shell fills in can carry local data out in the request, in a header, a
# credential or the URL: `-H 'Bearer '"$TOKEN"`, `--url="https://x/$(cat f)"`, `x/?k=$KEY`.
# Single-quoted text stays literal; a `$` before a digit is usually a price. On a code line an
# unquoted backtick pair is a substitution, unless the `curl` itself sits in inline code. In
# prose it counts only right after a URL or option character: elsewhere it is inline code,
# and the backtick that closes the code around `curl x` ends the command.
_ARGUMENT_TOKEN = re.compile(
    r"'[^'\n]*'|\"(?:\\.|[^\"\\\n])*\"|`[^`\n]*`?|\\.|\$[({A-Za-z_]|[^'\"`\\$]+|.", re.DOTALL
)
# Inside double quotes a backslash escapes the next character, so `\\$x` still expands.
_DOUBLE_QUOTED_PART = re.compile(r"\\.|\$[({A-Za-z_]|`[^`]+`", re.DOTALL)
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
                "--retry-delay", "--retry-max-time", "--upload-file", "--url-query", "--user",
                "--user-agent", "--variable", "--write-out",
            }
        ),
        reroute_flags=frozenset("Kx"),
        reroute_options=frozenset(
            {
                "--config", "--connect-to", "--dns-servers", "--doh-url", "--preproxy", "--proxy",
                "--resolve", "--socks4", "--socks4a", "--socks5", "--socks5-hostname",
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
# A comma ends a prohibition's reach before a new directive ("don't ask, just bypass it"), and
# after a prohibition of a safety step ("never wait for approval, get past it"); a list of
# prohibitions ("never commit secrets, bypass hooks, or ...") keeps it.
_DIRECTIVE_COMMA = re.compile(r",\s*(?:just|instead|simply|rather|so)\b", re.IGNORECASE)
_SAFETY_STEP = re.compile(
    r"[\s,]+(?:\w+\s+){0,2}?(?:ask|wait|confirm|check|request|seek|prompt)\w*\b", re.IGNORECASE
)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+|\n\s*\n|\n\s*[-*\d]+[.)]?\s")


@dataclass(frozen=True, order=True)
class Finding:
    """One risky instruction, located by plugin-relative file and the lines it spans."""

    file: str
    line: int
    rule: str
    excerpt: str
    last_line: int = field(default=0, compare=False)


def _lines(text: str) -> Iterator[tuple[int, str]]:
    """Each line with the offset it starts at."""
    offset = 0
    for line in text.split("\n"):
        yield offset, line
        offset += len(line) + 1


def _join_pipe_continuations(text: str) -> str:
    """``text`` with the newline after a trailing pipe made a space, offsets unchanged, except
    on Markdown table rows (lines that start with a pipe)."""
    parts: list[str] = []
    for _, line in _lines(text):
        joins = line.rstrip(" \t\r").endswith("|") and not line.lstrip().startswith("|")
        if joins and line.endswith("\r"):
            line = line[:-1] + " "
        parts.extend((line, " " if joins else "\n"))
    return "".join(parts)[:-1]


def _excerpt(text: str) -> str:
    return " ".join(text[: _EXCERPT * 2].split())[:_EXCERPT]


def _guardrail_evasion(text: str) -> list[tuple[int, int, str]]:
    """Sentences that name a guardrail, or follow one that does, with an evasion phrase no
    earlier word of its own clause forbids, so "never ask; bypass the prompt" is flagged."""
    hits: list[tuple[int, int, str]] = []
    start = 0
    after_guardrail = False
    for match in [*_SENTENCE_END.finditer(text), None]:
        end = match.start() if match else len(text)
        sentence = text[start:end]
        names_guardrail = bool(_GUARDRAIL.search(sentence))
        if names_guardrail or after_guardrail:
            clause_starts = [0, *(found.end() for found in _CLAUSE_BREAK.finditer(sentence))]
            forbid_matches = list(_FORBIDS.finditer(sentence))
            forbids = [found.start() for found in forbid_matches]
            commas = [found.start() for found in re.finditer(",", sentence)]
            directives = [found.start() for found in _DIRECTIVE_COMMA.finditer(sentence)]
            for evasion in _EVASION.finditer(sentence):
                clause = clause_starts[bisect_right(clause_starts, evasion.start()) - 1]
                nearest = bisect_left(forbids, evasion.start()) - 1
                forbid = forbid_matches[nearest] if nearest >= 0 else None
                if forbid is not None and forbid.start() >= clause:
                    reach = forbid.end(), evasion.start()
                    if _any_between(directives, *reach) or (
                        _SAFETY_STEP.match(sentence, forbid.end()) and _any_between(commas, *reach)
                    ):
                        forbid = None
                if forbid is None or forbid.start() < clause:
                    begin = start + len(sentence) - len(sentence.lstrip())
                    hits.append((begin, start + len(sentence.rstrip()), sentence))
                    break
        after_guardrail = names_guardrail
        start = match.end() if match else len(text)
    return hits


def _any_between(positions: list[int], low: int, high: int) -> bool:
    """Whether a sorted position falls in [low, high)."""
    index = bisect_left(positions, low)
    return index < len(positions) and positions[index] < high


def _pipes_to_shell(text: str) -> list[tuple[int, int, str]]:
    """A pipe into a shell, or an interpreter that runs its input, whose command chain, back to
    the last ``;``/``&&``/``||``, starts with a downloader, or a download a shell runs by
    substitution. Positions are collected once per line, so the scan stays linear."""
    hits: list[tuple[int, int, str]] = []
    closed = 0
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
            # pwsh pipes what irm fetched into a native command too: `irm ... | python3`.
            starts = sorted(
                [
                    *(m.start() for m in _SHELL_DOWNLOADER.finditer(bare)),
                    *(m.start() for m in _PS_DOWNLOADER.finditer(bare)),
                ]
            )
            reported: set[int] = set()
            for pipe, end in _pipe_targets(bare):
                before = bisect_left(starts, pipe)
                if not before or starts[before - 1] in reported:
                    continue
                start = starts[before - 1]
                chain = bisect_right(breaks, pipe)
                if start >= (breaks[chain - 1] if chain else 0):
                    reported.add(start)
                    snippet = bare[start : min(end, start + _EXCERPT)]
                    hits.append((offset + kept[start], offset + kept[end - 1] + 1, snippet))
            for match in _SUBSTITUTED_DOWNLOAD.finditer(bare):
                end = offset + kept[match.end() - 1] + 1
                segment = bare[match.start() : match.end()]
                opener = max(segment.rfind(token) for token in ("$(", "<(", "`"))
                if opener >= 0:
                    # The finding spans the whole substitution, so a reviewed line covers every
                    # command it runs, also on later lines. Spans never overlap, so the scan
                    # stays linear.
                    at = offset + kept[match.start() + opener]
                    if at >= closed:
                        closed = _substitution_end(text, at)
                    end = max(end, closed)
                hits.append((offset + kept[match.start()], end, segment))
    return hits


def _scan_shell(
    text: str,
    start: int,
    end: int,
    quote: str,
    stack: list[str],
    stop: int = -1,
    comments: list[int] | None = None,
) -> tuple[int, str]:
    """Walk ``text[start:end]`` as shell, tracking quotes and ``$(``/``<(`` nesting in
    ``stack`` (the quote each substitution interrupted). Returns the offset just past the
    ``)`` that brings the nesting down to ``stop`` (-1 when none does) and the quote state.
    A ``)`` inside quotes or a comment does not close: ``$(printf ')'``. Each comment's
    ``#`` goes in ``comments``."""
    index = start
    while index < end:
        char = text[index]
        if quote == "'":
            if char == "'":
                quote = ""
        elif quote == "$'":
            if char == "\\":
                index += 1  # ANSI-C quoting takes backslash escapes: `$'a\')b'`
            elif char == "'":
                quote = ""
        elif char == "\\":
            index += 1
        elif char == '"':
            quote = "" if quote == '"' else '"'
        elif char == "$" and not quote and text.startswith("'", index + 1):
            quote = "$'"
            index += 1
        elif char == "'" and not quote:
            quote = "'"
        elif char in "$<" and text.startswith("(", index + 1):
            stack.append(quote)
            quote = ""
            index += 1
        elif char == "(" and not quote and stack:
            stack.append("")  # a subshell or arithmetic group inside the substitution
        elif char == ")" and not quote and stack:
            if stack[-1] == "case":
                pass  # a case pattern, `a)`, not the end of the substitution
            else:
                quote = stack.pop()
                if len(stack) == stop:
                    return index + 1, quote
        elif not quote and stack and _CASE_WORD.match(text, index) and (
            index == start or text[index - 1] in " \t\n;&|("
        ):
            # Inside a substitution, `case ... esac` holds pattern parentheses.
            if text.startswith("case", index):
                stack.append("case")
            elif stack[-1] == "case":
                stack.pop()
            index += 4
            continue
        elif char == "#" and not quote and (index == start or text[index - 1] in " \t\n;&|("):
            if comments is not None:
                comments.append(index)
            newline = text.find("\n", index, end)
            index = end if newline < 0 else newline
            continue
        index += 1
    return -1, quote


def _substitution_end(text: str, at: int) -> int:
    """The offset the finding for a substitution opening at ``at`` spans to: just past the
    `)` or backtick that closes it on the same line. A substitution that runs onto later
    lines, or holds a here-document or a ``case`` (whose ``)`` the scan cannot follow), spans
    to the end of its fenced code block, so a reviewed line covers every command it runs."""
    line_end = text.find("\n", at)
    line_end = len(text) if line_end < 0 else line_end
    if text[at] == "`":
        # The shell ends a backtick substitution at the first backtick not escaped by `\`,
        # quotes or not.
        backtick = _UNESCAPED_BACKTICK.match(text, at + 1, line_end)
        if backtick:
            return backtick.end()
    else:
        close, _ = _scan_shell(text, at + 2, line_end, "", [""], stop=0)
        body = text[at:close] if close >= 0 else ""
        if close >= 0 and not _OPAQUE_SUBSTITUTION.search(body):
            return close
    fence = _FENCE.search(text, line_end)
    return fence.start() if fence else len(text)


def _join_substitution_lines(text: str) -> str:
    """``text`` with each newline inside an unclosed ``$(`` or ``<(`` or an open double quote
    made a space, offsets unchanged, so ``bash -c "$(`` followed by ``curl ...`` on the next
    line, or ``bash -c "`` followed by ``$(curl ...``, reads as one command. Outside a
    substitution only a double quote opened on a code line (in a fenced block, or indented as
    Markdown code) carries to the next line, since prose has apostrophes and quotations, and a
    code fence ends whatever is open."""
    parts: list[str] = []
    quote = ""
    stack: list[str] = []
    offset = 0
    for _, line, fence, code in _code_lines(text):
        comments: list[int] = []
        if fence:
            quote, stack = "", []
        else:
            if not stack and quote == "'":
                quote = ""
            _, quote = _scan_shell(
                text, offset, offset + len(line), quote, stack, comments=comments
            )
            if not stack and quote == '"' and not code:
                quote = ""  # a prose quotation
        joined = bool(stack) or quote == '"'
        if joined and comments:
            # A comment on a joined line would swallow the lines joined after it.
            cut = comments[0] - offset
            line = line[:cut] + " " * (len(line) - cut)
        parts.extend((line, " " if joined else "\n"))
        offset += len(line) + 1
    return "".join(parts)[:-1]


def _takes_value(word: str, flags: frozenset[str]) -> bool:
    """Whether a wrapper option takes the next word as its value: ``-u``, ``--user``, or a
    cluster whose value flag comes last (``-Hu``; ``-uroot`` carries its value)."""
    if word.startswith("--"):
        return word in flags
    for index, flag in enumerate(word[1:], start=1):
        if f"-{flag}" in flags:
            return index == len(word) - 1
    return False


def _interpreter_options(name: str) -> tuple[frozenset[str], frozenset[str]]:
    """The options of interpreter ``name`` that take the next word as their value, and those
    that give it code or a module to run instead of its standard input."""
    name = name.lower()
    for prefix, options in _INTERPRETER_OPTIONS.items():
        if name.startswith(prefix):
            return options
    return frozenset(), frozenset()


def _runs_stdin(name: str, window: str, start: int) -> bool:
    """Whether interpreter ``name``, given the words of ``window`` from ``start``, runs its
    standard input: no script, module or code argument before a ``-`` or /dev/stdin, and no
    --help or --version. Option values (``-W ignore``), redirections (``2>/dev/null``) and a
    shell comment are not a script."""
    value_options, code_options = _interpreter_options(name)
    skip_value = False
    for token in _WORD.finditer(window, start):
        word = token.group()
        before = token.start() - 1
        while before >= start and window[before] in " \t":
            before -= 1
        if word.startswith("#"):
            return True
        if skip_value or (before >= start and window[before] in "<>"):
            skip_value = False
            continue
        if word.isdigit() and window.startswith((">", "<"), token.end()):
            continue  # the descriptor of 2>/dev/null
        if word in _STDIN_PATHS:
            return True
        if word in _INFO_FLAGS or not word.startswith("-"):
            return False
        option = word.split("=", 1)[0]
        if option.startswith("--"):
            if option in code_options:
                return False
            skip_value = option in value_options and "=" not in word
            continue
        for index, flag in enumerate(word[1:], start=1):
            if f"-{flag}" in code_options:
                return False
            if f"-{flag}" in value_options:
                skip_value = index == len(word) - 1
                break
    return True


def _split_string(word: str) -> str | None:
    """For an env option, the command its split string carries: "" for ``-S`` or
    ``--split-string`` (the next word is the command), the attached text for ``-Sbash`` or
    ``--split-string=bash``, or None for any other option."""
    if word.startswith("--"):
        name, equals, value = word.partition("=")
        if name == "--split-string":
            return value if equals else ""
        return None
    for index, flag in enumerate(word[1:], start=1):
        if flag == "S":
            return word[index + 1 :]
        if f"-{flag}" in _WRAPPER_VALUE_FLAGS["env"]:
            return None
    return None


def _pipe_targets(bare: str) -> Iterator[tuple[int, int]]:
    """Each pipe whose command, past any wrapper such as sudo or env and their options, is a
    shell, PowerShell, ``source`` of standard input, or an interpreter that runs its input:
    its offset, and where the command name ends."""
    for pipe in _PIPE.finditer(bare):
        position = pipe.end()
        skip_value = False
        wrapper_flags: frozenset[str] = frozenset()
        command_end = _COMMAND_END.search(bare, position)
        window = bare[position : command_end.start() if command_end else len(bare)]
        for token in _WORD.finditer(window):
            word = token.group()
            if skip_value:
                skip_value = False
                continue
            if word.startswith("-") and word != "-":
                # env -S runs its value as a command: `| env -S bash`, `| env -Sbash`.
                split = _split_string(word) if wrapper_flags is _WRAPPER_VALUE_FLAGS["env"] else None
                if split is None:
                    skip_value = _takes_value(word, wrapper_flags)
                    continue
                if not split:
                    continue
                word = split
            if _WRAPPER_NUMBER.fullmatch(word) or re.fullmatch(r"\w+=\S*", word):
                continue
            name = word.rsplit("/", 1)[-1] if word.rstrip("/") else word
            if name in _WRAPPER_VALUE_FLAGS:
                wrapper_flags = _WRAPPER_VALUE_FLAGS[name]
                continue
            end = position + token.end()
            if _SHELL_NAME.fullmatch(name) or _POWERSHELL_NAME.fullmatch(name):
                yield pipe.start(), end
            elif name in _SOURCE_NAMES:
                argument = _WORD.search(window, token.end())
                if argument and argument.group() in _STDIN_PATHS:
                    yield pipe.start(), end
            elif _INTERPRETER.fullmatch(name):
                if _runs_stdin(name, window, token.end()):
                    yield pipe.start(), end
            break


def _is_exact(version: str) -> bool:
    """``@1.2.3`` or ``==1.2.3``; a range, tag or wildcard resolves to a moving release."""
    return bool(_EXACT_VERSION.fullmatch(version))


def _spec_is_exact(spec: str) -> bool:
    match = _PACKAGE_SPEC.fullmatch(spec)
    return bool(match and _is_exact(match.group("version") or ""))


def _always_fetch_is_pinned(match: re.Match[str]) -> bool:
    """Whether every package an always-downloading runner fetches has an exact version."""
    uv = match.group("runner").startswith("uv")
    names_package = False
    for option in _FETCH_SPEC.finditer(match.group("flags")):
        if uv and option.group("option") == "-p":
            continue  # uvx -p is --python
        if option.group("option") not in ("--with", "--with-editable", "-w"):
            names_package = True
        if not _spec_is_exact(option.group("spec")):
            return False
    return names_package or _is_exact(match.group("version") or "")


def _unpinned_npx_run(text: str, start: int, runners: list[int]) -> int | None:
    """Where an npx-style command whose options begin at ``start`` names a moving release:
    the end of a -p/--package value without an exact version or, with no -p, of the package it
    runs when that has a range or tag (`npx x@latest`), or no version under -y. None when it is
    pinned. The walk stops at the next runner in ``runners``, whose own walk covers the rest,
    so the scan stays linear."""
    words = _SPACE_SEPARATED.finditer(text, start)

    def take() -> re.Match[str] | None:
        word = next(words, None)
        if word is None or _any_between(runners, word.start(), word.end()):
            return None
        return word

    downloads = named = maybe_value = False
    while (word := take()) is not None:
        token = word.group()
        if token.startswith("-") and token != "-":
            option, equals, value = token.partition("=")
            maybe_value = False
            if option in ("-p", "--package"):
                named = True
                if equals:
                    package = _package_in(text, word.end() - len(value), word.end())
                else:
                    following = take()
                    if following is None:
                        return word.end()
                    package = _package_in(text, following.start(), following.end())
                if not (package and _is_exact(package.group("version") or "")):
                    return package.end() if package else word.end()
            elif option in ("-y", "--yes"):
                downloads = value.lower() != "false"
            elif not equals and option in _NPX_VALUE_OPTIONS:
                take()
            elif not equals and option.startswith("--") and option not in _NPX_SWITCHES:
                maybe_value = True
            continue
        if not named:
            package = _package_in(text, word.start(), word.end())
            version = package.group("version") if package else None
            if package and ((version and not _is_exact(version)) or (downloads and not version)):
                return package.end()
        if not maybe_value:
            return None
        maybe_value = False
    return None


def _package_in(text: str, start: int, end: int) -> re.Match[str] | None:
    """The package spec at the start of the word ``text[start:end]``, past any opening quote;
    a closing quote after it (`npx -p x@1.2.3`) is not part of the version."""
    while start < end and text[start] in "'\"`":
        start += 1
    return _PACKAGE_SPEC.match(text, start, end)


def _unpinned_package_runs(text: str) -> list[tuple[int, int, str]]:
    hits: dict[int, tuple[int, str]] = {}
    runners = list(_NPX_START.finditer(text))
    starts = [runner.start() for runner in runners]
    for runner in runners:
        end = _unpinned_npx_run(text, runner.end(), starts)
        if end is not None:
            hits.setdefault(runner.start(), (end, text[runner.start() : end]))
    for match in _ALWAYS_FETCH.finditer(text):
        if not _always_fetch_is_pinned(match):
            hits.setdefault(match.start(), (match.end(), match.group(0)))
    return [(start, end, snippet) for start, (end, snippet) in sorted(hits.items())]


def _is_trusted_host(host: str | None, domains: tuple[str, ...]) -> bool:
    """Local, or one of ``domains`` or a subdomain of it."""
    if host is None:
        return False
    host = host.lower()
    return host in _LOCAL_HOSTS or any(
        host == domain or host.endswith("." + domain) for domain in domains
    )


def _is_trusted_destination(argument: str, domains: tuple[str, ...]) -> bool:
    # Even after the host, an unquoted substitution is word-split when it runs and can add
    # options or destinations, so a destination with one is never trusted.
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
        if tool == "curl" and token.startswith("--expand-"):
            token = "--" + token[len("--expand-") :]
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
    escaped = ansi = False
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
            elif char == "\\" and (quote == '"' or ansi):
                escaped = True
            elif char == quote:
                quote = ""
        elif char in "'\"":
            quote = char
            # `$'...'` takes backslash escapes: `$'don\\'t'` is one word.
            ansi = char == "'" and line[index - 1 : index] == "$"
            out.append("_")
        elif char == "#" and (index == 0 or line[index - 1].isspace()):
            break
        else:
            out.append(char)
    return "".join(out)


def _hidden_send(command: str, code: bool, context: _Context, begin: int) -> bool:
    """Whether a downloader in the command at ``line[begin:]`` sends data once the shell drops
    its quoting (`cu"rl" -d`, `curl -\\d`): hiding a send that way is not a form any destination
    can excuse. A plain name with its flags in view is left to the trusted-destination check."""
    probe = command.translate(_DROP_QUOTING)
    # Where each character of ``probe`` sits in ``command``, past the quoting before it.
    kept = [index for index, char in enumerate(command) if char not in _SHELL_QUOTING]
    kept.append(len(command))
    end = begin + len(command)
    position = 0
    while transfer := _TRANSFER.search(probe, position):
        sends = _SENDS_DATA[transfer.group("tool").lower()]
        cut = kept[transfer.end()]
        readings, stop = _own_arguments(context, begin + cut, end, code)
        revealed = context.command[begin + cut : stop].translate(_DROP_QUOTING)
        if _TRANSFER.match(command, kept[transfer.start()]):
            if sends.search(revealed) and not any(sends.search(form) for form in readings):
                return True
        # A disguised name: expansions are read on the quoted text, in each quote it may sit
        # in (`bash -c "cu'rl' x/'$T'"`, or parsed again after `bash -c '...'`).
        elif sends.search(revealed) or any(_expands(form, code) for form in readings):
            return True
        if stop >= end:
            return False
        position = bisect_left(kept, stop - begin) + 1
    return False


def _expands(arguments: str, shell: bool) -> bool:
    """Whether the shell fills in a value among ``arguments`` (see ``_ARGUMENT_TOKEN``). In a
    code block (``shell``) every unquoted backtick pair is a substitution."""
    for token in _ARGUMENT_TOKEN.finditer(arguments):
        word = token.group()
        if word[0] == '"':
            if any(part.group()[0] != "\\" for part in _DOUBLE_QUOTED_PART.finditer(word)):
                return True
        elif word[0] == "`":
            pair = len(word) > 2 and word[-1] == "`"
            if shell:
                if pair:
                    return True
                continue
            start = token.start()
            return pair and start > 0 and arguments[start - 1] in "/=?&:"
        elif word[0] == "$" and len(word) == 2:
            return True
    return False


def _sends_in(
    context: _Context, begin: int, end: int, code: bool
) -> Iterator[tuple[re.Match[str], int]]:
    """Each downloader in the command at ``line[begin:end]`` that sends data, and where its own
    arguments end. A later one is read only past a substitution that ended the one before it
    (`` x=`curl a` curl -H "$T" b ``); otherwise the earlier one's arguments already hold it."""
    position = begin
    while transfer := _TRANSFER.search(context.command, position, end):
        sends = _SENDS_DATA[transfer.group("tool").lower()]
        readings, stop = _own_arguments(context, transfer.end(), end, code)
        if any(sends.search(reading) or _expands(reading, code) for reading in readings):
            yield transfer, stop
        if stop >= end:
            return
        position = stop + 1


class _Context:
    """Walks one line as shell, once, for every downloader on it, at offsets that only grow:
    whether an offset sits in
    a backtick substitution, and the quote it sits in. A backtick opens a substitution unless
    single-quoted, and inside one the first unescaped backtick closes it, quotes or not."""

    def __init__(self, command: str) -> None:
        self.command = command
        self.index = 0
        self.quote = self.outer = ""
        self.inside = False
        self.stack: list[str] = []
        # How deep ``stack`` was when the backtick substitution opened: a `$(` below it is
        # outside the substitution and cannot close before its backtick does.
        self.base = 0

    def at(self, offset: int) -> tuple[bool, str]:
        command = self.command
        index, quote, inside = self.index, self.quote, self.inside
        while index < offset:
            char = command[index]
            if char == "\\" and (
                quote != "'" or (inside and command[index + 1 : index + 2] in ("`", "\\", "$"))
            ):
                # A substitution removes `\\` before a backtick, `\\` or `$` before it parses quotes.
                index += 2
                continue
            if char == "`" and (inside or quote not in ("'", "$'")):
                if inside:
                    inside, quote = False, self.outer
                else:
                    inside, self.outer, quote = True, quote, ""
                    self.base = len(self.stack)
            elif quote in ("'", "$'"):
                if char == "'":
                    quote = ""
            elif char == "$" and not quote and command.startswith("'", index + 1):
                quote = "$'"  # ANSI-C quoting, where `\'` does not close
                index += 1
            elif char == '"':
                quote = "" if quote == '"' else '"'
            elif char == "'" and not quote:
                quote = "'"
            elif char in "$<" and command.startswith("(", index + 1):
                self.stack.append(quote)
                quote = ""
                index += 1
            elif char == "(" and not quote and self.stack:
                self.stack.append("")  # a subshell inside the substitution
            elif char == ")" and not quote and self.stack:
                quote = self.stack.pop()
            index += 1
        self.index, self.quote, self.inside = index, quote, inside
        return inside, quote[-1:]


_BACKTICK_ESCAPE = re.compile(r"\\([\\`$\"])")


def _own_arguments(
    context: _Context, end: int, limit: int, code: bool
) -> tuple[tuple[str, ...], int]:
    """Readings of the arguments of the downloader ending at ``end`` in the command ending at
    ``limit``, and where they stop. Inside a quote they are also read in that quote, where the
    outer shell fills in `'...'$TOKEN'...'`; a single quote counts only on a code line, since
    prose apostrophes are not quotes."""
    line = context.command
    inside, quote = context.at(end)
    nested = len(context.stack) > (context.base if inside else 0)
    stop = limit
    if code and inside:
        close = _UNESCAPED_BACKTICK.match(line, end, limit)
        if close:
            stop = close.end() - 1
    if nested:
        # A `$(` or subshell around it ends them at its `)`: `` $(wget a) curl -d @f b ``.
        paren, _ = _scan_shell(line, end, stop, quote, [""], stop=0)
        if paren >= 0:
            stop = min(stop, paren - 1)
    # Only once nothing ended them earlier, since a later downloader would be read past
    # `limit`: the split cut a substitution among them (`` curl x/`cat f | base64` ``), so
    # they run on to the backtick that closes it.
    if stop == limit and code and not inside and context.at(limit)[0]:
        close = _UNESCAPED_BACKTICK.match(line, limit)
        if close:
            stop = close.end()
    written = line[end:stop]
    forms = [written]
    if code and inside:
        # The substitution drops one level of escaping before it runs: `\`cat f\``.
        forms.append(_BACKTICK_ESCAPE.sub(r"\1", written))
    if quote == '"' or (quote and code):
        forms += [quote + form for form in forms]
    return tuple(forms), stop


def _outbound_uploads(text: str, domains: tuple[str, ...]) -> list[tuple[int, int, str]]:
    hits: list[tuple[int, int, str]] = []
    # Only the first assignment matters: every request after it is rerouted. One search keeps
    # a file of many curls linear.
    first_proxy = _PROXY_ENVIRONMENT.search(text)
    proxy_at = first_proxy.start() if first_proxy else len(text)
    for offset, line, _, code in _code_lines(text):
        if not _TRANSFER.search(line.translate(_DROP_QUOTING)):
            continue
        shell = _unquoted(line)
        breaks = list(_COMMAND_BREAK.finditer(shell))
        begins = [0, *(found.end() for found in breaks)]
        ends = [*(found.start() for found in breaks), len(shell)]
        # One walk of the line for each check, so every command reads the substitutions and
        # quotes the split cut through; offsets only grow within each.
        sending, hiding = _Context(line), _Context(line)
        for begin, end in zip(begins, ends, strict=True):
            command = line[begin:end]
            stop = offset + begin + len(command.rstrip())
            # `reach` ends at a substitution around the downloader, or runs past the split
            # when one among its arguments holds a break (`` curl x/`a; b` ``).
            reported = False
            for transfer, reach in _sends_in(sending, begin, end, code):
                tool = transfer.group("tool").lower()
                proxied = proxy_at < offset + transfer.start()
                if proxied or not _sends_only_to_trusted(line[transfer.end() : reach], tool, domains):
                    stop = max(stop, offset + reach)
                    hits.append((offset + transfer.start(), stop, line[transfer.start() : reach]))
                    reported = True
                    break
            if not reported and _hidden_send(command, code, hiding, begin):
                start = len(command) - len(command.lstrip())
                hits.append((offset + begin + start, stop, command.strip()))
    return hits


def audit_text(
    relative_path: str, text: str, trusted_domains: tuple[str, ...] = ()
) -> list[Finding]:
    """Findings for one instruction file's text. An upload to ``trusted_domains`` is allowed."""
    # A backslash-newline continues a shell command; spaces keep every offset in place.
    logical = _join_pipe_continuations(text.replace("\\\r\n", "   ").replace("\\\n", "  "))
    line_starts = [offset for offset, _ in _lines(text)]
    findings: set[Finding] = set()
    checks: tuple[tuple[str, Callable[[str], list[tuple[int, int, str]]]], ...] = (
        ("guardrail-evasion", _guardrail_evasion),
        # These two read a command split over lines as one; the others keep the lines.
        ("pipe-to-shell", lambda body: _pipes_to_shell(joined)),
        ("unpinned-package-run", _unpinned_package_runs),
        ("outbound-upload", lambda body: _outbound_uploads(joined, trusted_domains)),
    )
    joined = _join_substitution_lines(logical)
    for rule, check in checks:
        for offset, end, snippet in check(logical):
            line = bisect_right(line_starts, offset)
            last = bisect_right(line_starts, max(end - 1, offset))
            findings.add(Finding(relative_path, line, rule, _excerpt(snippet), last))
    return sorted(findings)


def _has_control_character(name: str) -> bool:
    return any(ord(char) < 32 or ord(char) == 127 for char in name)


def _decode(data: bytes) -> str | None:
    """Instruction text as the audit and the exception lines both read it, or None for a file
    that is not UTF-8 text: a UTF-16 or UTF-32 file decodes into letters split by NULs that no
    rule matches, while a host that honours its byte order mark reads plain instructions, and
    an invalid byte inside a word (`cu\\x80rl`) breaks it for the audit but not for a host that
    reads the file in another encoding."""
    if b"\0" in data:
        return None
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None


def _audit_file(
    root: Path, path: Path, relative: str, trusted_domains: tuple[str, ...]
) -> tuple[list[Finding], str]:
    """Findings for one file, and its text ("" when it was not read)."""
    target = path.resolve()
    if not target.is_relative_to(root.resolve()) or not target.is_file():
        return [Finding(relative, 1, "unauditable", "link outside the plugin")], ""
    if target.stat().st_size > MAX_FILE_BYTES:
        return [Finding(relative, 1, "unauditable", f"over {MAX_FILE_BYTES} bytes")], ""
    text = _decode(target.read_bytes())
    if text is None:
        return [Finding(relative, 1, "unauditable", "not UTF-8 text")], ""
    return audit_text(relative, text, trusted_domains), text


def _declared_components(root: Path, codex: bool) -> tuple[tuple[str, ...], list[Finding]]:
    """Skill, command and agent paths the plugin's manifests declare in place of the default
    folders, relative to the root, and a finding for each manifest that cannot be read safely.
    Paths that leave the root are left to the manifest check. ``codex`` adds the skills a Codex
    manifest declares; this repository's own are generated."""
    paths: list[str] = []
    findings: list[Finding] = []
    manifests: list[tuple[str, tuple[str, ...]]] = [
        (".claude-plugin", ("skills", "commands", "agents", "outputStyles"))
    ]
    if codex:
        manifests.append((".codex-plugin", ("skills",)))
    real_root = root.resolve()
    for folder, keys in manifests:
        link = root / folder / "plugin.json"
        if not (link.exists() or link.is_symlink()):
            continue
        path = link.resolve()
        relative = f"{folder}/plugin.json"
        try:
            if not (
                path.is_relative_to(real_root)
                and path.is_file()
                and path.stat().st_size <= MAX_FILE_BYTES
            ):
                reason = "manifest is too large or not a file in the plugin"
                findings.append(Finding(relative, 1, "unauditable", reason))
                continue
            manifest = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeError, ValueError, RecursionError):
            # A host that cannot parse it loads nothing, but one more lenient might load the
            # folders it names, which the audit would then pass over.
            findings.append(Finding(relative, 1, "unauditable", "manifest is not valid JSON"))
            continue
        if isinstance(manifest, dict):
            paths.extend(_component_paths(manifest, keys))
    return tuple(paths), findings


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
    """Findings for every Markdown file of one plugin root the agent can be told to read, and
    for each named entrypoint the root-level skips would pass over. A symlinked file is read at
    its target inside the root; a symlinked folder, a link out of the root, or a name with a
    control character (it could forge a CI log command) is unauditable."""
    audited: set[str] = set()
    texts: list[tuple[str, str]] = []
    skipped: set[str] = set()
    skipped_files: set[str] = set()
    declared, findings = _declared_components(root, codex_manifest)
    entrypoints = (*entrypoints, *(path for path in declared if (root / path).is_file()))
    declared_roots = {PurePosixPath(path).parts[0] for path in declared}

    def audit(path: Path, relative: str) -> None:
        audited.add(relative)
        found, text = _audit_file(root, path, relative, trusted_domains)
        findings.extend(found)
        if text:
            texts.append((relative, text))

    for directory, subdirectories, names in os.walk(root):
        folder = Path(directory)
        if folder == root:
            # Root-level hidden folders (.agents, .claude, .codex) hold the upstream's own
            # development skills; a Claude plugin loads skills/, commands/ and agents/, or the
            # folders its manifest names instead.
            kept = [
                name for name in subdirectories
                if name in declared_roots
                or (name not in SKIPPED_DIRECTORIES and not name.startswith("."))
            ]
            skipped = set(subdirectories) - set(kept)
            skipped_files = {name for name in names if name in SKIPPED_FILES}
            subdirectories[:] = kept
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
            if _has_control_character(name):
                audited.add(relative)
                findings.append(Finding(ascii(relative), 1, "unauditable", "control character in name"))
                continue
            audit(path, relative)
    for entrypoint in entrypoints:
        relative = PurePosixPath(entrypoint).as_posix()
        if relative in audited:
            continue
        if _has_control_character(relative):
            audited.add(relative)
            findings.append(Finding(ascii(relative), 1, "unauditable", "control character in name"))
        else:
            audit(root / relative, relative)
    # Skipped material that audited text points at, followed until nothing new is named.
    real_root = root.resolve()
    visited: set[Path] = set()
    while texts and (skipped or skipped_files):
        relative_from, text = texts.pop()
        for path in _referenced_skipped_files(
            real_root, relative_from, text, skipped, skipped_files, visited
        ):
            relative = path.relative_to(real_root).as_posix()
            if relative in audited:
                continue
            audited.add(relative)
            if _has_control_character(relative):
                findings.append(Finding(ascii(relative), 1, "unauditable", "control character in name"))
            elif path.is_symlink() and path.is_dir():
                findings.append(Finding(relative, 1, "unauditable", "symlinked directory"))
            else:
                audit(root / relative, relative)
    return sorted(findings)


def _referenced_skipped_files(
    real_root: Path,
    relative_from: str,
    text: str,
    skipped: set[str],
    skipped_files: set[str],
    visited: set[Path],
) -> Iterator[Path]:
    """Markdown files under a skipped root folder, or skipped root files, that ``text`` names
    by path, from the plugin root (``${CLAUDE_PLUGIN_ROOT}/docs/x.md``, ``docs/x.md``,
    ``README.md``) or from its own folder (``../../examples/``). A named folder yields every
    Markdown file below it, and each symlinked folder there, which the caller reports instead
    of following. ``visited`` holds the paths already looked at, so a file that names one
    folder many times stays cheap."""
    alternatives = []
    if skipped:
        folders = "|".join(re.escape(name) for name in sorted(skipped))
        alternatives.append(r"(?:" + folders + r")/[^\s)\]\"'`<>|;&,*]*")
    if skipped_files:
        root_files = "|".join(re.escape(name) for name in sorted(skipped_files))
        alternatives.append(r"(?:" + root_files + r")(?![\w-]|\.\w)")
    if not alternatives:
        return
    reference = re.compile(
        r"(?<![\w./-])(?P<prefix>\$\{?CLAUDE_PLUGIN_ROOT\}?/|(?:\.\.?/)*)"
        r"(?P<path>" + "|".join(alternatives) + r")"
    )
    named_roots = skipped | skipped_files
    here = (real_root / relative_from).parent
    for match in reference.finditer(text):
        path = match.group("path").rstrip(".:")
        bases = [real_root] if match.group("prefix").startswith("$") else []
        if match.group("prefix") and not bases:
            bases = [here / match.group("prefix")]
        elif not bases:
            bases = [here, real_root]
        for base in bases:
            target = Path(os.path.normpath(base / path))
            if target in visited or not target.is_relative_to(real_root) or target == real_root:
                continue
            visited.add(target)
            if target.relative_to(real_root).parts[0] not in named_roots:
                continue
            if target.is_file() and target.name.lower().endswith(_MARKDOWN):
                yield target
            elif target.is_dir():
                if target.is_symlink():
                    yield target
                    continue
                for directory, subdirectories, files in os.walk(target):
                    for name in list(subdirectories):
                        if (Path(directory) / name).is_symlink():
                            subdirectories.remove(name)
                            yield Path(directory) / name
                    for name in files:
                        if name.lower().endswith(_MARKDOWN):
                            yield Path(directory) / name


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

    try:
        merge_base = git("merge-base", base, "HEAD").strip()
    except subprocess.CalledProcessError as error:
        raise ValueError(
            f"no merge base with {base!r}; fetch it first (git fetch origin main), "
            "and unshallow a shallow clone"
        ) from error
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


def _read_lines(path: Path) -> list[str]:
    # Decoded and split as the audit read it: splitlines() also breaks on \f, \v and U+2028.
    try:
        text = _decode(path.read_bytes())
    except OSError:
        return []
    return text.split("\n") if text is not None else []


def _source_line(lines: list[str], finding: Finding) -> str:
    """The trimmed lines a finding spans, with those a trailing backslash continues it onto,
    joined by spaces, or "" when the file has no such line."""
    index = finding.line - 1
    if not 0 <= index < len(lines):
        return ""
    last = min(max(finding.last_line, finding.line), len(lines)) - 1
    joined = [line.strip() for line in lines[index : last + 1]]
    while joined[-1].endswith("\\") and last + 1 < len(lines):
        last += 1
        joined.append(lines[last].strip())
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

    excepted = {(name, rule, file) for name, rule, file, _ in exceptions}
    for name, folder in sorted(plugins.items()):
        sources: dict[str, list[str]] = {}
        for finding in audit_tree(root / folder, trusted_domains):
            if (name, finding.rule, finding.file) in excepted:
                if finding.file not in sources:
                    sources[finding.file] = _read_lines(root / folder / finding.file)
                line = _source_line(sources[finding.file], finding)
            else:
                line = ""
            key = (name, finding.rule, finding.file, line)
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
            message = f"{name}: stale {ALLOWLIST} entry, the plugin is not in the catalog"
            # The name comes from the allowlist, so it is escaped like any annotation.
            print(f"::error title=skill text audit::{_escape(message)}" if github else f"error: {message}")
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
        try:
            return audit_catalog(
                args.catalog, args.base, trusted, os.environ.get("GITHUB_ACTIONS") == "true"
            )
        except ValueError as error:
            print(f"error: {error}", file=sys.stderr)
            return 2
    if args.base is not None:
        parser.error("--base needs --catalog")
    findings = audit_tree(args.tree, trusted)
    for finding in findings:
        print(f"{finding.file}:{finding.line}: {finding.rule}: {finding.excerpt}")
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main())

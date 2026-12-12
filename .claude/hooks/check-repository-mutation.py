#!/usr/bin/env python3
"""Shared local guard for repository mutations used by Claude and Codex.

Reads a PreToolUse JSON payload from stdin. Exit 0 = allow, exit 2 = block.
Command splitting reuses the existing shell parser package in this directory.
"""

from __future__ import annotations

import os
import sys

EXIT_BLOCK = 2

# The hook directory must not participate in normal module resolution. Python
# puts the script directory first on sys.path; without this closure a sibling
# json.py/re.py can replace stdlib before policy evaluation. Sibling U2 modules
# are loaded explicitly by path below.
_HOOK_DIR = os.path.dirname(os.path.abspath(__file__))
_EXCLUDED_DIR = os.path.realpath(_HOOK_DIR)
sys.path[:] = [
    entry
    for entry in sys.path
    if os.path.realpath(entry or os.getcwd()) != _EXCLUDED_DIR
]

try:
    import importlib.util
    import json
    import posixpath
    import stat
    import re
    import subprocess
    from typing import Iterable, List, Sequence
    from urllib.parse import unquote, urlsplit
except Exception as exc:
    print(
        f"BLOCKED fail-secure: repository mutation guard import failed: {exc}",
        file=sys.stderr,
    )
    raise SystemExit(EXIT_BLOCK)


def _load_sibling(name: str):
    path = os.path.join(_HOOK_DIR, name + ".py")
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"shared mutation guard: cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


try:
    parser = _load_sibling("commit_command_classifier")
except Exception as exc:
    print(
        f"BLOCKED fail-secure: repository mutation parser package not loaded: {exc}",
        file=sys.stderr,
    )
    raise SystemExit(EXIT_BLOCK)

# Маршрут запуска git (на Windows — через Git Bash той же установки) грузится
# всегда, а не только на `nt`: модуль входит в замкнутое множество guard, и его
# отсутствие блокирует на любой ОС.
try:
    git_route = _load_sibling("git_bash_route")
except Exception as exc:
    print(
        f"BLOCKED fail-secure: repository mutation git route not loaded: {exc}",
        file=sys.stderr,
    )
    raise SystemExit(EXIT_BLOCK)

_PROTECTED = {"main", "master", "refs/heads/main", "refs/heads/master"}
_FORCE_FLAGS = {
    "-f", "--force", "--force-with-lease", "--mirror", "--all", "--branches",
    "--force-if-includes",
}
_EXEC_WRAPPERS = {"env", "command", "exec", "nohup", "sudo", "time"}
_SHELLS = {"bash", "rbash", "sh", "dash", "zsh"}
_GH_BUILTINS = {
    "alias", "api", "attestation", "auth", "browse", "cache", "codespace",
    "completion", "config", "extension", "gist", "gpg-key", "help", "issue",
    "label", "org", "pr", "project", "release", "repo", "run", "search",
    "secret", "ssh-key", "status", "variable", "workflow",
}
# Сам gh различает регистр у всех опций: `gh alias list --Help` он отвергает как
# неизвестный флаг. Сверка ниже эту строгость не повторяет — длинные написания
# по-прежнему приводятся к нижнему регистру, как было до правки ложных блоков:
# `--METHOD` gh отвергнет, а разбор здесь примет его за `--method`. Поведение
# оставлено прежним намеренно, менять его этот PR не берётся.
# Короткие однобуквенные сверяются точно, и вот почему: у них регистр несёт
# разный смысл (`-H` — заголовок, `-X` — метод; `-h` — справка, опции `-x` нет),
# поэтому слияние написаний сделало бы `gh api -h …` мягче, чем сейчас. Раньше к
# нижнему регистру приводилось слово целиком, и `-X`/`-H` не находились в наборе
# вовсе — отсюда и брался ложный блок на командах чтения.
_GH_API_VALUE_OPTIONS = {
    "-X", "--method", "-H", "--header", "-f", "--raw-field", "-F", "--field",
    "--input", "--cache", "--preview",
    # Опции вывода: значение потребляется как формат и запросом не является.
    "-q", "--jq", "-t", "--template",
}
# Написание `-X` сегодня блокируется целиком (его не было в наборе выше).
# Распознаётся ровно доказанный GET; любое другое значение остаётся блоком, но
# уже с причиной про метод. Длинное написание `--method` этой проверки НЕ
# получает: сегодня оно не-GET пропускает, и закрытие этого пробела — U2-u1zol.
_GH_API_PROVEN_GET_OPTIONS = {"-X"}
_GH_API_FLAG_OPTIONS = {"--paginate", "--slurp", "--silent", "--verbose", "--include"}
# P4 (план 2026-12-09-hook-false-blocks): опции, допустимые рядом с динамическим
# endpoint. Только вывод: ни метода, ни полей, ни тела, ни заголовков. Сверка точная.
_GH_API_GET_VALUE_OPTIONS = {"--jq", "-q", "--template", "-t"}
_GH_API_GET_VALUE_PREFIXES = ("--jq=", "--template=")
_GH_API_GET_FLAG_OPTIONS = {"--paginate", "--slurp", "--silent", "--include", "-i", "--verbose"}
# P6 (план v0.12, ADR §3.41): PATCH заголовка/описания PR. Ключи полей и точный endpoint.
_GH_PR_PATCH_FIELDS = {"title", "body"}
_GH_PR_PATCH_ENDPOINT = re.compile(r"repos/([A-Za-z0-9._-]+)/([A-Za-z0-9._-]+)/pulls/[1-9][0-9]*")
_GH_PR_PATCH_RUNTIME = ".overgate-runtime"
_GH_PR_NON_GET_REASON = (
    "метод не GET для pull request: guard пропускает только PATCH полей title/body "
    "литерального repos/<owner>/<repo>/pulls/<номер> прямым вызовом gh (ADR §3.41)"
)
_CWD_CHANGING_COMMANDS = {"cd", "pushd", "popd"}
_GH_API_DYNAMIC_HINT = (
    "endpoint с неквотированной переменной не доказан; "
    "заключи endpoint в двойные кавычки и не передавай метод/поля"
)
# Q4 (план P0, A5): отказ белого списка статического argv `gh api`.
_GH_API_DYNAMIC_ARGUMENT = "dynamic gh api argument cannot prove safety"
_GH_API_APPENDED_ARGV = (
    _GH_API_DYNAMIC_ARGUMENT + ": xargs/parallel appends argv to gh api from its input"
)
# Признаки метода и полей ищутся по словам, а не по подстроке (A2): `--jq 'test("-f")'`
# признаком не является. `-X GET` — тоже признак.
_GH_API_METHOD_FIELD_WORDS = {"-X", "--method", "-f", "-F", "--field", "--raw-field", "--input"}
_GH_API_METHOD_FIELD_PREFIXES = ("-X", "--method=", "-f", "-F", "--field=", "--raw-field=", "--input=")
_GH_API_HEADER_WORDS = {"-H", "--header"}
_GH_API_HEADER_PREFIXES = ("-H", "--header=")
_GH_API_FIELD_OPTIONS = {"-f", "-F", "--field", "--raw-field"}
_GIT_CONTEXT_ENV_NAMES = {"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_NAMESPACE"}
# Значения ниже Git исполняет сам (редактор, pager, ssh, credential helper,
# fsmonitor, внешний diff), поэтому командная строка — носитель команды.
# Литеральная защищённая мутация в таком значении блокируется на любом пути
# передачи; недоказуемое (динамическое) значение исполняемого ключа — fail-closed.
_GIT_EXEC_CONFIG_KEYS = {
    "core.editor", "core.pager", "core.sshcommand", "core.fsmonitor",
    "core.hookspath", "core.askpass", "core.gitproxy", "credential.helper",
    "diff.external", "sequence.editor", "gpg.program", "gpg.ssh.program",
}
# Ключи вида section.<name>.key с тем же смыслом: credential.<url>.helper,
# diff.<driver>.command, filter.<name>.clean/smudge/process, *tool.<tool>.cmd.
_GIT_EXEC_CONFIG_PATTERNS = {
    ("credential", "helper"), ("diff", "command"), ("diff", "textconv"),
    ("filter", "clean"), ("filter", "smudge"), ("filter", "process"),
    ("mergetool", "cmd"), ("difftool", "cmd"), ("merge", "driver"),
    ("remote", "uploadpack"), ("remote", "receivepack"), ("remote", "proxy"),
}
_GIT_EXEC_ENV_NAMES = {
    "GIT_EDITOR", "GIT_PAGER", "GIT_SSH", "GIT_SSH_COMMAND", "GIT_SEQUENCE_EDITOR",
    "GIT_EXTERNAL_DIFF", "GIT_ASKPASS", "GIT_PROXY_COMMAND", "GIT_CONFIG_PARAMETERS",
}
_GIT_CONFIG_VALUE_ENV = re.compile(r"^GIT_CONFIG_VALUE_(\d+)$")
# Mutation policy must distinguish real Git commands from configured aliases.
# The commit classifier intentionally excludes commit-producing commands from
# its fast-path allowlist; that narrower set must not be reused here.
_GUARD_BUILTIN_GIT_SUBCOMMANDS = parser._STABLE_BUILTIN_GIT_SUBCOMMANDS | {
    "am", "archive", "bisect", "bundle", "check-attr", "check-ignore",
    "check-mailmap", "cherry", "cherry-pick", "column", "commit",
    "commit-graph", "commit-tree", "count-objects", "credential", "diagnose",
    "diff-files", "diff-index", "diff-tree", "fast-export", "fast-import",
    "fetch-pack", "fmt-merge-msg", "format-patch", "fsck", "help", "hook",
    "index-pack", "interpret-trailers", "mailinfo", "mailsplit", "maintenance",
    "merge-base", "merge-file", "merge-index", "merge-tree", "mktag", "mktree",
    "multi-pack-index", "name-rev", "notes", "pack-objects", "pack-refs",
    "patch-id", "prune", "prune-packed", "range-diff", "read-tree", "repack",
    "replace", "rerere", "revert", "send-pack", "shortlog", "show-branch",
    "show-index", "sparse-checkout", "stripspace", "unpack-file",
    "unpack-objects", "update-server-info", "upload-archive", "upload-pack",
    "var", "verify-commit", "verify-pack", "verify-tag", "version", "whatchanged",
}
_PUSH_VALUE_OPTIONS = {"--repo", "--receive-pack", "--exec", "--push-option", "-o"}
# План push (2026-12-12-guard-push-dynamic-branch), R1/R2: отказ и подсказка агенту.
_PUSH_DYNAMIC_REASON = "dynamic git push refspec cannot prove protected branch safety"
# План og-pzl: отказ повторного вычисления недоказанного значения.
_INDIRECT_REASON = "re-evaluating expansion of unproven value cannot prove safety"
_PUSH_HEAD_HINT = "run `git push -u origin HEAD` as a separate call from a working branch"
# R4: `heads/<protected>` git дополняет до `refs/heads/<protected>`.
_PROTECTED_PUSH_SHORT = {"heads/main", "heads/master"}
# R2: допустимые перенаправления в сегментах команды с `HEAD`/`@` и push без refspec.
_REDIRECT_CHARS = set("<>&|0123456789")
# R1: квотированное значение опции push — только простое `"$NAME"` или `"${NAME}"`.
# Re-review PR #35, B5: дескриптор перенаправления — цифры или имя bash `{fd}`.
_REDIRECT_FD = re.compile(r"[0-9]+|\{[A-Za-z_][A-Za-z0-9_]*\}")
_SIMPLE_PARAMETER = re.compile(r"\$(?:[A-Za-z_][A-Za-z0-9_]*|\{[A-Za-z_][A-Za-z0-9_]*\})")
_PUSH_VALUE_PREFIXES = (
    "--repo=", "--receive-pack=", "--exec=", "--push-option=",
    "--signed=", "--recurse-submodules=",
)
_PUSH_FLAG_OPTIONS = {
    "-v", "--verbose", "-q", "--quiet", "--tags", "-n", "--dry-run", "--porcelain",
    "--thin", "-u", "--set-upstream", "--progress", "--prune", "--no-verify",
    "--follow-tags", "--atomic", "-4", "--ipv4", "-6", "--ipv6",
}
_MUTATION_WORDS = re.compile(
    r"(?i)(gh\s+pr\s+merge|mergePullRequest|enablePullRequestAutoMerge|"
    r"/pulls/[^\s/]+/merge|git\s+push|git/refs/heads/(?:main|master)|"
    r"refs/heads/(?:main|master))"
)


class GuardError(RuntimeError):
    pass


# Исходный текст участков под маркерами Q1 (маркер → текст) за один запуск guard.
# Маркер нужен только новым правилам Q2/Q4/Q5; прежние проверки по тексту слов (скан
# литералов носителя кода, литеральные правила gh) видят исходную запись, как до
# маркеров: иначе тело `"$(echo gh pr merge 1)"` в argv python/awk пропадало
# (Code Review 6f44bd5, B1).
_MARKER_ORIGINALS: dict[str, str] = {}


def _unmark(text: str) -> str:
    """Текст с исходными участками вместо маркеров (неизвестный маркер остаётся)."""

    return parser._DYNAMIC_MARKER.sub(
        lambda match: _MARKER_ORIGINALS.get(match.group(0), match.group(0)), text
    )


def _run_git(
    argv: Sequence[str], env: dict[str, str], cwd: str | None, purpose: str
) -> "subprocess.CompletedProcess[str]":
    """git с контекстом команды; на Windows — через Git Bash (git_bash_route)."""

    try:
        return git_route.run_git(argv, env=env, cwd=cwd)
    except git_route.RouteError as exc:
        raise GuardError(f"cannot {purpose}: {exc}") from exc


# Источники контекста, при недоступности которых `git config --get` молча
# отвечает «нет alias» (код 1). `-C` и `--work-tree` такого не делают: недоступный
# `-C` даёт 128, а рабочее дерево на набор alias не влияет.
_REPOSITORY_CONTEXT_ENV = ("GIT_DIR", "GIT_COMMON_DIR")


def _repository_context(context_args: Sequence[str], env: dict[str, str]) -> bool:
    if any(name in env for name in _REPOSITORY_CONTEXT_ENV):
        return True
    return any(word == "--git-dir" or word.startswith("--git-dir=") for word in context_args)


def _require_repository_context(
    context_args: Sequence[str], env: dict[str, str], cwd: str | None, subcommand: str
) -> None:
    """Явный репозиторный контекст, который git не открывает, — блок (fail-closed)."""

    if not _repository_context(context_args, env):
        return
    probe = _run_git([*context_args, "rev-parse", "--git-dir"], env, cwd,
                     f"inspect git repository context for alias {subcommand}")
    if probe.returncode != 0:
        raise GuardError(
            f"git cannot open the explicit repository context (--git-dir/GIT_DIR/"
            f"GIT_COMMON_DIR) for alias lookup of {subcommand}: rev-parse exit {probe.returncode}"
        )


def _basename(value: str) -> str:
    name = os.path.basename(value.rstrip("/\\")).lower()
    return name[:-4] if name.endswith(".exe") else name


def _payload_command(raw: str) -> str:
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise GuardError("payload is not a JSON object")
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        raise GuardError("tool_input is missing")
    command = tool_input.get("command")
    if not isinstance(command, str):
        raise GuardError("tool_input.command is missing or not a string")
    return command


def _current_branch() -> str | None:
    try:
        proc = subprocess.run(
            ["git", "branch", "--show-current"],
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            # CP-4: вывод git — строгий UTF-8, а не ANSI code page Windows: кириллица в
            # имени ветки не даёт ложного блока, невалидный UTF-8 — блок.
            text=True,
            encoding="utf-8",
            errors="strict",
            timeout=2,
        )
    except UnicodeDecodeError as exc:
        raise GuardError("current branch name from git is not valid UTF-8") from exc
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.stdout.strip() if proc.returncode == 0 else None


def _is_protected_ref(token: str) -> bool:
    raw = token.strip().lstrip("+")
    if raw in _PROTECTED:
        return True
    if ":" in raw:
        return raw.rsplit(":", 1)[1] in _PROTECTED
    return False


def _is_protected_push_ref(token: str) -> bool:
    """R4: refspec push в защищённую ветку, включая `heads/<protected>` (fail-closed)."""

    if _is_protected_ref(token):
        return True
    raw = token.strip().lstrip("+")
    target = raw.rsplit(":", 1)[1] if ":" in raw else raw
    return target in _PROTECTED_PUSH_SHORT


def _push_ref_is_head(token: str) -> bool:
    """R2: `HEAD`, `@` или `HEAD:`/`@:` с пустым dst — текущая ветка (регистр `HEAD` любой)."""

    source, separator, destination = token.partition(":")
    if separator and destination:
        return False
    return source in ("HEAD", "@")


def _push_ref_case_head(token: str) -> bool:
    """Re-review PR #35, B6: src, отличный от `HEAD` только регистром (`head`, `Head`).

    На Linux это отдельная ссылка (`.git/head` бывает symref на `main`), на ФС без учёта
    регистра — сам `HEAD`. Подставлять текущую ветку нельзя: отказ (fail-closed).
    """

    source = token.lstrip("+").partition(":")[0]
    return source.lower() == "head" and source != "HEAD"


def _git_context_assignment(word: str) -> bool:
    if not parser._ASSIGNMENT.match(word):
        return False
    name = word.split("=", 1)[0]
    return name.startswith("GIT_CONFIG_") or name in _GIT_CONTEXT_ENV_NAMES


def _leading_git_context_override(words: Sequence[str]) -> bool:
    for word in words:
        if word in parser._CONTROL_PREFIXES:
            continue
        if parser._ASSIGNMENT.match(word):
            if _git_context_assignment(word):
                return True
            continue
        break
    return False


def _is_git_exec_config_key(key: str) -> bool:
    lowered = key.lower()
    if lowered in _GIT_EXEC_CONFIG_KEYS:
        return True
    parts = lowered.split(".")
    return len(parts) >= 3 and (parts[0], parts[-1]) in _GIT_EXEC_CONFIG_PATTERNS


def _check_git_config_value(key: str, value: str) -> None:
    """Значение не-alias конфигурации Git проверяется как литеральный носитель."""

    if _embedded_mutation_candidate(value):
        raise GuardError(f"git config {key} value contains protected repository mutation")
    if _is_git_exec_config_key(key) and parser._is_dynamic(value):
        raise GuardError(f"dynamic git config {key} value cannot prove safety")


def _check_git_config_spec(config: str) -> None:
    """Проверить `-c key[=value]`, не являющийся alias."""

    key, separator, value = config.partition("=")
    if not key or parser._is_dynamic(key):
        raise GuardError("dynamic git config option cannot prove safety")
    if separator:
        _check_git_config_value(key, value)


def _check_git_config_env(spec: str, environment: dict[str, str]) -> None:
    """`--config-env key=NAME` для не-alias ключа: значение берётся из окружения."""

    key, separator, name = spec.partition("=")
    if not separator or not key or not name or parser._is_dynamic(spec):
        raise GuardError("dynamic git --config-env cannot prove safety")
    if name in environment:
        _check_git_config_value(key, environment[name])
    elif _is_git_exec_config_key(key):
        raise GuardError(f"git --config-env {key} value cannot be resolved")


def _check_git_env_assignments(assignments: dict[str, str]) -> None:
    """Явные присваивания окружения Git — те же носители, что и `-c`."""

    for name, value in assignments.items():
        if name in _GIT_EXEC_ENV_NAMES:
            if _embedded_mutation_candidate(value):
                raise GuardError(f"git environment {name} contains protected repository mutation")
            if parser._is_dynamic(value):
                raise GuardError(f"dynamic git environment {name} cannot prove safety")
            continue
        match = _GIT_CONFIG_VALUE_ENV.match(name)
        if not match:
            continue
        key = assignments.get(f"GIT_CONFIG_KEY_{match.group(1)}")
        if key is None or parser._is_dynamic(key):
            # Ключ не виден в команде: значение может относиться к любому ключу.
            if _embedded_mutation_candidate(value) or parser._is_dynamic(value):
                raise GuardError(f"git environment {name} cannot prove safety")
            continue
        if key.lower().startswith("alias."):
            continue  # alias разбирается маршрутом разрешения alias
        _check_git_config_value(key, value)


def _leading_assignments(words: Sequence[str]) -> dict[str, str]:
    """Capture shell-prefix assignments so Git alias lookup sees command context."""

    result: dict[str, str] = {}
    for word in words:
        if word in parser._CONTROL_PREFIXES:
            continue
        if parser._ASSIGNMENT.match(word):
            name, value = word.split("=", 1)
            result[name] = value
            continue
        break
    return result


def _env_assignment(word: str) -> tuple[str, str] | None:
    """Присваивание по семантике env(1): любое слово `ИМЯ=значение` до команды.

    env(1), в отличие от shell-префикса, не требует имени-идентификатора: `A%B=1` и
    `BASH_FUNC_x%%=…` — присваивания, а команда начинается после них (CP-6).
    Неразбираемое имя (пустое, динамическое) — fail-closed.
    """

    name, separator, value = word.partition("=")
    if not separator:
        return None
    if not name:
        raise GuardError("env assignment with empty name cannot prove safety")
    if parser._is_dynamic(name):
        raise GuardError("dynamic env assignment name cannot prove safety")
    return name, value


def _unwrap_env(
    arguments: Sequence[str], inherited_env: dict[str, str], cwd: str | None,
) -> tuple[List[str], bool, dict[str, str], str | None]:
    """Return env nested command, Git-context flag, and explicit assignments."""

    expanded = list(arguments)
    context_override = False
    env_updates = dict(inherited_env)
    explicit_assignments: dict[str, str] = {}
    env_cwd = cwd
    options_done = False
    index = 0
    while index < len(expanded):
        word = expanded[index]
        # Слово с ведущим `-` до `--` — опция env (неизвестная — отказ ниже); после
        # `--` и для прочих слов действует правило присваивания env(1).
        if options_done or not word.startswith("-") or word == "-":
            assignment = _env_assignment(word)
            if assignment is None:
                break
            name, value = assignment
            if _git_context_assignment(word) and parser._is_dynamic(value):
                raise GuardError("dynamic env Git context")
            env_updates[name] = value
            explicit_assignments[name] = value
            context_override = context_override or _git_context_assignment(word)
            index += 1
            continue
        if word == "--":
            options_done = True
            index += 1
            continue
        if parser._is_dynamic(word):
            raise GuardError("dynamic env option")
        if word in ("-S", "--split-string"):
            if index + 1 >= len(expanded):
                raise GuardError("env split-string missing value")
            split = parser._split_env_string(expanded[index + 1])
            if split is None:
                raise GuardError("dynamic env split-string")
            expanded = expanded[:index] + split + expanded[index + 2 :]
            continue
        if word.startswith("--split-string="):
            split = parser._split_env_string(word.split("=", 1)[1])
            if split is None:
                raise GuardError("dynamic env split-string")
            expanded = expanded[:index] + split + expanded[index + 1 :]
            continue
        if word in ("-u", "--unset", "-C", "--chdir"):
            if index + 1 >= len(expanded):
                raise GuardError(f"env option {word} missing value")
            value = expanded[index + 1]
            consumed = 2
        elif word.startswith(("--unset=", "--chdir=")):
            word, value = word.split("=", 1)
            consumed = 1
        elif word in ("-i", "--ignore-environment", "-0", "--null", "-v", "--debug") or (
            word.startswith("-") and set(word[1:]).issubset({"i", "0", "v"})
        ):
            if word == "--ignore-environment" or (not word.startswith("--") and "i" in word):
                env_updates.clear()
                context_override = True
            index += 1
            continue
        else:
            raise GuardError(f"unknown env option: {word}")
        if parser._is_dynamic(value):
            raise GuardError("dynamic env context option")
        if word in {"-u", "--unset"}:
            env_updates.pop(value, None)
        else:
            env_cwd = os.path.abspath(os.path.join(env_cwd or os.getcwd(), value))
        context_override = True
        index += consumed
    _check_git_env_assignments(explicit_assignments)
    return expanded[index:], context_override, env_updates, env_cwd


def _push_refspecs(tail: Sequence[str]) -> List[str]:
    """Resolve push repository/options enough to identify every refspec fail-closed."""

    positionals, explicit_repo = _push_positionals(tail)
    # Without --repo, Git's first positional is the repository. With --repo,
    # every positional is a refspec and none may be silently dropped.
    return positionals if explicit_repo else positionals[1:]


def _push_positionals(tail: Sequence[str]) -> tuple[List[str], bool]:
    """Позиционные аргументы `git push` и признак явного `--repo`."""

    explicit_repo = False
    positionals: List[str] = []
    index = 0
    while index < len(tail):
        word = tail[index]
        lower = word.lower()

        if word == "--":
            positionals.extend(tail[index + 1 :])
            break

        if lower == "--repo":
            if index + 1 >= len(tail):
                raise GuardError("git push --repo missing repository")
            explicit_repo = True
            index += 2
            continue
        if lower.startswith("--repo="):
            if not word.split("=", 1)[1]:
                raise GuardError("git push --repo has empty repository")
            explicit_repo = True
            index += 1
            continue

        if lower in _PUSH_VALUE_OPTIONS:
            if index + 1 >= len(tail):
                raise GuardError(f"git push option {word} missing value")
            index += 2
            continue
        if lower.startswith(_PUSH_VALUE_PREFIXES):
            index += 1
            continue

        if lower in _FORCE_FLAGS or lower.startswith("--force-with-lease="):
            index += 1
            continue
        if lower in _PUSH_FLAG_OPTIONS or lower in {"--delete", "-d"}:
            index += 1
            continue

        if word.startswith("-"):
            raise GuardError(f"unknown git push option: {word}")

        positionals.append(word)
        index += 1

    return positionals, explicit_repo


def _push_simple_quoted_parameter(value: str) -> bool:
    """R1: значение — ровно одно квотированное `"$NAME"`/`"${NAME}"` без операторов."""

    markers = parser._dynamic_markers(value)
    if len(markers) != 1:
        return False
    start, end, kind, quoted = markers[0]
    if start != 0 or end != len(value) or not quoted or kind != parser.DYNAMIC_PARAMETER:
        return False
    return bool(_SIMPLE_PARAMETER.fullmatch(_MARKER_ORIGINALS.get(value, "")))


def _push_word_splits(word: str, quotes: Sequence[str] | None) -> bool:
    """R1: неквотированная динамика (кроме арифметики), glob или brace — слова добавятся."""

    if any(
        kind != parser.DYNAMIC_ARITHMETIC and not quoted
        for _, _, kind, quoted in parser._dynamic_markers(word)
    ):
        return True
    return _active_pattern(word, quotes)


def _push_dynamic_error(detail: str) -> GuardError:
    return GuardError(f"{_PUSH_DYNAMIC_REASON}: {detail}; {_PUSH_HEAD_HINT}")


def _push_require_static(tail: Sequence[str], shape: Sequence | None) -> None:
    """R1: значение ветки и remote в argv `git push` должно быть доказуемо.

    - позиционный аргумент (remote или refspec) с динамикой любого вида — отказ;
    - неквотированная динамика (кроме арифметики), glob или brace в любом слове, включая
      значение опции, — отказ: word splitting добавляет remote и refspec;
    - квотированное значение опции — только простое `"$NAME"`/`"${NAME}"`; `--repo` —
      позиция remote, его значение только литеральное;
    - `--receive-pack`/`--exec` git выполняет через shell — отказ в любой форме.
    """

    shape = _shape_suffix(shape, tail)
    positional_only = False
    index = 0
    while index < len(tail):
        word = tail[index]
        quotes = _word_quotes(shape, index, word)
        lower = word.lower()
        if _push_word_splits(word, quotes):
            raise _push_dynamic_error(f"word {_display_word(word)} may split into several words")
        if not positional_only:
            if lower in ("--receive-pack", "--exec") or lower.startswith(("--receive-pack=", "--exec=")):
                raise _push_dynamic_error(f"{word.split('=', 1)[0]} runs a command through the shell")
            if word == "--":
                positional_only = True
                index += 1
                continue
            if lower in _PUSH_VALUE_OPTIONS:
                if index + 1 < len(tail):
                    value = tail[index + 1]
                    if _push_word_splits(value, _word_quotes(shape, index + 1, value)):
                        raise _push_dynamic_error(f"option value {word} {_display_word(value)}")
                    _push_require_static_value(lower, value, word)
                index += 2
                continue
            if lower.startswith(_PUSH_VALUE_PREFIXES):
                name, _, value = word.partition("=")
                _push_require_static_value(name.lower(), value, word)
                index += 1
                continue
            if word.startswith("-"):
                if parser._dynamic_markers(word):
                    raise _push_dynamic_error(f"option {_display_word(word)}")
                index += 1
                continue
        if parser._dynamic_markers(word):
            raise _push_dynamic_error(f"positional argument {_display_word(word)}")
        index += 1


def _push_require_static_value(option: str, value: str, shown: str) -> None:
    if not parser._dynamic_markers(value):
        return
    if option != "--repo" and _push_simple_quoted_parameter(value):
        return
    raise _push_dynamic_error(f"option value {_display_word(shown)}")


def _is_redirect_operator(word: str) -> bool:
    """Слово-оператор перенаправления токенизатора: `>`, `>>`, `>&`, `&>`, `>|`, `<`,
    `<>`, `<<`, `<<<` (цифра дескриптора — отдельное слово)."""

    return bool(word) and any(char in "<>" for char in word) and set(word) <= set("<>&|")


def _strip_segment_redirects(
    segment: Sequence[str], raw_words: Sequence | None, shape_words: Sequence | None
) -> tuple[List[str], Sequence | None, Sequence | None]:
    """Re-review PR #35, B7 (og-7zb): перенаправление в любом месте сегмента bash убирает
    из argv, и guard снимает его до разбора команды (git, gh, обёртки).

    Снимаются оператор, его цель (в том числе динамическая: `>"$f"` — не аргумент) и
    дескриптор перед ним (`N` или `{имя}`). Оператор в кавычках или после `\\` — слово
    argv, поэтому нужен контекст кавычек; без него сегмент с оператором не доказуем.
    """

    words = list(segment)
    if not any(_is_redirect_operator(word) for word in words):
        return words, raw_words, shape_words
    if shape_words is None or len(shape_words) != len(words):
        # Без контекста кавычек оператор в кавычках неотличим от перенаправления. Для
        # сегмента с git/gh это недоказуемо (fail-closed); прочие сегменты — как прежде.
        if any(_basename(word) in {"git", "gh"} for word in words):
            raise GuardError("redirection in a git/gh segment whose quoting cannot be proven")
        return words, raw_words, shape_words
    unquoted = parser.shell_grammar.QUOTE_NONE

    def active(index: int) -> bool:
        quotes = shape_words[index].quotes
        return len(quotes) == len(words[index]) and all(quote == unquoted for quote in quotes)

    kept: List[int] = []
    index = 0
    while index < len(words):
        if _is_redirect_operator(words[index]) and active(index):
            if kept and _REDIRECT_FD.fullmatch(words[kept[-1]]) and active(kept[-1]):
                kept.pop()
            index += 2
            continue
        kept.append(index)
        index += 1

    def pick(items: Sequence | None) -> Sequence | None:
        return None if items is None else [items[position] for position in kept]

    return [words[position] for position in kept], pick(raw_words), pick(shape_words)


def _push_strip_redirects(tail: Sequence[str]) -> List[str]:
    """Code Review PR #35, B1: перенаправление и его цель bash убирает из argv git.

    Иначе `git push origin 2>&1` выглядел как push с refspec `2`, `>&`, `1`, и проверка
    текущей ветки для push без refspec не выполнялась. Цифра перед оператором считается
    номером дескриптора: так refspec только пропадает, и решение «refspec пуст»
    принимается строже (fail-closed).
    """

    result: List[str] = []
    index = 0
    while index < len(tail):
        word = tail[index]
        if any(char in "<>" for char in word) and set(word) <= _REDIRECT_CHARS:
            if result and _REDIRECT_FD.fullmatch(result[-1]):
                result.pop()
            index += 2
            continue
        result.append(word)
        index += 1
    return result


def _push_has_unquoted_multiword(tail: Sequence[str]) -> bool:
    """Q2/R3, R3b: неквотированная динамика любого вида, кроме арифметики (она даёт
    одно слово), — неизвестное число слов argv."""

    return any(
        kind != parser.DYNAMIC_ARITHMETIC and not quoted
        for word in tail
        for _, _, kind, quoted in parser._dynamic_markers(word)
    )


def _git_invocation(
    words: Sequence[str],
    depth: int = 0,
    context_override: bool = False,
    alias_context_args: Sequence[str] = (),
    env_overrides: dict[str, str] | None = None,
    git_cwd: str | None = None,
) -> tuple[str | None, List[str], tuple[str, List[str]] | None, bool]:
    """Resolve Git global options and inline aliases before policy checks.

    This mirrors the alias-aware parsing already used by the commit classifier,
    so `git -c alias.x='push origin main' x` cannot bypass the mutation guard.
    Returns (subcommand, tail, shell_alias_payload, context_changed).
    """

    if depth > 8:
        raise GuardError("git alias expansion is too deep")
    args = list(words)
    aliases: dict[str, str] = {}
    unknown_aliases: set[str] = set()
    context_changed = context_override
    alias_context = list(alias_context_args)
    effective_env = dict(os.environ if env_overrides is None else env_overrides)
    index = 0
    while index < len(args):
        word = args[index]
        if parser._is_dynamic(word):
            raise GuardError("dynamic git global option/subcommand")
        if word == "--":
            index += 1
            break

        config, consumed = parser._git_config_value(
            word, args[index + 1] if index + 1 < len(args) else None
        )
        if consumed:
            if config is None:
                raise GuardError("invalid git -c option")
            alias = parser._alias_from_config(config)
            if alias:
                name, value = alias
                aliases[name] = value
                if parser._is_dynamic(value):
                    unknown_aliases.add(name)
            else:
                # Не-alias значение — литеральный носитель (core.editor и т.п.).
                _check_git_config_spec(config)
                # Includes/includeIf and other config can alter alias resolution.
                context_changed = True
            alias_context.extend(args[index : index + consumed])
            index += consumed
            continue

        if word == "--config-env" or word.startswith("--config-env="):
            if word == "--config-env":
                if index + 1 >= len(args):
                    raise GuardError("git --config-env missing value")
                config_env = args[index + 1]
                consumed = 2
            else:
                config_env = word.split("=", 1)[1]
                consumed = 1
            alias_name = parser._alias_from_config_env(config_env)
            if alias_name:
                unknown_aliases.add(alias_name)
            else:
                _check_git_config_env(config_env, effective_env)
            context_changed = True
            alias_context.extend(args[index : index + consumed])
            index += consumed
            continue

        # `-h` доказан безопасным только терминально: `git -h <подкоманда>`
        # ведёт себя как `git help <подкоманда>` и запускает просмотрщик справки
        # из конфигурации. Форма с остатком падает ниже в отказ по неизвестной
        # глобальной опции — как и до этой правки (Code Review, BLOCKER 1).
        if word == "-h" and index + 1 >= len(args):
            alias_context.append(word)
            index += 1
            continue
        if word in parser._GIT_NO_VALUE_OPTIONS:
            alias_context.append(word)
            index += 1
            continue
        if word in parser._GIT_VALUE_OPTIONS:
            if index + 1 >= len(args):
                raise GuardError(f"git option {word} missing value")
            if word in {"-C", "--git-dir", "--work-tree", "--namespace"}:
                context_changed = True
            if parser._is_dynamic(args[index + 1]):
                raise GuardError("dynamic git context option")
            alias_context.extend(args[index : index + 2])
            index += 2
            continue
        if word.startswith(parser._GIT_VALUE_PREFIXES):
            if word.startswith(("-C", "--git-dir=", "--work-tree=", "--namespace=")):
                context_changed = True
            alias_context.append(word)
            index += 1
            continue
        if word == "--exec-path":
            index += 1
            continue
        if word.startswith("-"):
            # Unknown global option: do not silently reinterpret the next token.
            raise GuardError(f"unknown git global option: {word}")
        break

    if index >= len(args):
        return None, [], None, context_changed

    subcommand = args[index]
    tail = args[index + 1 :]
    if subcommand in unknown_aliases:
        raise GuardError(f"git alias {subcommand} value is dynamic")
    if subcommand in aliases:
        expansion = aliases[subcommand]
        if expansion.startswith("!"):
            suffix = " ".join(tail)
            return None, [], (expansion[1:] + ((" " + suffix) if suffix else ""), alias_context), context_changed
        expanded = parser._tokenize(expansion)
        if expanded is None:
            raise GuardError(f"git alias {subcommand} cannot be tokenized")
        return _git_invocation(
            expanded + tail,
            depth + 1,
            context_changed,
            alias_context,
            effective_env,
            git_cwd,
        )

    # A pre-existing local/global/system alias is not visible in argv. Query it
    # only for names that are not stable builtins; aliases cannot shadow Git
    # builtins. This closes `git land` -> `!gh pr merge ...` without blocking
    # optional external git-* commands that are not aliases.
    normalized = subcommand.lower()
    if normalized not in _GUARD_BUILTIN_GIT_SUBCOMMANDS:
        lookup_env = effective_env
        # Код 1 lookup означает «нет alias» только для репозитория, который git
        # открыл: иначе недоступный --git-dir/GIT_DIR/GIT_COMMON_DIR прятал alias.
        _require_repository_context(alias_context, lookup_env, git_cwd, subcommand)
        alias_proc = _run_git(
            [*alias_context, "config", "--get", f"alias.{subcommand}"],
            lookup_env, git_cwd, f"inspect git alias {subcommand}",
        )
        if alias_proc.returncode == 0:
            expansion = alias_proc.stdout.rstrip("\r\n")
            if not expansion:
                raise GuardError(f"git alias {subcommand} is empty")
            if expansion.startswith("!"):
                suffix = " ".join(tail)
                return None, [], (expansion[1:] + ((" " + suffix) if suffix else ""), alias_context), context_changed
            expanded = parser._tokenize(expansion)
            if expanded is None:
                raise GuardError(f"configured git alias {subcommand} cannot be tokenized")
            return _git_invocation(
                expanded + tail,
                depth + 1,
                context_changed,
                alias_context,
                effective_env,
                git_cwd,
            )
        if alias_proc.returncode not in (1,):
            raise GuardError(
                f"git config lookup for alias {subcommand} failed with {alias_proc.returncode}"
            )

    return normalized, tail, None, context_changed


def _git_shell_context(
    context_args: Sequence[str], env: dict[str, str], cwd: str | None
) -> tuple[dict[str, str], str]:
    # Git запускает !alias из корня рабочего дерева; -c наследуется через
    # GIT_CONFIG_PARAMETERS, а -C не должен повторно применяться в дочернем git.
    effective_env = dict(env)
    base_cwd = cwd or os.getcwd()
    # `-C` применяет сам git (аргументами rev-parse), а не склейка путей в Python:
    # на Windows путь Git Bash (`/d/...`) понимает только маршрут git_bash_route.
    chdir_args: List[str] = []
    index = 0
    while index < len(context_args):
        word = context_args[index]
        config, consumed = parser._git_config_value(
            word, context_args[index + 1] if index + 1 < len(context_args) else None
        )
        if word == "--config-env" or word.startswith("--config-env="):
            spec = context_args[index + 1] if word == "--config-env" else word.split("=", 1)[1]
            consumed = 2 if word == "--config-env" else 1
            key, separator, name = spec.partition("=")
            if not separator or name not in effective_env or parser._is_dynamic(name):
                raise GuardError("cannot resolve git --config-env for shell alias")
            config = key + "=" + effective_env[name]
        if consumed:
            if config is None:
                raise GuardError("invalid inherited git config")
            quoted = "'" + config.replace("'", "'\\''") + "'"
            effective_env["GIT_CONFIG_PARAMETERS"] = (
                effective_env.get("GIT_CONFIG_PARAMETERS", "") + " " + quoted
            ).strip()
            index += consumed
            continue
        if word in parser._GIT_VALUE_OPTIONS:
            value = context_args[index + 1]
            index += 2
        elif word.startswith("-C"):
            word, value = "-C", word[2:]
            index += 1
        elif "=" in word:
            word, value = word.split("=", 1)
            index += 1
        else:
            index += 1
            continue
        if parser._is_dynamic(value):
            raise GuardError("dynamic git context for shell alias")
        if word == "-C":
            if value:
                chdir_args.extend(["-C", value])
        elif word in {"--git-dir", "--work-tree", "--namespace"}:
            name = {"--git-dir": "GIT_DIR", "--work-tree": "GIT_WORK_TREE", "--namespace": "GIT_NAMESPACE"}[word]
            effective_env[name] = value

    def inspect(*arguments: str) -> str:
        proc = _run_git([*chdir_args, "rev-parse", *arguments], effective_env, base_cwd,
                        "establish git shell alias working directory")
        if proc.returncode != 0 or not proc.stdout.strip():
            raise GuardError("cannot establish git shell alias working directory")
        return proc.stdout.rstrip("\r\n")

    # Явные относительные пути должны сохранить смысл после перехода в корень:
    # git сам приводит их к абсолютным относительно каталога после `-C`.
    if "GIT_DIR" in effective_env:
        effective_env["GIT_DIR"] = inspect("--absolute-git-dir")
    if "GIT_COMMON_DIR" in effective_env:
        effective_env["GIT_COMMON_DIR"] = inspect("--path-format=absolute", "--git-common-dir")
    if "GIT_WORK_TREE" in effective_env:
        effective_env["GIT_WORK_TREE"] = inspect("--show-toplevel")
    shell_cwd = inspect("--absolute-git-dir") if inspect("--is-bare-repository") == "true" else inspect("--show-toplevel")
    return effective_env, shell_cwd


def _check_git(
    args: Sequence[str],
    context_override: bool = False,
    env_overrides: dict[str, str] | None = None,
    git_cwd: str | None = None,
    depth: int = 0,
    *,
    head_push_allowed: bool = False,
    shape_words: Sequence | None = None,
) -> str | None:
    environment = dict(os.environ if env_overrides is None else env_overrides)
    # CP-6: GIT_CONFIG подменяет файл только для `git config` (и для lookup guard), а
    # `git <alias>` разрешает alias без него. Проверка идёт дважды — по реальной
    # семантике (без GIT_CONFIG) и в прежнем окружении; блок, если блокирует любая.
    # Имя сравнивается без учёта регистра: окружение Windows регистронезависимо.
    config_names = [name for name in environment if name.upper() == "GIT_CONFIG"]
    if not config_names:
        return _check_git_once(args, context_override, environment, git_cwd, depth,
                               head_push_allowed=head_push_allowed, shape_words=shape_words)
    real_environment = {
        name: value for name, value in environment.items() if name not in config_names
    }
    for variant in (real_environment, environment):
        reason = _check_git_once(args, context_override, variant, git_cwd, depth,
                                 head_push_allowed=head_push_allowed, shape_words=shape_words)
        if reason:
            return reason
    return None


def _check_git_once(
    args: Sequence[str],
    context_override: bool,
    environment: dict[str, str],
    git_cwd: str | None,
    depth: int,
    *,
    head_push_allowed: bool = False,
    shape_words: Sequence | None = None,
) -> str | None:
    subcommand, tail, shell_alias, context_changed = _git_invocation(
        args,
        context_override=context_override,
        env_overrides=environment,
        git_cwd=git_cwd,
    )
    if shell_alias is not None:
        shell_env, shell_cwd = _git_shell_context(shell_alias[1], dict(environment), git_cwd)
        return _check_command(shell_alias[0], git_env=shell_env, git_cwd=shell_cwd,
                              git_context_override=context_changed, depth=depth + 1, alias_shell=True)
    if subcommand == "push":
        lowered = [item.lower() for item in tail]
        if any(item in _FORCE_FLAGS or item.startswith("--force-with-lease=") for item in lowered):
            return "force/mirror/all push is forbidden for AI agents"
        if any(item.startswith("+") for item in tail if item != "+"):
            return "force refspec push is forbidden for AI agents"
        if "--delete" in lowered or "-d" in lowered:
            return "remote branch deletion is forbidden for AI agents"
        # R1 проверяет argv как его видит токенизатор, с контекстом кавычек; разбор
        # refspec ниже — без перенаправлений (Code Review PR #35, B1).
        argv_tail = tail
        tail = _push_strip_redirects(tail)
        positionals, explicit_repo = _push_positionals(tail)
        refspecs = _push_refspecs(tail)
        # B2: первый позиционный аргумент git берёт как repository даже при `--repo`, и
        # refspec — остальные. Оба разбора проверяются (fail-closed).
        refspec_variants = [refspecs] + ([positionals[1:]] if explicit_repo else [])
        # Q2/R3, R3b (план P0): при неквотированной динамике (кроме арифметики) число
        # слов неизвестно (`-o $(echo 1 origin) HEAD:main`, `-o $X HEAD:main`), и первый
        # литеральный позиционный аргумент remote не считается: проверяется каждый.
        candidates = refspecs
        if _push_has_unquoted_multiword(tail):
            candidates = _push_positionals(tail)[0]
        # Empty-source refspec deletes a remote ref: `:branch` is equivalent
        # to `--delete branch`. This remains true when repository is supplied
        # through `--repo[=]` and the first positional is already a refspec.
        if any(token.startswith(":") and len(token) > 1 for token in candidates):
            return "remote branch deletion refspec is forbidden for AI agents"
        # B3: шаблонный (`refs/heads/*:refs/heads/*`) и matching (`:`) refspec отправляют
        # все ветки, как `--all`/`--branches`.
        if any("*" in token or token.lstrip("+") == ":" for token in candidates):
            return "pattern or matching refspec push is forbidden for AI agents"
        for token in candidates:
            if _is_protected_push_ref(token):
                return f"direct update of protected branch via git push is forbidden: {token}"
        # R1 (план push): значение remote/refspec, известное только при запуске, не
        # доказано. Прежние литеральные причины выше сохраняются.
        _push_require_static(argv_tail, shape_words)
        if any(_push_ref_case_head(token) for token in refspecs):
            raise _push_dynamic_error("refspec differs from HEAD only by letter case")
        head_refs = [token for token in refspecs if _push_ref_is_head(token)]
        no_refspec = any(not variant for variant in refspec_variants)
        if head_refs or no_refspec:
            if context_changed and no_refspec:
                return "git push under overridden git context cannot prove protected-branch safety"
            # R2: ветку guard читает в своём каталоге до запуска команды. Доказательство —
            # отдельный литеральный `git push` (соседи только git add/commit/status).
            if not head_push_allowed or context_changed:
                raise _push_dynamic_error(
                    "HEAD/@ or push without refspec is provable only as a standalone literal "
                    "`git push` (neighbours: literal git add/commit/status)"
                )
            branch = _current_branch()
            if not branch:
                raise _push_dynamic_error("current branch cannot be read (detached HEAD?)")
            if branch.lower() in {"main", "master"}:
                if head_refs:
                    return (
                        "direct update of protected branch via git push is forbidden: "
                        f"{head_refs[0]} ({branch})"
                    )
                return "git push from protected branch is forbidden for AI agents"
    if subcommand == "update-ref" and any(_is_protected_ref(item) for item in tail):
        return "local protected ref mutation is forbidden for AI agents"
    # Code Review PR #35, B4: ветка-символическая ссылка на защищённую ветку
    # (`git symbolic-ref refs/heads/alias refs/heads/main && git push origin alias`) —
    # push такой ветки git отправляет в её цель. `HEAD` — обычное переключение ветки.
    if subcommand == "symbolic-ref":
        operands = _symbolic_ref_operands(tail)
        if (
            len(operands) >= 2
            and operands[0] != "HEAD"
            and _is_protected_push_ref(operands[1])
        ):
            return "local protected ref mutation is forbidden for AI agents"
    return None


def _symbolic_ref_operands(tail: Sequence[str]) -> List[str]:
    """Операнды `git symbolic-ref` без опций (`-m <причина>` занимает значение)."""

    operands: List[str] = []
    index = 0
    while index < len(tail):
        word = tail[index]
        if word == "--":
            operands.extend(tail[index + 1 :])
            break
        if word == "-m":
            index += 2
            continue
        if word.startswith("-"):
            index += 1
            continue
        operands.append(word)
        index += 1
    return operands


def _gh_subcommand(args: Sequence[str]) -> tuple[str | None, List[str]]:
    """Normalize gh persistent options before evaluating command semantics.

    Cobra persistent options such as `-R/--repo` may appear before the root
    subcommand, between nested subcommands, or after them. Strip only the
    persistent options we understand from the entire argv, while preserving
    command-specific options such as `api -X PUT`. Unknown *leading* global
    options still fail closed instead of silently hiding the real subcommand.
    """

    subcommand, positions = _gh_subcommand_positions(args)
    return subcommand, [args[position] for position in positions]


def _gh_subcommand_positions(args: Sequence[str]) -> tuple[str | None, List[int]]:
    """Та же нормализация, что `_gh_subcommand`, но хвост — индексами в `args`.

    Индексы нужны, чтобы сопоставить слову хвоста его сырое слово с признаком
    кавычек (P1): нормализация выбрасывает опции из середины argv.
    """

    value_options = {"-R", "--repo", "--hostname"}
    normalized: List[int] = []
    index = 0

    while index < len(args):
        token = args[index]
        # Нормализация выбрасывает опцию вместе со значением, поэтому динамическое
        # значение больше нигде не проверяется, а после word splitting оно добавляет
        # argv (`h='github.com -XPUT'` → `-XPUT`). Такое значение — блок, в любой форме
        # (QA PR #31, D1).
        if token in value_options:
            if index + 1 >= len(args):
                raise GuardError(f"gh option {token} missing value")
            if parser._is_dynamic(args[index + 1]):
                raise GuardError(f"dynamic gh global option value cannot prove safety: {token}")
            index += 2
            continue
        if any(token.startswith(prefix + "=") for prefix in ("--repo", "--hostname")):
            if parser._is_dynamic(token.split("=", 1)[1]):
                raise GuardError(f"dynamic gh global option value cannot prove safety: {token}")
            index += 1
            continue
        normalized.append(index)
        index += 1

    if not normalized:
        return None, []

    index = 0
    flag_options = {"--help", "--version", "--debug"}
    while index < len(normalized) and args[normalized[index]] in flag_options:
        index += 1
    if index >= len(normalized):
        return None, []
    if args[normalized[index]] == "--":
        index += 1
        if index >= len(normalized):
            return None, []
    if args[normalized[index]].startswith("-"):
        raise GuardError(f"unknown gh global option: {args[normalized[index]]}")

    return args[normalized[index]].lower(), list(normalized[index + 1 :])


def _gh_api_option_name(word: str) -> str:
    """Имя опции gh api для сверки с наборами выше.

    Длинное написание приводится к нижнему регистру — так было и до правки
    ложных блоков, хотя сам gh регистр у длинных опций различает. Короткое
    возвращается как есть: `-H` и `-h` у gh разные опции, поэтому неизвестное
    короткое (`-x`, `-h`) не находится в наборе и остаётся блоком.
    """

    if word.startswith("--"):
        return word.lower()
    return word


def _gh_api_endpoint(args: Sequence[str]) -> tuple[str | None, bool]:
    """Return gh api endpoint/subcommand and whether the body is opaque."""

    endpoint, _, opaque_body = _gh_api_scan(args, [parser._is_dynamic(word) for word in args])
    return endpoint, opaque_body


def _gh_api_scan(
    args: Sequence[str], dynamic: Sequence[bool]
) -> tuple[str | None, int | None, bool]:
    """Endpoint gh api, его индекс и непрозрачность тела.

    `dynamic[i]` — признак динамики слова `args[i]`: по токену (прежняя семантика)
    или по сырому слову с учётом кавычек (P1, только прямой вызов `gh api`).
    """

    endpoint: str | None = None
    endpoint_index: int | None = None
    opaque_body = False
    index = 0
    while index < len(args):
        word = args[index]
        lower = word.lower()
        if dynamic[index]:
            # A dynamic option value/path can hide a protected mutation.
            if endpoint is None:
                raise GuardError(
                    "dynamic gh api endpoint/option cannot prove safety: " + _GH_API_DYNAMIC_HINT
                )
        if word == "--":
            index += 1
            if index < len(args) and endpoint is None:
                endpoint = args[index]
                endpoint_index = index
            break
        option = _gh_api_option_name(word)
        if option in _GH_API_VALUE_OPTIONS:
            if index + 1 >= len(args):
                raise GuardError(f"gh api option {word} missing value")
            value = args[index + 1]
            if option in _GH_API_PROVEN_GET_OPTIONS:
                # Проверка применяется к КАЖДОМУ вхождению: одного значения,
                # которое не доказано как GET, достаточно для блока, сколько бы
                # вхождений ни стояло рядом.
                if dynamic[index + 1]:
                    raise GuardError(
                        f"gh api method value is dynamic — GET not proven: {word} {value}"
                    )
                if value.upper() != "GET":
                    raise GuardError(
                        f"gh api method is not GET — safety not proven: {word} {value}"
                    )
            if option == "--input":
                opaque_body = True
            if option in {"-f", "--raw-field", "-F", "--field"} and value.lower().startswith("query=@"):
                opaque_body = True
            index += 2
            continue
        if any(lower.startswith(prefix + "=") for prefix in (
            "--method", "--header", "--raw-field", "--field", "--input", "--cache",
            "--preview", "--jq", "--template",
        )):
            value = word.split("=", 1)[1]
            if lower.startswith("--input="):
                opaque_body = True
            if lower.startswith(("--field=", "--raw-field=")) and value.lower().startswith("query=@"):
                opaque_body = True
            index += 1
            continue
        if lower in _GH_API_FLAG_OPTIONS:
            index += 1
            continue
        if word.startswith("-"):
            raise GuardError(f"unknown gh api option: {word}")
        if endpoint is None:
            endpoint = word
            endpoint_index = index
        index += 1
    return endpoint, endpoint_index, opaque_body


def _gh_word_dynamic(word) -> bool:
    """P1: динамика слова `gh api` по сырому тексту с учётом кавычек.

    `$` и обратная кавычка активны вне кавычек и в двойных кавычках, glob-символы —
    только вне кавычек. Фигурные скобки — динамика независимо от кавычек: gh сам
    подставляет `{owner}`, `{repo}`, `{branch}`, и `{branch}` может быть `main`.
    """

    return word.dynamic or "{" in word.value or "}" in word.value


def _gh_api_get_proven(tail: Sequence[str], raw: Sequence | None) -> bool:
    """P4: `gh api` с динамическим endpoint доказанно делает GET.

    Все условия обязательны: динамическое слово ровно одно и это endpoint; оно
    начинается с литерального символа, отличного от `-`; все `$`/обратные кавычки
    в нём внутри двойных кавычек (word splitting не дробит слово на опции) и
    неквотированных glob-символов нет; метода (`-X`/`--method`), полей (`-f`/`-F`/
    `--field`/`--raw-field`) и `--input` нет ни в какой форме, а прочие опции — только
    опции вывода из allowlist (`-H` тоже нет: заголовок переопределяет метод). Без
    метода и полей gh делает GET. Литеральные проверки (merge, GraphQL, защищённая
    ветка) вызывающий применяет дальше.
    """

    if raw is None:
        return False
    endpoint_index: int | None = None
    index = 0
    while index < len(tail):
        word = tail[index]
        if word in _GH_API_GET_VALUE_OPTIONS:
            if index + 1 >= len(tail):
                return False
            index += 2
            continue
        if word.startswith(_GH_API_GET_VALUE_PREFIXES) or word in _GH_API_GET_FLAG_OPTIONS:
            index += 1
            continue
        if word.startswith("-"):
            return False
        if endpoint_index is None:
            endpoint_index = index
        index += 1
    if endpoint_index is None:
        return False
    for position, word in enumerate(raw):
        if position != endpoint_index and _gh_word_dynamic(word):
            return False
    endpoint = raw[endpoint_index]
    shell_grammar = parser.shell_grammar
    if not _gh_word_dynamic(endpoint):
        return False
    if any(kind in (shell_grammar.EXPANSION, shell_grammar.PATTERN) for kind in endpoint.kinds):
        return False
    return endpoint.kinds[0] == shell_grammar.LITERAL and not endpoint.value.startswith("-")


def _is_pulls_endpoint(endpoint: str | None) -> bool:
    """P6.0: endpoint вида `repos/<o>/<r>/pulls/…` в любой записи.

    Нормализация как у `_is_graphql_endpoint`: percent-decode, нижний регистр,
    снятие схемы и хоста, запроса и фрагмента, схлопывание `//`. Проверяются и сами
    сегменты пути, и путь после разрешения `.`/`..`: признак срабатывает, если
    pulls видно в любой из двух записей.
    """

    if not endpoint:
        return False
    raw = unquote(endpoint).strip().lower()
    if raw.startswith(("http://", "https://")):
        path = urlsplit(raw).path
    else:
        path = raw.split("?", 1)[0].split("#", 1)[0]
    path = re.sub(r"/+", "/", path).strip("/")
    for candidate in (path, posixpath.normpath(path) if path else path):
        parts = candidate.split("/")
        if len(parts) >= 4 and parts[0] == "repos" and parts[3] == "pulls":
            return True
    return False


def _gh_api_methods(tail: Sequence[str]) -> List[str]:
    """Все указания метода gh api: `-X M`, `-XM`, `--method M`, `--method=M`.

    Сбор намеренно грубый (по любому слову): лишнее совпадение даёт только блок.
    """

    methods: List[str] = []
    for index, word in enumerate(tail):
        lower = word.lower()
        if word == "-X" or lower == "--method":
            if index + 1 < len(tail):
                methods.append(tail[index + 1])
            else:
                methods.append("")
        elif word.startswith("-X") and len(word) > 2:
            methods.append(word[2:])
        elif lower.startswith("--method="):
            methods.append(word.split("=", 1)[1])
    return methods


def _gh_api_pulls_non_get(endpoint: str | None, tail: Sequence[str]) -> bool:
    """P6.0: метод не GET для endpoint вида pulls (вне доказанного P6.1)."""

    return _is_pulls_endpoint(endpoint) and any(
        method.upper() != "GET" for method in _gh_api_methods(tail)
    )


def _repository_root() -> str | None:
    try:
        proc = _run_git(["rev-parse", "--show-toplevel"], dict(os.environ), None,
                        "find repository root for PR body file")
    except GuardError:
        return None
    root = proc.stdout.strip() if proc.returncode == 0 and proc.stdout else ""
    return root or None


def _pr_body_path_proven(path: str, cwd_stable: bool) -> bool:
    """P6.1: `body=@<путь>` — обычный файл внутри `<корень>/.overgate-runtime/`.

    Путь относительный, начинается с `.overgate-runtime/`, без `..`, `.`, пустых
    сегментов и обратной косой черты; команда не меняет рабочий каталог. После
    `realpath` файл обязан остаться внутри `.overgate-runtime` корня репозитория
    (симлинк наружу — блок) и быть обычным файлом. `@-` (stdin) — блок: через
    `< .env` или `cat .env |` он публикует любой файл. Подмена файла после проверки
    не закрывается: gh читает файл сам.
    """

    if not cwd_stable or not path or "\\" in path or os.path.isabs(path) or ":" in path:
        return False
    parts = path.split("/")
    if len(parts) < 2 or parts[0] != _GH_PR_PATCH_RUNTIME:
        return False
    if any(part in ("", ".", "..") for part in parts[1:]):
        return False
    root = _repository_root()
    if root is None:
        return False
    try:
        # Команда идёт из корня репозитория: относительный путь gh разрешит от него же.
        cwd = os.getcwd()
        if os.path.realpath(cwd) != os.path.realpath(root):
            return False
        # Ни `.overgate-runtime`, ни промежуточный каталог, ни сам файл не могут быть
        # симлинком: сравнение после realpath с уже разрешённым каталогом пропускало
        # `.overgate-runtime → .` и ссылку на внешний каталог (QA PR #31, D2).
        current = cwd
        for index, part in enumerate(parts):
            current = os.path.join(current, part)
            mode = os.lstat(current).st_mode
            last = index == len(parts) - 1
            if not (stat.S_ISREG(mode) if last else stat.S_ISDIR(mode)):
                return False
        runtime = os.path.realpath(os.path.join(root, _GH_PR_PATCH_RUNTIME))
        target = os.path.realpath(current)
        return target != runtime and os.path.commonpath([runtime, target]) == runtime
    except (OSError, ValueError):
        return False


def _gh_api_pr_patch_index(
    args: Sequence[str], positions: Sequence[int], tail: Sequence[str],
    raw_tail: Sequence | None, cwd_stable: bool,
) -> int | None:
    """P6.1: индекс endpoint в `tail`, если доказан PATCH только title/body PR.

    Условия (все обязательны): сырые слова прямого вызова без динамики; перед `api`
    и в хвосте нет глобальных опций gh; каждое указание метода — PATCH; endpoint
    ровно `repos/<owner>/<repo>/pulls/<номер>`; поля только `title`/`body` через
    `-f`/`-F`/`--raw-field`/`--field`; `body=@путь` только у `-F`/`--field` и только
    из `.overgate-runtime/`; иных опций, кроме `--jq`/`-q`, нет. Иначе None.
    """

    if raw_tail is None or not args or args[0] != "api":
        return None
    if list(positions) != list(range(1, len(args))):
        return None
    if any(_gh_word_dynamic(word) for word in raw_tail):
        return None
    methods: List[str] = []
    fields: List[tuple[bool, str]] = []
    endpoint_index: int | None = None
    index = 0
    while index < len(tail):
        word = tail[index]
        if word in ("-X", "--method", "-f", "-F", "--raw-field", "--field", "--jq", "-q"):
            if index + 1 >= len(tail):
                return None
            value = tail[index + 1]
            if word in ("-X", "--method"):
                methods.append(value)
            elif word in ("-f", "-F", "--raw-field", "--field"):
                fields.append((word in ("-F", "--field"), value))
            index += 2
            continue
        if word.startswith("--method="):
            methods.append(word.split("=", 1)[1])
        elif word.startswith(("--raw-field=", "--field=")):
            fields.append((word.startswith("--field="), word.split("=", 1)[1]))
        elif word.startswith("-X") and len(word) > 2:
            methods.append(word[2:])
        elif word.startswith(("-f", "-F")) and len(word) > 2:
            fields.append((word.startswith("-F"), word[2:]))
        elif word.startswith("--jq="):
            pass
        elif word.startswith("-"):
            return None
        elif endpoint_index is None:
            endpoint_index = index
        else:
            return None
        index += 1
    if endpoint_index is None or not methods:
        return None
    if any(method.upper() != "PATCH" for method in methods):
        return None
    match = _GH_PR_PATCH_ENDPOINT.fullmatch(tail[endpoint_index])
    if match is None or {match.group(1), match.group(2)} & {".", ".."}:
        return None
    for typed, field in fields:
        key, separator, value = field.partition("=")
        if not separator or key not in _GH_PR_PATCH_FIELDS:
            return None
        if typed and value.startswith("@"):
            if key != "body" or not _pr_body_path_proven(value[1:], cwd_stable):
                return None
    return endpoint_index


def _literal_gh_mutation_candidate(words: Sequence[str]) -> bool:
    """Apply direct gh semantics to literal gh argv embedded in carriers."""

    for index, word in enumerate(words):
        if _basename(word) != "gh":
            continue
        try:
            subcommand, tail = _gh_subcommand(words[index + 1 :])
            if subcommand is None:
                continue
            if parser._is_dynamic(subcommand) or subcommand not in _GH_BUILTINS:
                return True
            lowered = [item.lower() for item in tail]
            if subcommand == "pr":
                if lowered and (parser._is_dynamic(tail[0]) or lowered[0] == "merge"):
                    return True
            if subcommand == "api":
                endpoint, opaque_body = _gh_api_endpoint(tail)
                low = " ".join(tail).lower()
                if endpoint and parser._is_dynamic(endpoint):
                    return True
                if re.search(r"/pulls/[^\s/]+/merge(?:[/?#\s]|$)", low):
                    return True
                if "mergepullrequest" in low or "enablepullrequestautomerge" in low:
                    return True
                if _is_graphql_endpoint(endpoint) and opaque_body:
                    return True
                if _gh_api_pulls_non_get(endpoint, tail):
                    return True
        except GuardError:
            return True
    return False


def _is_graphql_endpoint(endpoint: str | None) -> bool:
    """Canonicalize gh api endpoint spellings before GraphQL body policy."""

    if not endpoint:
        return False
    raw = endpoint.strip()
    if raw.lower().startswith(("http://", "https://")):
        path = urlsplit(raw).path
    else:
        path = raw.split("?", 1)[0].split("#", 1)[0]
    normalized = path.strip("/").lower()
    return normalized == "graphql"


def _gh_method_is_mutating(args: Sequence[str]) -> bool:
    lowered = [item.lower() for item in args]
    if any(item in {"-f", "-F", "--field", "--raw-field", "--input"} for item in args):
        return True
    for i, item in enumerate(lowered):
        if item in ("-x", "--method") and i + 1 < len(args):
            return args[i + 1].upper() != "GET"
        if item.startswith("--method="):
            return item.split("=", 1)[1].upper() != "GET"
    return False


def _gh_static_literal(text: str, quotes: Sequence[str] | None) -> bool:
    """Q4 (а): литерал — без `$` и обратной кавычки в тексте (даже вне маркера:
    `env -S '…${E}…'` раскрывает сам env), без неквотированного glob и brace."""

    return "$" not in text and "`" not in text and not _active_pattern(text, quotes)


def _gh_static_value(text: str, quotes: Sequence[str] | None) -> bool:
    """Q4 (а)/(в): значение известной опции — литерал или текст в одинарных кавычках."""

    if parser._dynamic_markers(text):
        return False
    if quotes is None:
        return _gh_static_literal(text, None)
    literal_contexts = (parser.shell_grammar.QUOTE_SINGLE, parser.shell_grammar.QUOTE_ESCAPED)
    if any(char in "$`" and quotes[index] not in literal_contexts for index, char in enumerate(text)):
        return False
    return not _active_pattern(text, quotes)


def _without_markers(text: str) -> str:
    return parser._DYNAMIC_MARKER.sub("", text)


def _single_word_markers(markers: Sequence[tuple[int, int, str, bool]]) -> bool:
    """Все маркеры в двойных кавычках и каждый даёт ровно одно слово argv."""

    return all(
        quoted and kind not in (parser.DYNAMIC_MULTI_WORD, parser.DYNAMIC_STRING)
        for _, _, kind, quoted in markers
    )


def _gh_quoted_dynamic_value(text: str, quotes: Sequence[str] | None) -> bool:
    """Q4 (б): значение целиком в двойных кавычках, с динамикой, ровно одно слово argv,
    не начинается с `-`. `"$@"`, `"${a[@]}"`, `"$*"` сюда не относятся."""

    markers = parser._dynamic_markers(text)
    if not markers or not _single_word_markers(markers) or text.startswith("-"):
        return False
    if quotes is not None:
        double = parser.shell_grammar.QUOTE_DOUBLE
        return all(quote == double for quote in quotes)
    # Без контекста кавычек одно слово доказывают квотированные маркеры и отсутствие
    # прочей динамики в остальном тексте.
    return _gh_static_literal(_without_markers(text), None)


def _gh_dynamic_endpoint(text: str, quotes: Sequence[str] | None) -> bool:
    """Q4 (г): endpoint по доказательству GET из P4 — динамика только в двойных
    кавычках, первый символ литеральный и не `-` (метод/поля проверяет вызывающий)."""

    markers = parser._dynamic_markers(text)
    if not markers or markers[0][0] == 0 or text.startswith("-"):
        return False
    if not _single_word_markers(markers):
        return False
    rest = _without_markers(text)
    if "$" in rest or "`" in rest:
        return False
    return not _active_pattern(text if quotes is not None else rest, quotes)


def _gh_api_has_method_or_fields(tail: Sequence[str]) -> bool:
    """Признак метода, полей, тела или заголовка в argv `gh api` (по словам, A2)."""

    for word in tail:
        option = _gh_api_option_name(word)
        if option in _GH_API_METHOD_FIELD_WORDS or option in _GH_API_HEADER_WORDS:
            return True
        if option.startswith(_GH_API_METHOD_FIELD_PREFIXES + _GH_API_HEADER_PREFIXES):
            return True
    return False


def _gh_api_dynamic_error(detail: str, *, endpoint_hint: bool = False) -> GuardError:
    # Совет про кавычки endpoint уместен только для позиционного слова.
    hint = f"; {_GH_API_DYNAMIC_HINT}" if endpoint_hint else ""
    return GuardError(f"{_GH_API_DYNAMIC_ARGUMENT}: {detail}{hint}")


def _gh_api_require_static_value(
    option: str, value: str, quotes: Sequence[str] | None, shown: str
) -> None:
    """Значение опции `gh api`: вид (а), (б) или (в) по Q4, иначе отказ."""

    if option in _GH_API_GET_VALUE_OPTIONS:
        if _gh_static_value(value, quotes) or _gh_quoted_dynamic_value(value, quotes):
            return
    elif option in _GH_API_FIELD_OPTIONS:
        # Ключ поля — литерал: `-F "$k=$v"` подменяет и ключ (`query=@…`).
        key, separator, field_value = value.partition("=")
        key_quotes = quotes[: len(key)] if quotes is not None else None
        value_quotes = quotes[len(key) + 1 :] if quotes is not None else None
        if _gh_static_literal(key, key_quotes) and (
            not separator
            or _gh_static_value(field_value, value_quotes)
            or _gh_quoted_dynamic_value(field_value, value_quotes)
        ):
            return
    elif _gh_static_literal(value, quotes):
        return
    if option in ("-X", "--method"):
        raise _gh_api_dynamic_error(f"method value is dynamic — GET not proven: {shown}")
    raise _gh_api_dynamic_error(f"option value {shown}")


def _gh_api_require_static(tail: Sequence[str], shape: Sequence | None) -> None:
    """Q4 (план P0): argv `gh api` доказуемо статический, иначе отказ.

    Каждое слово — один из видов: (а) литерал; (б) значение `-q/--jq/-t/--template`
    или часть после `=` у `-f/-F/--field/--raw-field`, целиком в двойных кавычках;
    (в) такое значение литералом или в одинарных кавычках; (г) endpoint по P4 при
    отсутствии метода, полей, `-H` и `--input`. Фильтр только запрещает: прежние
    проверки (непрозрачное тело, P4, P6) идут после него без изменений.
    """

    method_or_fields = _gh_api_has_method_or_fields(tail)
    endpoint_seen = False
    positional_only = False
    index = 0
    while index < len(tail):
        word = tail[index]
        quotes = _word_quotes(shape, index, word)
        shown = _display_word(word)
        if not positional_only:
            if word == "--":
                positional_only = True
                index += 1
                continue
            option = _gh_api_option_name(word)
            if option in _GH_API_VALUE_OPTIONS:
                if index + 1 < len(tail):
                    value = tail[index + 1]
                    _gh_api_require_static_value(
                        option, value, _word_quotes(shape, index + 1, value),
                        f"{word} {_display_word(value)}",
                    )
                index += 2
                continue
            if word.startswith("-"):
                name, separator, value = word.partition("=")
                name_quotes = quotes[: len(name)] if quotes is not None else None
                if not _gh_static_literal(name, name_quotes):
                    raise _gh_api_dynamic_error(f"option {shown}")
                if separator:
                    option = _gh_api_option_name(name)
                    value_quotes = quotes[len(name) + 1 :] if quotes is not None else None
                    if option in _GH_API_GET_VALUE_OPTIONS | _GH_API_FIELD_OPTIONS:
                        _gh_api_require_static_value(option, value, value_quotes, shown)
                    elif not _gh_static_literal(value, value_quotes):
                        if option == "--method":
                            raise _gh_api_dynamic_error(
                                f"method value is dynamic — GET not proven: {shown}"
                            )
                        raise _gh_api_dynamic_error(f"option value {shown}")
                index += 1
                continue
        if _gh_static_literal(word, quotes):
            endpoint_seen = True
            index += 1
            continue
        if not endpoint_seen and not method_or_fields and _gh_dynamic_endpoint(word, quotes):
            endpoint_seen = True
            index += 1
            continue
        raise _gh_api_dynamic_error(f"word {shown}", endpoint_hint=True)


def _check_gh(
    args: Sequence[str], raw_words: Sequence | None = None, *,
    pr_patch_allowed: bool = False, cwd_stable: bool = False,
    shape_words: Sequence | None = None,
) -> str | None:
    """Семантика gh. `raw_words` — сырые слова argv (P1), только для прямого вызова.

    `pr_patch_allowed` — вызов прямой и верхнего уровня (не носитель, не alias, не
    `sh -c`), поэтому к нему применимо P6.1; `cwd_stable` — в команде нет `cd`/`pushd`.
    """

    subcommand, positions = _gh_subcommand_positions(args)
    tail = [args[position] for position in positions]
    if subcommand is None:
        return None
    if parser._is_dynamic(subcommand):
        raise GuardError("dynamic gh subcommand cannot prove safety")
    if subcommand not in _GH_BUILTINS:
        # Unknown root commands may be configured aliases or extensions. Aliases
        # can expand to `pr merge`, so absence of proof is a block.
        raise GuardError(f"unknown gh root command/alias: {subcommand}")

    lowered = [item.lower() for item in tail]

    if subcommand == "alias" and lowered[:1] == ["set"]:
        expansion = " ".join(tail[2:] if len(tail) >= 2 else [])
        expanded = parser._tokenize(expansion)
        if expanded is None or not expanded:
            raise GuardError("gh alias expansion cannot be proven safe")
        if _check_gh(expanded) or _embedded_mutation_candidate(expansion):
            return "gh alias expansion contains protected repository mutation"

    if subcommand == "pr":
        if not tail:
            return None
        if parser._is_dynamic(tail[0]):
            raise GuardError("dynamic gh pr subcommand cannot prove safety")
        if lowered[0] == "merge":
            return "gh pr merge/auto-merge is operator-only"
        return None

    if subcommand != "api":
        return None

    # Q4 (план P0): белый список статического argv — до прежних проверок; он только
    # запрещает и ничего не разрешает сам.
    _gh_api_require_static(
        tail, [shape_words[position] for position in positions] if shape_words is not None else None
    )

    # P1: для слов прямого `gh api` динамика берётся по сырому тексту с учётом
    # кавычек; без сырых слов (обёртки, alias) — прежний признак по токену.
    raw_tail = [raw_words[position] for position in positions] if raw_words is not None else None
    if raw_tail is not None:
        dynamic = [_gh_word_dynamic(word) for word in raw_tail]
    else:
        dynamic = [parser._is_dynamic(word) for word in tail]
    pr_patch_index = (
        _gh_api_pr_patch_index(args, positions, tail, raw_tail, cwd_stable)
        if pr_patch_allowed else None
    )
    if pr_patch_index is not None:
        # P6.1: доказанный PATCH title/body PR; литеральные проверки ниже действуют дальше.
        endpoint, opaque_body = tail[pr_patch_index], False
    elif any(dynamic) and _gh_api_get_proven(tail, raw_tail):
        # P4: доказанный GET; литеральные проверки ниже действуют дальше.
        endpoint, opaque_body = tail[dynamic.index(True)], False
    else:
        endpoint, endpoint_index, opaque_body = _gh_api_scan(tail, dynamic)
        if endpoint_index is not None and dynamic[endpoint_index]:
            raise GuardError("dynamic gh api endpoint cannot prove safety: " + _GH_API_DYNAMIC_HINT)
    joined = _unmark(" ".join(tail))
    low = joined.lower()
    if re.search(r"/pulls/[^\s/]+/merge(?:[/?#\s]|$)", low):
        return "GitHub REST pull-request merge mutation is operator-only"
    if "mergepullrequest" in low or "enablepullrequestautomerge" in low:
        return "GitHub GraphQL merge/auto-merge mutation is operator-only"
    if _is_graphql_endpoint(endpoint) and opaque_body:
        return "opaque GraphQL body cannot prove merge safety"
    protected_api = (
        "git/refs/heads/main" in low
        or "git/refs/heads/master" in low
        or "refs/heads/main" in low
        or "refs/heads/master" in low
    )
    if protected_api and _gh_method_is_mutating(tail):
        return "GitHub API mutation of protected branch is forbidden"
    # P6.0 — после литеральных проверок, чтобы их причины не менялись (AC3).
    if pr_patch_index is None and _gh_api_pulls_non_get(endpoint, tail):
        return _GH_PR_NON_GET_REASON
    return None


def _embedded_mutation_candidate(text: str) -> bool:
    """Literal protected mutation hidden inside an opaque code carrier.

    Known data-only commands (printf/grep/cat/...) never call this path. For
    unknown executables such as python/node/awk, punctuation is normalized to
    code words so forms like ["gh","pr","merge"] are caught without pretending
    to parse the guest language.
    """

    text = _unmark(text)
    literal_words = parser._LITERAL_CODE_WORD.findall(text)
    # Preserve original token case for semantic parsers. gh's short repository
    # flag is case-sensitive: `-R` must not become `-r` before
    # _gh_subcommand() normalizes persistent options in carrier argv.
    if _literal_gh_mutation_candidate(literal_words):
        return True

    words = [word.lower() for word in literal_words]
    for index, word in enumerate(words):
        tail = words[index:]
        if len(tail) >= 2 and tail[:2] == ["git", "push"]:
            return True
        if word in {"mergepullrequest", "enablepullrequestautomerge"}:
            return True
        if word in {"refs/heads/main", "refs/heads/master"}:
            return True
    if re.search(r"(?i)/pulls/[^\s/]+/merge(?:[/?#\s]|$)", text):
        return True
    return bool(_MUTATION_WORDS.search(text))


def _wrapper_nested_command(executable: str, args: Sequence[str]) -> List[str]:
    """Resolve the command executed by a known wrapper, failing closed on ambiguity."""

    index = 0
    value_options = {
        "exec": {"-a"},
        "sudo": {"-u", "--user", "-g", "--group", "-h", "--host", "-p", "--prompt", "-C", "--close-from"},
        "time": {"-f", "--format", "-o", "--output"},
        "command": set(),
        "nohup": set(),
    }.get(executable, set())
    no_value = {
        "exec": {"-c", "-l"},
        "sudo": {"-E", "-H", "-n", "-S", "-k", "-K", "-b", "--stdin", "--background"},
        "time": {"-p", "--portability", "-v", "--verbose"},
        "command": {"-p"},
        "nohup": set(),
    }.get(executable, set())

    while index < len(args):
        word = args[index]
        if word == "--":
            index += 1
            break
        if parser._is_dynamic(word):
            raise GuardError(f"dynamic {executable} wrapper argument")
        if executable == "command" and word in {"-v", "-V"}:
            return []
        if word in value_options:
            if index + 1 >= len(args):
                raise GuardError(f"{executable} option {word} missing value")
            index += 2
            continue
        if any(word.startswith(option + "=") for option in value_options if option.startswith("--")):
            index += 1
            continue
        if word in no_value:
            index += 1
            continue
        if word.startswith("-"):
            raise GuardError(f"unknown {executable} wrapper option: {word}")
        break
    return list(args[index:])


def _shell_inline_command(args: Sequence[str]) -> str | None:
    """Return shell -c payload without confusing long options containing 'c'."""

    index = _shell_inline_command_index(args)
    return args[index] if index is not None else None


def _shell_inline_command_index(args: Sequence[str]) -> int | None:
    """Индекс payload `-c` в argv оболочки (контекст кавычек payload нужен Q5)."""

    index = 0
    while index < len(args):
        word = args[index]
        if parser._is_dynamic(word):
            raise GuardError("dynamic shell option cannot prove safety")
        if word == "--":
            return None
        if word in parser._SHELL_NO_EXEC_OPTIONS:
            return None
        if word in parser._SHELL_NO_OPERAND_OPTIONS:
            index += 1
            continue
        if word in parser._SHELL_OPERAND_OPTIONS:
            if index + 1 >= len(args):
                raise GuardError(f"shell option {word} missing value")
            index += 2
            continue
        if word == "-c":
            if index + 1 >= len(args):
                raise GuardError("shell -c missing command")
            return index + 1
        if word.startswith("-") and not word.startswith("--"):
            flags = set(word[1:])
            if not flags.issubset(parser._SHELL_SHORT_FLAG_CHARS | {"c"}):
                raise GuardError(f"unknown shell option: {word}")
            if "c" in flags:
                if index + 1 >= len(args):
                    raise GuardError("shell compact -c missing command")
                return index + 1
            index += 1
            continue
        if word.startswith("-"):
            raise GuardError(f"unknown shell option: {word}")
        return None
    return None


def _shape_suffix(shape_words: Sequence | None, words: Sequence[str]) -> List | None:
    """Сырые слова для `words` — хвоста сегмента после снятых префиксов и обёрток.

    Обёртки (`env`, `command`, `xargs`, `builtin`) отдают вложенной команде хвост
    своего argv, поэтому сырые слова сопоставляются по хвосту той же длины и тем же
    значениям. Любое расхождение (`env -S` пересобирает argv) — None.
    """

    if shape_words is None or len(words) > len(shape_words):
        return None
    tail = list(shape_words)[len(shape_words) - len(words):]
    return tail if [word.value for word in tail] == list(words) else None


def _word_quotes(shape_words: Sequence | None, index: int, word: str) -> Sequence[str] | None:
    """Контекст кавычек символов слова или None, если он неизвестен."""

    if shape_words is None or index >= len(shape_words):
        return None
    quotes = shape_words[index].quotes
    return quotes if len(quotes) == len(word) else None


def _quote_at(quotes: Sequence[str] | None, index: int) -> str:
    # Без сырых слов символ считается неквотированным: так строже.
    return quotes[index] if quotes is not None else parser.shell_grammar.QUOTE_NONE


def _active_pattern(text: str, quotes: Sequence[str] | None) -> bool:
    """Неквотированный glob (`*`, `?`, `[`) или brace expansion с `,`/`..`.

    `{owner}`/`{repo}` без `,` и `..` оболочка не раскрывает — это литерал.
    """

    unquoted = parser.shell_grammar.QUOTE_NONE
    opened: List[int] = []
    for index, char in enumerate(text):
        if _quote_at(quotes, index) != unquoted:
            continue
        if char in "*?[":
            return True
        if char == "{":
            opened.append(index)
        elif char == "}" and opened:
            start = opened.pop()
            inner = "".join(
                text[position] if _quote_at(quotes, position) == unquoted else "\0"
                for position in range(start + 1, index)
            )
            if "," in inner or ".." in inner:
                return True
    return False


def _static_code_word(word: str, quotes: Sequence[str] | None) -> bool:
    """Q5: слово кода (`eval`, `sh -c`) без маркера, неквотированного glob и brace."""

    return not parser._dynamic_markers(word) and not _active_pattern(word, quotes)


def _display_word(word: str) -> str:
    """Слово для текста отказа: маркер показывается видом исходной записи."""

    names = {
        parser.DYNAMIC_COMMAND: "$(…)", parser.DYNAMIC_PROCESS: "<(…)",
        parser.DYNAMIC_ARITHMETIC: "$((…))", parser.DYNAMIC_PARAMETER: "$VAR",
        parser.DYNAMIC_MULTI_WORD: "$@", parser.DYNAMIC_STRING: "$'…'",
    }
    return parser._DYNAMIC_MARKER.sub(
        lambda match: ('"' + names[match.group(1)] + '"') if match.group(2) == "Q"
        else names[match.group(1)],
        word,
    )


def _gh_api_under_appending_carrier(words: Sequence[str]) -> bool:
    """Y2: в argv носителя, дописывающего argv (`xargs`, `parallel`), есть `gh api`."""

    for index, word in enumerate(words):
        if _basename(word) != "gh":
            continue
        try:
            subcommand, _ = _gh_subcommand(words[index + 1 :])
        except GuardError:
            return True
        if subcommand is None or parser._is_dynamic(subcommand) or subcommand == "api":
            return True
    return False


def _check_words(
    words: Sequence[str],
    *,
    git_context_override: bool = False,
    git_env: dict[str, str] | None = None,
    git_cwd: str | None = None,
    depth: int = 0,
    alias_shell: bool = False,
    raw_words: Sequence | None = None,
    cwd_changes: bool = True,
    shape_words: Sequence | None = None,
    head_push_allowed: bool = False,
) -> str | None:
    leading_env = _leading_assignments(words)
    merged_git_env = dict(os.environ if git_env is None else git_env)
    merged_git_env.update(leading_env)
    for name, value in leading_env.items():
        if _git_context_assignment(name + "=" + value) and parser._is_dynamic(value):
            raise GuardError("dynamic git environment context")
    _check_git_env_assignments(leading_env)
    git_context_override = git_context_override or _leading_git_context_override(words)
    words = parser._strip_prefixes(words)
    # Сырые слова (P1) остаются только у прямого вызова: снятые префиксы — начало
    # сегмента, поэтому слова команды — его хвост той же длины и с теми же значениями.
    if raw_words is not None:
        raw_tail = list(raw_words)[len(raw_words) - len(words):] if len(words) <= len(raw_words) else []
        raw_words = raw_tail if [word.value for word in raw_tail] == list(words) else None
    # Контекст кавычек (Q4/Q5) проходит и через обёртки — тем же сопоставлением по хвосту.
    shape_words = _shape_suffix(shape_words, words)
    if not words:
        if alias_shell and leading_env:
            raise GuardError("stateful shell alias assignment cannot prove Git context")
        return None
    if parser._is_dynamic(words[0]):
        if alias_shell:
            raise GuardError("dynamic shell alias executable cannot prove Git context")
        # Q5: имя команды из подстановки или переменной (`$cmd`, `"$cmd"`, `${cmd}`)
        # исполняет строку, собранную в рантайме, — доказать её нельзя.
        if parser._dynamic_markers(words[0]):
            raise GuardError(
                f"dynamic executable name cannot prove safety: {_display_word(words[0])}"
            )
        tail_text = _unmark(" ".join(words[1:]))
        tail_words = [word.lower() for word in parser._LITERAL_CODE_WORD.findall(tail_text)]
        if (
            _embedded_mutation_candidate(tail_text)
            or (len(tail_words) >= 2 and tail_words[0] == "pr" and "merge" in tail_words[1:])
            or (tail_words and tail_words[0] in {"push", "update-ref"})
        ):
            raise GuardError("dynamic executable may hide protected repository mutation")
    executable = _basename(words[0])
    args = list(words[1:])

    if executable == "env":
        nested, env_context, nested_env, nested_cwd = _unwrap_env(args, merged_git_env, git_cwd)
        if not nested:
            return None
        return _check_words(
            nested,
            git_context_override=git_context_override or env_context,
            git_env=nested_env,
            git_cwd=nested_cwd,
            depth=depth,
            alias_shell=alias_shell,
            shape_words=shape_words,
        )

    if executable in _EXEC_WRAPPERS:
        nested = _wrapper_nested_command(executable, args)
        if not nested:
            return None
        return _check_words(
            nested,
            git_context_override=git_context_override,
            git_env=merged_git_env,
            git_cwd=git_cwd,
            depth=depth,
            alias_shell=alias_shell,
            shape_words=shape_words,
        )

    # Q5: `builtin` снимается как обёртка, по образцу `command` (`builtin eval …`).
    if executable == "builtin":
        if alias_shell:
            raise GuardError("stateful or opaque shell alias command cannot prove Git context")
        nested = args[1:] if args[:1] == ["--"] else args
        if not nested:
            return None
        reason = _check_words(
            nested,
            git_context_override=git_context_override,
            git_env=merged_git_env,
            git_cwd=git_cwd,
            depth=depth,
            alias_shell=alias_shell,
            shape_words=shape_words,
        )
        # Прежний скан литералов носителя остаётся нижней границей: разбор только
        # добавляет отказы.
        if reason is None and _embedded_mutation_candidate(" ".join(args)):
            return "opaque executable contains protected repository mutation"
        return reason

    # Q5: `eval` исполняет склейку своих аргументов через пробел, как bash. Литеральный
    # код проверяется рекурсивно; любая динамика в аргументах — блок без условия на
    # кандидата мутации: обфускация `g""h`, `${g}h` его обходит.
    if executable == "eval":
        if alias_shell:
            raise GuardError("stateful or opaque shell alias command cannot prove Git context")
        code_words = args[1:] if args[:1] == ["--"] else args
        code_shape = _shape_suffix(shape_words, code_words)
        for index, word in enumerate(code_words):
            if not _static_code_word(word, _word_quotes(code_shape, index, word)):
                raise GuardError(
                    f"dynamic eval argument cannot prove safety: {_display_word(word)}"
                )
        code = " ".join(code_words)
        if not code.strip():
            return None
        reason = _check_command(code, git_env=merged_git_env, git_cwd=git_cwd,
                                git_context_override=git_context_override, depth=depth + 1,
                                alias_shell=alias_shell)
        # Прежний скан литералов носителя остаётся нижней границей: разбор только
        # добавляет отказы.
        if reason is None and _embedded_mutation_candidate(" ".join(args)):
            return "opaque executable contains protected repository mutation"
        return reason

    if executable in _SHELLS:
        payload_index = _shell_inline_command_index(args)
        if payload_index is not None:
            payload = args[payload_index]
            # Q5: payload, собранный в рантайме (`bash -c "$cmd"`), доказать нельзя.
            payload_shape = _shape_suffix(shape_words, args[payload_index:])
            if not _static_code_word(payload, _word_quotes(payload_shape, 0, payload)):
                raise GuardError(
                    f"dynamic shell -c payload cannot prove safety: {_display_word(payload)}"
                )
            return _check_command(payload, git_env=merged_git_env, git_cwd=git_cwd,
                                  git_context_override=git_context_override, depth=depth + 1, alias_shell=alias_shell)
        if alias_shell:
            raise GuardError("opaque shell alias script cannot prove Git context")
        return None

    if executable == "xargs":
        for i, token in enumerate(args):
            nested_name = _basename(token)
            if nested_name in {"git", "gh"} | _SHELLS | _EXEC_WRAPPERS:
                nested = list(args[i:])
                reason = _check_words(nested, git_env=merged_git_env, git_cwd=git_cwd,
                                      git_context_override=git_context_override, depth=depth,
                                      alias_shell=alias_shell, shape_words=shape_words)
                if reason:
                    return reason
                # stdin can supply the missing semantic subcommand/refspec.
                if nested_name in {"git", "gh"} and len(nested) <= 1:
                    return "xargs dynamic repository command cannot prove safety"
                if nested_name == "gh" and len(nested) == 2 and nested[1].lower() in {"pr", "api"}:
                    return "xargs dynamic gh subcommand cannot prove safety"
                if nested_name == "git" and len(nested) == 2 and nested[1].lower() == "push":
                    return "xargs dynamic git push cannot prove refspec safety"
                # Y2: xargs дописывает argv из stdin (`echo -XDELETE | xargs gh api …`),
                # поэтому статический argv `gh api` не доказуем никакой проверкой слов.
                if _gh_api_under_appending_carrier(nested):
                    raise GuardError(_GH_API_APPENDED_ARGV)
                return None
        if alias_shell:
            raise GuardError("opaque shell alias xargs cannot prove Git context")
        return None

    if executable == "git":
        return _check_git(
            args,
            context_override=git_context_override,
            env_overrides=merged_git_env,
            git_cwd=git_cwd,
            depth=depth,
            head_push_allowed=head_push_allowed,
            shape_words=shape_words[1:] if shape_words is not None else None,
        )
    if executable == "gh":
        return _check_gh(
            args, raw_words[1:] if raw_words is not None else None,
            pr_patch_allowed=raw_words is not None and depth == 0 and not alias_shell,
            cwd_stable=not cwd_changes,
            shape_words=shape_words[1:] if shape_words is not None else None,
        )

    # Y2: `parallel` тоже дописывает argv (`::: -XDELETE`).
    if executable == "parallel" and _gh_api_under_appending_carrier(args):
        raise GuardError(_GH_API_APPENDED_ARGV)

    # Opaque executable may interpret its argv as code. Reuse the commit
    # classifier's single-source list of commands known to consume operands as
    # data; all other carriers are scanned conservatively for literal protected
    # mutation candidates.
    if executable not in parser._NON_CARRIER_COMMANDS:
        if alias_shell:
            raise GuardError("stateful or opaque shell alias command cannot prove Git context")
        opaque = " ".join(args)
        if _embedded_mutation_candidate(opaque):
            return "opaque executable contains protected repository mutation"
    return None


def _shape_segments(
    source: str, token_segments: Sequence[Sequence[str]]
) -> List[Sequence | None]:
    """Сырые слова текста с маркерами (Q1) — посегментно, для правил Q4/Q5.

    Нужен контекст кавычек каждого символа: активен ли glob/brace, целиком ли
    значение в двойных кавычках. Сегмент, слова которого не совпали с токенами, —
    None: вызывающий тогда считает все символы неквотированными (fail-closed).
    """

    raw = parser._raw_segments(source)
    if raw is None or len(raw) != len(token_segments):
        return [None] * len(token_segments)
    result: List[Sequence | None] = []
    for raw_segment, token_segment in zip(raw, token_segments):
        aligned = [word.value for word in raw_segment.words] == list(token_segment)
        result.append(raw_segment.words if aligned else None)
    return result


def _require_eval_segmentation(source: str, token_segments: Sequence[Sequence[str]]) -> None:
    """Q5 (Code Review 6f44bd5, B2): оператор в кавычках — слово argv `eval`.

    Токенизатор отдаёт `';'`, `'&&'`, `\\;` как разделитель и режет сегмент до `eval`,
    а bash склеивает такие слова в код eval (`eval 'echo hi' ';' 'gh pr merge 1'`).
    Сырые сегменты оператор в кавычках сохраняют словом; если разбиение расходится,
    а в тексте есть `eval`, argv eval не доказуем — fail-closed.
    """

    if not any(_basename(word) == "eval" for segment in token_segments for word in segment):
        return
    raw = parser._raw_segments(source)
    if raw is None or len(raw) != len(token_segments):
        raise GuardError("quoted shell operator in eval arguments cannot prove safety")


def _segments(
    command: str, negative: bool = False
) -> Iterable[tuple[Sequence[str], Sequence | None, Sequence | None]]:
    command = parser._splice_line_continuations(command)
    arithmetic_blanked = parser._blank_ranges(command, parser._arithmetic_spans(command))
    # QA PR #35, FAIL-4: here-string `<<<` — перенаправление, а не начало here-doc. Общий
    # сканер пропускает только первую позицию `<<<` и читает `<<x` как незакрытый here-doc;
    # текст становился неопределённым, и `git <<<x push` проходил без разбора. Для поиска
    # here-doc here-string заменяется пробелами той же длины (смещения сохраняются),
    # токенизатор видит оператор `<<<`, и его снимает `_strip_segment_redirects`.
    heredocs, uncertain_heredoc = parser._heredoc_spans(arithmetic_blanked.replace("<<<", "   "))
    shell_source = parser._mask_spans(command, heredocs)
    shell_source = parser._blank_ranges(shell_source, parser._comment_spans(shell_source))

    substitutions, uncertain_sub = parser._active_substitutions(shell_source)
    for heredoc in heredocs:
        if heredoc.expands:
            payloads, uncertain = parser._heredoc_substitutions(
                command[heredoc.body_start : heredoc.body_end]
            )
            substitutions.extend(payloads)
            uncertain_sub = uncertain_sub or uncertain

    for payload in substitutions:
        yield from _segments(payload, negative)

    # Q1 (план P0): подстановки, затёртая прежде арифметика и раскрытия параметров —
    # одно слово-маркер с видом и контекстом кавычек. Тела подстановок выше уже
    # извлечены из `shell_source` до замены и проверены.
    tokenize_source, originals = parser._mark_dynamic_spans(
        shell_source, len(_MARKER_ORIGINALS)
    )
    _MARKER_ORIGINALS.update(originals)
    if negative:
        # og-85w: второе чтение — результат арифметики отрицательный (`$((-4))` → `-4`,
        # то есть опция): маркер арифметики получает ведущий `-`.
        tokenize_source = re.sub(
            r"\$OGM" + parser.DYNAMIC_ARITHMETIC + r"[QU][0-9]+Z",
            lambda match: "-" + match.group(0), tokenize_source,
        )
    tokens = parser._tokenize(tokenize_source)
    if tokens is None or uncertain_sub or uncertain_heredoc:
        if _MUTATION_WORDS.search(command):
            raise GuardError("ambiguous shell syntax contains protected-mutation candidate")
        return
    token_segments = list(parser._segments(tokens))
    _require_eval_segmentation(tokenize_source, token_segments)
    shape = _shape_segments(tokenize_source, token_segments)
    # P1/P4 (Q3): сырые слова с признаком кавычек — только для текста без подстановок
    # и затёртых диапазонов и при точном совпадении с токенами во всех сегментах.
    # Маркер подстановки «доказанным GET» не становится: при любой подстановке или
    # арифметике сырых слов нет, как и до маркеров (Code Review PR #31, B2).
    exact_source = parser._blank_ranges(shell_source, parser._arithmetic_spans(shell_source))
    exact = parser._raw_text_is_exact(command, exact_source, substitutions, False)
    raw_available = exact and all(words is not None for words in shape)
    for index, segment in enumerate(token_segments):
        yield segment, (shape[index] if raw_available else None), shape[index]


def _check_command(
    command: str, *, git_env: dict[str, str] | None = None,
    git_cwd: str | None = None, git_context_override: bool = False, depth: int = 0,
    alias_shell: bool = False,
) -> str | None:
    if depth > 8:
        raise GuardError("shell/alias expansion is too deep")
    if (
        parser.classify_command(command, indirect=False) is parser.CommandClass.AMBIGUOUS
        and _embedded_mutation_candidate(command)
    ):
        return "ambiguous executable context contains protected repository mutation"

    # og-85w: знак результата арифметики неизвестен; проверяются оба чтения,
    # блок любого из них — блок команды. Признак — надмножество: `$((` в тексте после
    # склейки переносов. Сканер кавычек по сырому тексту здесь не годится: апостроф в
    # комментарии или теле heredoc и `$(\⏎(` прятали арифметику (Code Review PR #34, B1).
    has_arithmetic = "$((" in parser._splice_line_continuations(command)
    for negative in (False, True) if has_arithmetic else (False,):
        reason = _check_reading(
            command, negative=negative, has_arithmetic=has_arithmetic, git_env=git_env,
            git_cwd=git_cwd, git_context_override=git_context_override, depth=depth,
            alias_shell=alias_shell,
        )
        if reason:
            return reason
    return None


def _command_fully_literal(command: str) -> bool:
    """R2/K1: команда без раскрытий — по исходному тексту.

    Block-признаки: `$` или обратная кавычка вне одинарных кавычек (в том числе
    экранированные), неквотированный glob или brace-expansion, непустой список
    `_active_substitutions` или его неопределённость. Перечень опасных `${…}`/`$((…))`
    не ведётся: запись текста в переменную и его исполнение соседним словом
    закрывается целиком.
    """

    text = parser._splice_line_continuations(command)
    substitutions, uncertain = parser._active_substitutions(text)
    if substitutions or uncertain:
        return False
    shell_grammar = parser.shell_grammar
    quotes: List[str] = []
    single = double = escaped = False
    for char in text:
        if escaped:
            escaped = False
            quotes.append(shell_grammar.QUOTE_ESCAPED)
        elif single:
            single = char != "'"
            quotes.append(shell_grammar.QUOTE_SINGLE)
        elif char == "\\":
            escaped = True
            quotes.append(shell_grammar.QUOTE_ESCAPED)
        elif char == "'" and not double:
            single = True
            quotes.append(shell_grammar.QUOTE_SINGLE)
        elif char == '"':
            double = not double
            quotes.append(shell_grammar.QUOTE_DOUBLE)
        else:
            quotes.append(shell_grammar.QUOTE_DOUBLE if double else shell_grammar.QUOTE_NONE)
    if single or double or escaped:
        return False
    if any(
        char in "$`" and quote != shell_grammar.QUOTE_SINGLE
        for char, quote in zip(text, quotes)
    ):
        return False
    return not _active_pattern(text, quotes)


def _strip_allowed_redirects(words: Sequence[str]) -> List[str] | None:
    """R2: сегмент без перенаправлений, кроме `2>&1` и `>/dev/null`; иначе None."""

    result: List[str] = []
    index = 0
    while index < len(words):
        word = words[index]
        if word == "2" and words[index + 1 : index + 3] == [">&", "1"]:
            index += 3
            continue
        if word == ">" and words[index + 1 : index + 2] == ["/dev/null"] and not (
            result and _REDIRECT_FD.fullmatch(result[-1])
        ):
            index += 2
            continue
        if any(char in "<>" for char in word) and set(word) <= _REDIRECT_CHARS:
            return None
        result.append(word)
        index += 1
    return result


def _push_head_proof(command: str, segments: Sequence) -> int | None:
    """R2 (белый список v0.5–v0.9): индекс сегмента-push, для которого `HEAD`/`@` и push
    без refspec доказуемы чтением текущей ветки guard, или None.

    Вся команда литеральная (K1); каждый сегмент — ровно `git` и сразу подкоманда, без
    глобальных опций, присваиваний и обёрток (G1, L3); push ровно один, соседи — только
    `git add` (литеральные пути, `-A`/`-u`/`--all`), `git commit` (`-m`, `-a`, `--amend`,
    `--no-edit`, `-S`) и `git status`; перенаправления — только `2>&1` и `>/dev/null`.
    """

    if not _command_fully_literal(command):
        return None
    push_index: int | None = None
    for index, (segment, _, _) in enumerate(segments):
        words = _strip_allowed_redirects(list(segment))
        if words is None or len(words) < 2 or words[0] != "git":
            return None
        subcommand, rest = words[1], words[2:]
        if subcommand == "push":
            if push_index is not None:
                return None
            push_index = index
        elif subcommand == "status":
            continue
        elif subcommand == "add":
            if any(word.startswith("-") and word not in {"-A", "-u", "--all", "--"} for word in rest):
                return None
        elif subcommand == "commit":
            position = 0
            while position < len(rest):
                word = rest[position]
                if word == "-m" and position + 1 < len(rest):
                    position += 2
                elif word in {"-a", "--amend", "--no-edit", "-S"}:
                    position += 1
                else:
                    return None
        else:
            return None
    return push_index


def _check_reading(
    command: str, *, negative: bool, has_arithmetic: bool,
    git_env: dict[str, str] | None, git_cwd: str | None, git_context_override: bool,
    depth: int, alias_shell: bool,
) -> str | None:
    segments = list(_segments(command, negative))
    # og-85w: при IFS из цифр результат `$((…))` дробится на несколько слов, и число
    # слов argv не доказать. Дополнительные поля — пустые или цифровые позиционные
    # слова; обход через них не найден, но для прямого вызова gh/git — fail-closed.
    # `IFS` ищется в разобранных словах: тело heredoc (сообщение коммита) — данные.
    words = [word for segment, _, _ in segments for word in segment]
    if (
        has_arithmetic
        # Признак ищется в исходном тексте участков (Q1): `${IFS:=0}` и `$((IFS=0))` —
        # маркеры, в тексте которых `IFS` нет (Code Review 2ee240c, B3).
        and any("IFS" in _unmark(word) for word in words)
        and any(_basename(word) in {"gh", "git"} for word in words)
    ):
        raise GuardError("IFS with arithmetic expansion cannot prove gh/git argv")
    # Для !alias доказуем только отдельный вызов и его разобранные обёртки.
    # Составная оболочка может менять cwd/env между сегментами; не подменяем
    # её интерпретацию проверкой каждого сегмента в исходном Git-контексте.
    if alias_shell and (len(segments) != 1 or parser._arithmetic_spans(command)):
        raise GuardError("compound shell alias cannot prove stable Git context")
    # P6.1: относительный путь тела PR проверяется от каталога guard; любая смена
    # каталога в команде (`cd`, `pushd`, `popd` в любом сегменте) отменяет доказательство.
    # Смену каталога внутри строки (`eval "cd …"`, `trap 'cd …' DEBUG`) по словам не
    # увидеть, поэтому путь тела доказуем, только если вся команда — один сегмент
    # (Code Review PR #31 на 709cf43).
    cwd_changes = len(segments) != 1 or any(
        _basename(word) in _CWD_CHANGING_COMMANDS for segment, _, _ in segments for word in segment
    )
    # R2 (план push): `HEAD`/`@` и push без refspec доказуемы только для команды верхнего
    # уровня, где push — единственный литеральный `git push`.
    head_push_index = (
        _push_head_proof(command, segments) if depth == 0 and not alias_shell else None
    )
    for index, (segment, raw_words, shape_words) in enumerate(segments):
        segment, raw_words, shape_words = _strip_segment_redirects(segment, raw_words, shape_words)
        reason = _check_words(segment, git_env=git_env, git_cwd=git_cwd,
                              git_context_override=git_context_override, depth=depth,
                              alias_shell=alias_shell, raw_words=raw_words,
                              cwd_changes=cwd_changes, shape_words=shape_words,
                              head_push_allowed=index == head_push_index)
        if reason:
            return reason
    # og-pzl: значение, которое bash вычисляет повторно (`${X@P}`, `${!X}`, арифметика по
    # имени переменной, имя-аргумент встроенной с индексом), исполняет скрытую подстановку.
    # Проверка — после прежних правил, чтобы их причины отказа не менялись.
    indirect = parser.indirect_expansion_violation(command)
    if indirect:
        raise GuardError(
            f"{_INDIRECT_REASON}: {indirect}; use [ \"$n\" -gt 0 ] (test does not re-evaluate) "
            "or awk for arithmetic"
        )
    return None


def _utf8_stderr() -> None:
    """Писать причину отказа в UTF-8 независимо от кодировки консоли.

    Текст отказа P4 содержит кириллицу. Без PYTHONIOENCODING (Windows без UTF-8 mode,
    локаль C) stderr Python пишет в ANSI code page или ASCII с backslashreplace, и
    совет доходил как `\\uXXXX`. Прежние причины guard были ASCII и этого не выявляли.
    Вердикт и код возврата не меняются; при неудаче перенастройки вывод остаётся прежним.
    """

    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
    except (AttributeError, ValueError, OSError):
        pass


def main() -> int:
    _utf8_stderr()
    raw = sys.stdin.read()
    try:
        reason = _check_command(_payload_command(raw))
    except Exception as exc:
        print(
            f"BLOCKED fail-secure: repository mutation guard could not prove safety: {exc}",
            file=sys.stderr,
        )
        return EXIT_BLOCK
    if reason:
        print(
            f"BLOCKED: {reason}. Use a working branch/PR; merge remains operator-only.",
            file=sys.stderr,
        )
        return EXIT_BLOCK
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

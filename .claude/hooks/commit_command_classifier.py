#!/usr/bin/env python3
"""Семантическая классификация Bash-команд для commit test-gate.

Публичный API: ``classify_command(command)`` возвращает один из трёх классов:
``ordinary``, ``commit`` или ``ambiguous``. Последние два обязаны запускать гейт.
CLI ``classify-hook`` дополнительно разбирает payload PreToolUse, чтобы shell-handler
не держал вторую реализацию распознавания команды.
"""

from __future__ import annotations

import os
import sys

# Каталог обработчиков не имеет права участвовать в разрешении имён модулей.
# Python сам ставит каталог запускаемого скрипта первым в sys.path, поэтому
# одноимённый файл рядом подменяет модуль стандартной библиотеки, а подменённый
# предикат отключается молча — с кодом «пропустить». Убираем каталог из пути ДО
# первого импорта стандартной библиотеки; соседние модули пакета грузятся ниже
# по явному пути файла. При импорте в качестве библиотеки (тесты) sys.path не
# трогаем: там разрешение имён — забота вызывающего.
#
# Сверка идёт по разрешённым путям: интерпретатор кладёт в пути поиска путь с
# раскрытыми символьными ссылками, а `abspath` их сохраняет.
_HOOK_DIR = os.path.dirname(os.path.abspath(__file__))
if __name__ == "__main__":
    _EXCLUDED_DIR = os.path.realpath(_HOOK_DIR)
    sys.path[:] = [
        entry
        for entry in sys.path
        if os.path.realpath(entry or os.getcwd()) != _EXCLUDED_DIR
    ]

import importlib.util  # noqa: E402 — только после очистки sys.path
import json  # noqa: E402
import re  # noqa: E402
import shlex  # noqa: E402
from dataclasses import dataclass  # noqa: E402
from enum import Enum  # noqa: E402
from typing import Iterable, List, Optional, Sequence, Tuple  # noqa: E402


def _load_sibling(name: str):
    """Загрузить соседний модуль пакета обработчиков по явному пути файла.

    Отказ загрузки обязан быть громким: молчаливое отключение предиката —
    это пропуск. Исключение поднимается наружу и превращается в блокировку
    вызывающим гейтом.
    """

    path = os.path.join(_HOOK_DIR, name + ".py")
    existing = sys.modules.get(name)
    if existing is not None and getattr(existing, "__file__", None):
        try:
            if os.path.samefile(existing.__file__, path):
                return existing
        except OSError:
            pass
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"не найден модуль пакета обработчиков: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


# Правило «где начинается слово и где комментарий» — общее на пакет и живёт
# ровно в одном экземпляре. Классификатор его ИМПОРТИРУЕТ; собственной копии
# набора метасимволов или функции у него нет.
shell_grammar = _load_sibling("shell_grammar")
word_continuation_positions = shell_grammar.word_continuation_positions

# Нормализация продолжения строки и границы тел heredoc — тоже общие на пакет:
# гейт публикации (`analyze_shell`) и гейт коммита выполняют их из одного
# источника, иначе класс «перенос строки распадается на две команды» был бы
# закрыт на одном гейте из двух. Собственных копий у классификатора нет.
_HeredocSpan = shell_grammar.HeredocSpan
_read_heredoc_word = shell_grammar.read_heredoc_word
_heredoc_spans = shell_grammar.heredoc_spans
_splice_line_continuations = shell_grammar.splice_line_continuations
# Сырые сегменты с признаком кавычек — тоже из общего модуля (P3a и guard, P1).
_raw_segments = shell_grammar.raw_segments


class CommandClass(str, Enum):
    ORDINARY = "ordinary"
    COMMIT = "commit"
    AMBIGUOUS = "ambiguous"


_CLASS_PRIORITY = {
    CommandClass.ORDINARY: 0,
    CommandClass.AMBIGUOUS: 1,
    CommandClass.COMMIT: 2,
}

_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_DYNAMIC = re.compile(r"[$`*?\[\]{}]")
_LITERAL_CODE_WORD = re.compile(r"[A-Za-z0-9_./=@:+-]+")
_CONTROL_PREFIXES = {"if", "then", "elif", "while", "until", "do", "else", "!", "{"}
_COMMAND_SEPARATORS = set(";&|()\n")

_GIT_NO_VALUE_OPTIONS = {
    # `--version` печатает версию и подкоманду не запускает: при `git --version
    # <подкоманда>` git печатает версию и подкоманду игнорирует. Поэтому дальше
    # по циклу разбора команда остаётся без подкоманды и получает ordinary.
    # `--help` сюда НЕ входит: с ним git открывает просмотрщик справки, заданный
    # конфигурацией (U2-i3woa). `-h` тоже не входит — он разбирается отдельной
    # веткой в `_classify_git`, потому что признаётся чтением только терминально.
    "--version",
    "-p",
    "--paginate",
    "-P",
    "--no-pager",
    "--no-replace-objects",
    "--bare",
    "--literal-pathspecs",
    "--glob-pathspecs",
    "--noglob-pathspecs",
    "--icase-pathspecs",
    "--no-optional-locks",
}
_GIT_VALUE_OPTIONS = {
    "-C",
    "-c",
    "--git-dir",
    "--work-tree",
    "--namespace",
    "--super-prefix",
    "--config-env",
}
_GIT_VALUE_PREFIXES = (
    "-C",
    "-c",
    "--git-dir=",
    "--work-tree=",
    "--namespace=",
    "--super-prefix=",
    "--config-env=",
    "--exec-path=",
)

# Git aliases не могут перекрыть встроенную подкоманду. Доверяем только узкому
# переносимому ядру builtins, которое использует U2 workflow; optional porcelain
# (scalar/svn/p4), внешние ``git-<name>`` и новые команды сюда не добавляются.
# Неизвестное имя может быть alias из local/global/system config или
# GIT_CONFIG_COUNT и потому обязано запускать test-gate fail-closed.
# Стабильные встроенные подкоманды git: их alias затенить НЕ может (git
# игнорирует alias, совпадающий с именем builtin), поэтому риска «alias -> commit»
# нет и полный test-gate им не нужен. Сюда НЕ входят:
#   - подкоманды, создающие коммит на текущей ветке (`commit`, `cherry-pick`,
#     `revert`);
#   - подкоманды-НОСИТЕЛИ произвольных вложенных команд: `submodule foreach …` и
#     `bisect run …` исполняют переданную им команду; `git grep -O<cmd>` /
#     `--open-files-in-pager=<cmd>` исполняет команду через shell и может создать
#     коммит на ТЕКУЩЕЙ ветке. В allowlist их нет (обычный `grep` как
#     самостоятельная команда носителем не является и остаётся в non-carrier).
# Для них гейт остаётся консервативным (ambiguous -> прогон тестов).
# Опции sed, доказанно не дающие ни записи, ни запуска команд. Всё, чего здесь
# нет, отменяет доказательство целиком: `-f`/`--file` прячет текст программы,
# `-i`/`--in-place` пишет файл, `-s`/`--separate` и прочее остаётся
# консервативным по принципу fail-closed.
_SED_PROVEN_READONLY_OPTIONS = {
    "-n",
    "--quiet",
    "--silent",
    "-E",
    "-r",
    "--regexp-extended",
    "-z",
    "--null-data",
    "--posix",
}
# Те же короткие флаги буквами — для слипшейся формы вида `-nE`.
_SED_PROVEN_READONLY_SHORT = set("nErz")
# Символы, из которых может состоять НЕ закавыченная программа sed, чтобы её
# нельзя было раскрыть shell'ом: цифры, адресный `$`, разделители и команды
# whitelist'а. `$` здесь безопасен только потому, что вся строка сверяется
# грамматикой ниже: `$` допускается лишь как адрес последней строки.
_SED_INERT_BARE_PROGRAM_CHARS = set("0123456789$,;pdq= ")

_STABLE_BUILTIN_GIT_SUBCOMMANDS = {
    "add",
    "apply",
    "blame",
    "branch",
    "cat-file",
    "check-ref-format",
    "checkout",
    "clean",
    "clone",
    "config",
    "describe",
    "diff",
    "fetch",
    "for-each-ref",
    "gc",
    "hash-object",
    "init",
    "log",
    "ls-files",
    "ls-remote",
    "ls-tree",
    "merge",
    "mv",
    "pull",
    "push",
    "rebase",
    "reflog",
    "remote",
    "reset",
    "restore",
    "rev-list",
    "rev-parse",
    "rm",
    "show",
    "show-ref",
    "stash",
    "status",
    "switch",
    "symbolic-ref",
    "tag",
    "update-index",
    "update-ref",
    "worktree",
    "write-tree",
    # Подкоманды только для чтения (U2-e5d9a, K-1/K-2). Критерий добавления:
    # подкоманда не создаёт коммит и не исполняет внешнюю команду ни одной
    # своей опцией. `grep` (`-O`), `submodule` (`foreach`), `bisect` (`run`),
    # `difftool`/`mergetool` критерию не отвечают и намеренно остаются вне
    # списка. Исполнение через глобальный `-c` критерием не покрывается — это
    # отдельный, пре-существующий класс (`U2-i3woa`). Блок стоит отдельно от
    # алфавитного ядра выше намеренно: так видно, что добавил именно этот PR.
    "check-attr",
    "check-ignore",
    "check-mailmap",
    "count-objects",
    "merge-base",
    "name-rev",
    "patch-id",
    "show-branch",
    "stripspace",
    "var",
    "version",
}
_SHELL_NO_EXEC_OPTIONS = {"--help", "--version"}
_SHELL_OPERAND_OPTIONS = {"--init-file", "--rcfile", "-O", "+O", "-o", "+o"}
_SHELL_NO_OPERAND_OPTIONS = {
    "--norc",
    "--noprofile",
    "--posix",
    "--restricted",
    "--verbose",
}
_SHELL_SHORT_FLAG_CHARS = set("abefhkmnptuvxBCEHPTlrsD")

# Команды из этого списка потребляют операнды как данные и не используют их как
# локальную shell-команду. Им разрешены динамические аргументы без ложного
# запуска полного test-gate. Для любого другого неизвестного executable действует
# candidate-scoped граница: literal payload'ы и суффиксы, которые могут быть
# вложенной командой, проверяются fail-closed (nice/sudo/xargs/будущие wrappers
# не нужно перечислять). Обычный динамический data-аргумент сам по себе не
# запускает полный test-gate.
#
# ``awk``/``sed`` сюда НЕ входят: они НОСИТЕЛИ произвольных команд (у sed — команда
# ``e`` и флаг ``s///e``, у awk — ``system()``, pipe/coprocess). Для обоих есть узкие
# доказательства ниже (``_classify_proven_inert_awk``/``_classify_proven_inert_sed``):
# ordinary получает только литеральная программа из whitelist без исполнения и
# записи. Доказательство применяется к всему источнику из одной команды и к сырому
# тексту каждого простого сегмента (рядом с ``;``, ``&&``, ``|``). Все остальные формы
# остаются fail-closed — без превращения awk/sed в data-only allowlist.
_NON_CARRIER_COMMANDS = {
    ":",
    "[",
    "basename",
    "cat",
    "cmp",
    "cut",
    "date",
    "df",
    "diff",
    "dirname",
    "du",
    "echo",
    "false",
    "file",
    "grep",
    "head",
    "id",
    "jq",
    "ls",
    "md5",
    "md5sum",
    "pwd",
    "printf",
    "readlink",
    "realpath",
    "rg",
    "shasum",
    "sha256sum",
    "sort",
    "stat",
    "tail",
    "tee",
    "test",
    "tr",
    "true",
    "uname",
    "uniq",
    "wc",
    # `which` печатает путь к файлу и аргумент НЕ исполняет, поэтому слово `git`
    # в его argv не является вложенной командой. Пополнение списка одновременно
    # выключает скан guard'а на литеральную мутацию в аргументах (`which 'gh pr
    # merge 1'` → allow) — это разрешённое ослабление по плану U2-e5d9a §3.1,
    # верное ровно потому, что аргумент не исполняется.
    "which",
    "whoami",
}


def _starts_comment(text: str, index: int, continuations=frozenset()) -> bool:
    """Начинает ли ``#`` по индексу комментарий shell (вызывать вне кавычек).

    Правило живёт не здесь, а в общем модуле пакета ``shell_grammar``: обе
    копии уже расходились, и расхождение читалось как «пропустить». Обёртка
    оставлена только ради имени, привычного остальным сканерам файла.

    ``continuations`` — позиции закрывающих скобок подстановок, за которыми
    слово продолжается и решётка комментария НЕ открывает. Вычисляются один раз
    на текст через ``shell_grammar.word_continuation_positions``.
    """

    return shell_grammar.is_comment_start(
        text, index, word_continuations=continuations
    )


def _comment_end(text: str, index: int) -> int:
    """Конец комментария по общему правилу пакета."""

    return shell_grammar.comment_end(text, index)


def _comment_spans(text: str) -> List[Tuple[int, int]]:
    """Границы комментариев shell по общему сканеру пакета.

    Сканер учитывает кавычки, вложенность скобок и сами комментарии. Тела
    heredoc он не знает: их обязан замаскировать вызывающий, иначе решётка в
    данных команды будет принята за комментарий.
    """

    return shell_grammar.comment_spans(text)


def _blank_ranges(source: str, ranges: Iterable[Tuple[int, int]]) -> str:
    """Затирает диапазоны пробелами, сохраняя переводы строки-разделители."""

    masked = list(source)
    for start, end in ranges:
        for index in range(max(start, 0), min(end, len(masked))):
            if masked[index] not in "\r\n":
                masked[index] = " "
    return "".join(masked)


def _merge(classes: Iterable[CommandClass]) -> CommandClass:
    result = CommandClass.ORDINARY
    for candidate in classes:
        if _CLASS_PRIORITY[candidate] > _CLASS_PRIORITY[result]:
            result = candidate
    return result


def _classify_proven_inert_awk(command: str) -> Optional[CommandClass]:
    """Узкий fast-path для прямого literal awk без запуска внешних команд.

    Generic opaque-classifier правильно считает awk carrier'ом: awk умеет
    `system()`, pipe/coprocess и command-|getline. Но из-за этого обычное
    single-quoted поле `$1` выглядит shell-динамикой и становилось ambiguous.

    Здесь доказывается только узкая форма:
    - один прямой awk/gawk/mawk/nawk invocation;
    - программа — ОДИН single-quoted shell token (никакой shell expansion);
    - нет -f/--file и неизвестных options;
    - в программе нет известных execution primitives.

    Любая неопределённость возвращает None и уходит в общий fail-closed путь.
    """

    try:
        lexer = shlex.shlex(
            command, posix=False, punctuation_chars=";&|()<>\n"
        )
        lexer.whitespace = " \t\r"
        lexer.whitespace_split = True
        lexer.commenters = ""
        words = list(lexer)
    except ValueError:
        return None

    if not words:
        return None
    if any(
        token and set(token).issubset(_COMMAND_SEPARATORS | set("<>"))
        for token in words
    ):
        return None

    executable = _basename(words[0])
    if executable not in {"awk", "gawk", "mawk", "nawk"}:
        return None

    index = 1
    while index < len(words):
        option = words[index]
        if option == "--":
            index += 1
            break
        if option in ("-f", "--file") or option.startswith(("-f", "--file=")):
            return CommandClass.AMBIGUOUS
        if option in ("-F", "-v"):
            if index + 1 >= len(words):
                return CommandClass.AMBIGUOUS
            index += 2
            continue
        if option.startswith("-F") and option != "-F":
            index += 1
            continue
        if option.startswith("-v") and option != "-v":
            index += 1
            continue
        if option.startswith("-"):
            return None
        break

    if index >= len(words):
        return CommandClass.AMBIGUOUS

    raw_program = words[index]
    if len(raw_program) < 2 or not (
        raw_program.startswith("'") and raw_program.endswith("'")
    ):
        return None
    program = raw_program[1:-1]

    # Conservative execution surface. A bare pipe is blocked even inside an awk
    # regexp (e.g. /a|b/): false block is preferable to missing print|command.
    if re.search(r"(?<![A-Za-z0-9_])system\s*\(", program):
        return CommandClass.AMBIGUOUS
    if "|" in program:
        return CommandClass.AMBIGUOUS
    if re.search(r"(?<![A-Za-z0-9_])getline(?![A-Za-z0-9_])", program):
        return CommandClass.AMBIGUOUS
    if re.search(r"(^|[^A-Za-z0-9_])@load(?![A-Za-z0-9_])", program):
        return CommandClass.AMBIGUOUS

    # Program is proven not to have an external-execution primitive. Remaining
    # operands are awk data/assignments; active command substitutions outside
    # the single-quoted program are rejected before this proof is used.
    return CommandClass.ORDINARY


def _sed_program_is_proven_inert(program: str) -> bool:
    """Узкая доказуемо-инертная грамматика sed-программы.

    Доказывается НЕ «в программе нет опасного», а «программа целиком состоит из
    разрешённого». Перечислять опасное у sed нельзя: синтаксис контекстно
    зависим (адреса, произвольный разделитель у ``s``, фигурные блоки), и любой
    перечень «запрещённых букв» обходится сменой разделителя. Поэтому здесь
    whitelist: адрес плюс одна из команд печати/пропуска, ничего больше.

    Разрешено: ``p``, ``d``, ``q``, ``=`` с необязательным адресом ``N``,
    ``N,M``, ``$``, ``N,$``; несколько таких команд через ``;`` или перевод
    строки. Всё остальное — включая ``s///`` в любой форме, ``e``, ``w``/``W``,
    ``r``/``R``, фигурные блоки и отрицание ``!`` — доказательству не подлежит
    и уходит в общий консервативный путь.
    """

    parts = re.split(r"[;\n]", program)
    if not parts:
        return False
    for part in parts:
        if not re.fullmatch(
            r"\s*(?:(?:\d+|\$)(?:,(?:\d+|\$))?)?\s*[pdq=]\s*", part
        ):
            return False
    return True


def _classify_proven_inert_sed(command: str) -> Optional[CommandClass]:
    """Узкий fast-path для прямого read-only sed без записи и запуска команд.

    Generic opaque-classifier правильно считает sed carrier'ом: у sed есть
    команда ``e`` и флаг ``s///e`` (запуск команды), ``w``/``W`` и флаг
    ``s///w`` (запись файла), ``r``/``R`` (чтение файла) и ``-i`` (правка на
    месте). Из-за этого обычное чтение диапазона строк — ``sed -n '1,5p'`` —
    становилось ambiguous, и после введения безусловного блока ambiguous любое
    чтение скрипта через sed перестало исполняться (Code Review PR #759, C-2).

    Здесь доказывается только узкая форма:
    - один прямой sed/gsed invocation, без разделителей команд и редиректов;
    - программа — ОДИН литеральный token без shell-раскрытия (single-quoted либо
      заведомо инертный набор символов), заданный операндом или через ``-e``;
    - программа целиком укладывается в whitelist ``_sed_program_is_proven_inert``;
    - из опций разрешены только заведомо read-only; ``-f``/``--file`` (текст
      программы не виден), ``-i``/``--in-place`` (запись), ``-s``/``--separate``
      и любая неизвестная опция доказательству не подлежат.

    Любая неопределённость возвращает ``None`` и уходит в общий fail-closed путь.
    Функция умеет только переводить ambiguous -> ordinary и никогда не ослабляет
    более сильный вердикт: ``CommandClass.COMMIT`` отсюда вернуться не может.
    """

    try:
        lexer = shlex.shlex(
            command, posix=False, punctuation_chars=";&|()<>\n"
        )
        lexer.whitespace = " \t\r"
        lexer.whitespace_split = True
        lexer.commenters = ""
        words = list(lexer)
    except ValueError:
        return None

    if not words:
        return None
    if any(
        token and set(token).issubset(_COMMAND_SEPARATORS | set("<>"))
        for token in words
    ):
        return None

    if _basename(words[0]) not in {"sed", "gsed"}:
        return None

    programs: List[str] = []
    operands: List[str] = []
    index = 1
    end_of_options = False
    while index < len(words):
        word = words[index]
        if end_of_options or not word.startswith("-") or word == "-":
            operands.append(word)
            index += 1
            continue
        if word == "--":
            end_of_options = True
            index += 1
            continue
        if word in ("-e", "--expression"):
            if index + 1 >= len(words):
                return None
            programs.append(words[index + 1])
            index += 2
            continue
        if word.startswith("--expression="):
            programs.append(word[len("--expression=") :])
            index += 1
            continue
        if word in _SED_PROVEN_READONLY_OPTIONS:
            index += 1
            continue
        if word.startswith("--"):
            return None
        # Слипшиеся короткие флаги: каждая буква обязана быть из доказанного
        # read-only набора. Одна незнакомая буква отменяет доказательство целиком.
        if not set(word[1:]) or not set(word[1:]).issubset(_SED_PROVEN_READONLY_SHORT):
            return None
        index += 1

    if not programs:
        if not operands:
            return None
        programs.append(operands.pop(0))

    for raw_program in programs:
        if _is_dynamic(raw_program):
            return None
        if len(raw_program) >= 2 and raw_program[0] == "'" and raw_program[-1] == "'":
            program = raw_program[1:-1]
            if "'" in program:
                return None
        elif set(raw_program).issubset(_SED_INERT_BARE_PROGRAM_CHARS):
            program = raw_program
        else:
            return None
        if not _sed_program_is_proven_inert(program):
            return None

    for operand in operands:
        if _is_dynamic(operand):
            return None

    # Программа доказанно состоит только из печати/пропуска строк, запись и
    # запуск команд ей недоступны, операнды — обычные пути без shell-раскрытия.
    return CommandClass.ORDINARY


def _basename(word: str) -> str:
    name = os.path.basename(word.rstrip("/"))
    # Git Bash выполняет имена через регистронезависимый Windows lookup как с
    # явным ``.exe``, так и без него. Нормализуем оба измерения вместе, иначе
    # ``GIT commit`` обходит классификатор, хотя запускает тот же git.exe.
    normalized = name.lower()
    return normalized[:-4] if normalized.endswith(".exe") else normalized


def _is_dynamic(word: str) -> bool:
    return bool(_DYNAMIC.search(word))


def _read_parenthesized(text: str, opening: int) -> Tuple[str, int, bool]:
    """Возвращает содержимое ``(...)``, индекс после него и признак закрытия."""

    depth = 0
    single = False
    double = False
    escaped = False
    index = opening
    while index < len(text):
        char = text[index]
        if escaped:
            escaped = False
            index += 1
            continue
        if char == "\\" and not single:
            escaped = True
            index += 1
            continue
        if char == "'" and not double:
            single = not single
            index += 1
            continue
        if char == '"' and not single:
            double = not double
            index += 1
            continue
        if single:
            index += 1
            continue
        if double:
            # Скобка в двойных кавычках подстановку не закрывает: `$(echo ")")` — одна
            # подстановка (план P0, R1b). Вложенная `$(…)` в кавычках разбирается заново.
            if text.startswith("$(", index):
                _, index, closed = _read_parenthesized(text, index + 1)
                if not closed:
                    return text[opening + 1 :], len(text), False
                continue
            index += 1
            continue
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return text[opening + 1 : index], index + 1, True
        index += 1
    return text[opening + 1 :], len(text), False


def _active_substitutions(command: str) -> Tuple[List[str], bool]:
    """Извлекает исполняемые ``$()``, backticks и process substitutions.

    Одинарные кавычки отключают подстановки; двойные — нет. Арифметическая
    подстановка ``$((...))`` исполняемой shell-командой не считается.
    """

    payloads: List[str] = []
    uncertain = False
    single = False
    double = False
    escaped = False
    index = 0
    while index < len(command):
        char = command[index]
        if escaped:
            escaped = False
            index += 1
            continue
        if char == "\\" and not single:
            escaped = True
            index += 1
            continue
        if char == "'" and not double:
            single = not single
            index += 1
            continue
        if char == '"' and not single:
            double = not double
            index += 1
            continue
        if single:
            index += 1
            continue

        if command.startswith("$(", index):
            payload, end, closed = _read_parenthesized(command, index + 1)
            # Арифметика — только при смежном закрытии ``))``; ``$( (cmd) )`` с
            # несмежным закрытием оболочка исполняет как подстановку команды.
            arithmetic = command.startswith("$((", index) and _is_arithmetic_close(
                command, end
            )
            if arithmetic:
                # `$((` — всегда арифметика: shell ВЫЧИСЛЯЕТ выражение, а не
                # исполняет его как команду. Голое выражение (`w*h`, `2**8`)
                # командой не является, поэтому в общий список носителей НЕ
                # добавляется — иначе метасимвол `*` читался бы как glob и делал
                # обычную команду `x=$((w*h))` неоднозначной. Вложенные РЕАЛЬНЫЕ
                # подстановки внутри арифметики исполняются — их извлекаем.
                inner_payloads, inner_uncertain = _active_substitutions(payload)
                payloads.extend(inner_payloads)
                uncertain = uncertain or inner_uncertain
            else:
                payloads.append(payload)
            uncertain = uncertain or not closed
            index = end
            continue
        if char in "<>" and index + 1 < len(command) and command[index + 1] == "(":
            payload, end, closed = _read_parenthesized(command, index + 1)
            payloads.append(payload)
            uncertain = uncertain or not closed
            index = end
            continue
        if char == "`":
            end = index + 1
            tick_escaped = False
            while end < len(command):
                if tick_escaped:
                    tick_escaped = False
                elif command[end] == "\\":
                    tick_escaped = True
                elif command[end] == "`":
                    break
                end += 1
            if end >= len(command):
                uncertain = True
                index = len(command)
            else:
                payloads.append(command[index + 1 : end])
                index = end + 1
            continue
        index += 1
    return payloads, uncertain


# --- План P0 (2026-12-11-guard-dynamic-argv), Q1: динамика как одно слово-маркер ----
#
# Токенизатор режет неквотированные `$(…)`/`<(…)`/`>(…)` по скобкам на отдельные
# сегменты, а затёртая `$((…))` исчезает из argv: guard терял границы argv простого
# вызова. Guard поэтому токенизирует текст, где каждый динамический участок заменён
# маркером: `$` + буквы и цифры, без пунктуации shlex, — маркер приклеивается к
# соседним символам так же, как исходная запись, и простой вызов остаётся одним
# сегментом. Вид участка и контекст кавычек записаны в тексте самого маркера: через
# обёртки (`env`, `command`, `xargs`) проходит только список строк, и отдельная
# таблица там терялась бы. Классификатор маркеры не использует.
DYNAMIC_COMMAND = "C"  # $(…), обратные кавычки: значение — любые слова, в т.ч. опции
DYNAMIC_PROCESS = "P"  # <(…), >(…): одно слово /dev/fd/N
DYNAMIC_ARITHMETIC = "A"  # $((…)): число
DYNAMIC_PARAMETER = "V"  # $name, ${…}, $1, $?, …: без кавычек — word splitting и glob
DYNAMIC_MULTI_WORD = "M"  # $@, $*, ${a[@]} и прочие ${…} с @/*: несколько слов и в кавычках
DYNAMIC_STRING = "S"  # знак `$` у $'…' и $"…": значение после декодирования неизвестно
_DYNAMIC_MARKER = re.compile(r"\$OGM([CPAVMS])([QU])([0-9]+)Z")
_NAME_START = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz_")
_NAME_CHARS = _NAME_START | set("0123456789")


def _read_braced(text: str, opening: int, single_quotes: bool = True) -> Tuple[int, bool]:
    """Индекс за парной ``}`` раскрытия ``${…}`` и признак закрытия.

    Кавычки, экранирование, вложенные ``$(…)`` и обратные кавычки учитываются по тем
    же правилам, что в ``_read_parenthesized``: незакрытая запись не размечается и
    остаётся исходным текстом.
    """

    depth = 0
    single = False
    double = False
    escaped = False
    index = opening
    while index < len(text):
        char = text[index]
        if escaped:
            escaped = False
            index += 1
            continue
        if char == "\\" and not single:
            escaped = True
            index += 1
            continue
        if char == "'" and not double and single_quotes:
            single = not single
            index += 1
            continue
        if char == '"' and not single:
            double = not double
            index += 1
            continue
        if single:
            index += 1
            continue
        if text.startswith("$(", index):
            _, index, closed = _read_parenthesized(text, index + 1)
            if not closed:
                return len(text), False
            continue
        if char == "`":
            close = text.find("`", index + 1)
            if close < 0:
                return len(text), False
            index = close + 1
            continue
        if double:
            index += 1
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index + 1, True
        index += 1
    return len(text), False


def _dynamic_spans(command: str) -> List[Tuple[int, int, str, bool]]:
    """Динамические участки текста: (начало, конец, вид, в двойных кавычках).

    Обход кавычек повторяет ``_active_substitutions``: участки подстановок совпадают
    с теми, чьи тела она извлекает. Сверх подстановок размечаются раскрытия
    параметров и знак ``$`` у ``$'…'``/``$"…"``. Незакрытая подстановка размечается до
    конца текста; её неопределённость уже сообщает ``_active_substitutions``.
    """

    spans: List[Tuple[int, int, str, bool]] = []
    single = False
    double = False
    escaped = False
    index = 0
    length = len(command)
    while index < length:
        char = command[index]
        if escaped:
            escaped = False
            index += 1
            continue
        if char == "\\" and not single:
            escaped = True
            index += 1
            continue
        if char == "'" and not double:
            single = not single
            index += 1
            continue
        if char == '"' and not single:
            double = not double
            index += 1
            continue
        if single:
            index += 1
            continue

        if command.startswith("$(", index):
            _, end, _ = _read_parenthesized(command, index + 1)
            arithmetic = command.startswith("$((", index) and _is_arithmetic_close(
                command, end
            )
            kind = DYNAMIC_ARITHMETIC if arithmetic else DYNAMIC_COMMAND
            spans.append((index, end, kind, double))
            index = end
            continue
        if char in "<>" and index + 1 < length and command[index + 1] == "(":
            _, end, _ = _read_parenthesized(command, index + 1)
            spans.append((index, end, DYNAMIC_PROCESS, double))
            index = end
            continue
        if char == "`":
            end = index + 1
            tick_escaped = False
            while end < length:
                if tick_escaped:
                    tick_escaped = False
                elif command[end] == "\\":
                    tick_escaped = True
                elif command[end] == "`":
                    break
                end += 1
            end = min(end + 1, length)
            spans.append((index, end, DYNAMIC_COMMAND, double))
            index = end
            continue
        if char == "$" and index + 1 < length:
            following = command[index + 1]
            if following == "{":
                end, closed = _read_braced(command, index + 1)
                if closed:
                    body = command[index + 2 : end - 1]
                    # `${a[@]}`, `${@:2}`, `${!p*}` дают несколько слов и в кавычках;
                    # прочие `@`/`*` внутри (`${x%@*}`) — тот же вид, это только строже.
                    kind = (
                        DYNAMIC_MULTI_WORD
                        if "@" in body or "*" in body
                        else DYNAMIC_PARAMETER
                    )
                    spans.append((index, end, kind, double))
                    index = end
                    continue
            elif following in _NAME_START:
                end = index + 2
                while end < length and command[end] in _NAME_CHARS:
                    end += 1
                spans.append((index, end, DYNAMIC_PARAMETER, double))
                index = end
                continue
            elif following in "@*":
                spans.append((index, index + 2, DYNAMIC_MULTI_WORD, double))
                index += 2
                continue
            elif following.isdigit() or following in "#?$!-":
                spans.append((index, index + 2, DYNAMIC_PARAMETER, double))
                index += 2
                continue
            elif following in "'\"" and not double:
                # Размечается только знак `$`: кавычки дальше обходятся как обычно,
                # поэтому состояние кавычек совпадает с ``_active_substitutions``.
                spans.append((index, index + 1, DYNAMIC_STRING, False))
                index += 1
                continue
        index += 1
    return spans


def _dynamic_marker(kind: str, quoted: bool, number: int) -> str:
    return f"$OGM{kind}{'Q' if quoted else 'U'}{number}Z"


def _mark_dynamic(source: str) -> str:
    """Текст для токенизации guard: каждый динамический участок — один маркер."""

    return _mark_dynamic_spans(source)[0]


def _mark_dynamic_spans(source: str, first: int = 0) -> Tuple[str, List[Tuple[str, str]]]:
    """То же, что ``_mark_dynamic``, и пары (маркер, исходный текст участка).

    Нумерация с ``first``: вызывающий держит маркеры разных разборов различимыми и
    по парам восстанавливает исходный текст для прежних проверок по тексту слов.
    """

    parts: List[str] = []
    originals: List[Tuple[str, str]] = []
    last = 0
    for number, (start, end, kind, quoted) in enumerate(_dynamic_spans(source), first):
        marker = _dynamic_marker(kind, quoted, number)
        parts.append(source[last:start])
        parts.append(marker)
        originals.append((marker, source[start:end]))
        last = end
    parts.append(source[last:])
    return "".join(parts), originals


def _dynamic_markers(word: str) -> List[Tuple[int, int, str, bool]]:
    """Маркеры в слове: (начало, конец, вид, в двойных кавычках)."""

    return [
        (match.start(), match.end(), match.group(1), match.group(2) == "Q")
        for match in _DYNAMIC_MARKER.finditer(word)
    ]


# --- План og-pzl (2026-12-12-guard-indirect-expansion): повторное вычисление значения ------
#
# Bash повторно вычисляет значение переменной в нескольких местах (sink): трансформация
# `@P`/`@E`, косвенная ссылка `${!X}`, арифметика (рекурсивно по именам), имя-аргумент
# встроенной команды с индексом. Текст подстановки в таком значении исполняется, хотя в
# тексте команды активной подстановки нет. Проверяются сами sink и происхождение
# значения (таблица присваиваний по всей команде), а не вид текста. Анализ общий для
# guard и классификатора commit-гейта; Codex вызывает только guard.

# S3/RC2: встроенные переменные bash с атрибутом `i` без `r` — присваивание само
# вычисляет значение как арифметику. Тест сверяет перечень с `declare -p` (включение).
ARITHMETIC_BUILTIN_VARIABLES = frozenset({"BASHPID", "HISTCMD", "OPTIND", "RANDOM", "SRANDOM"})
# S1: присваивание этих имён исполняет значение как код: xtrace (`PS4`), перед
# приглашением (`PROMPT_COMMAND`), при старте неинтерактивной оболочки (`BASH_ENV`,
# `ENV`; план v0.5.3).
_CODE_STRING_VARIABLES = frozenset({"PS4", "PROMPT_COMMAND", "BASH_ENV", "ENV"})
# S3: неявные присваивания с невидимой целью — при любом из них все переменные команды
# сомнительны (вместе с `=~` и `declare -n`). `read`/`mapfile`/`readarray`/`getopts`/
# `printf -v`/`wait -p` делают сомнительными только свои литеральные цели: их неявные
# цели (`REPLY`, `MAPFILE`, `OPTARG`) записаны заглавными, динамические имена блокирует S2
# (решение PM, план v0.5.2).
_IMPLICIT_ASSIGNERS = frozenset({"select", "coproc", "eval", "pushd", "popd"})
_DECLARATION_BUILTINS = frozenset({"declare", "typeset", "local", "export", "readonly"})
# Обёртки, после которых идёт обычная команда (`time read n`, `command read n`).
_PREFIX_WRAPPERS = frozenset({"builtin", "command", "exec", "nohup", "time", "nice", "!"})
# Правило A (план v0.5.4): слово с таким basename в любой позиции — запуск интерпретатора.
_SHELL_INTERPRETERS = frozenset({"bash", "rbash", "sh", "dash", "zsh", "ksh", "mksh", "busybox"})
# Программы, которые сами передают строку оболочке (`script -c`, `su -c`, `watch`,
# `flock -c`, `parallel`): для правила A это тоже запуск интерпретатора.
_SHELL_LAUNCHERS = frozenset({"script", "su", "runuser", "sg", "watch", "flock", "parallel"})
# Опции интерпретатора со значением отдельным словом (B9).
_SHELL_VALUE_LONG_OPTIONS = frozenset({"--rcfile", "--init-file"})
# Значение присваивания без этих символов — литерал: подстановку исполнить не может.
_UNVERIFIED_VALUE_CHARS = set("$`\\[*?")
# FAIL-10 (план v0.5.5): переменные, которые bash и builtins присваивают сами; ссылка на
# них в значении — не литерал (позиционные и специальные, кроме `$#`/`$?`, — тоже).
_BASH_ASSIGNED_VARIABLES = frozenset({
    "_", "REPLY", "MAPFILE", "OPTARG", "COPROC", "FUNCNAME", "PIPESTATUS", "DIRSTACK",
    "GROUPS", "LINENO", "SECONDS", "EPOCHREALTIME", "EPOCHSECONDS", "PPID", "UID", "EUID",
    "SHLVL", "SHELLOPTS", "COMPREPLY", "HOSTNAME", "HOSTTYPE", "MACHTYPE", "OSTYPE",
})
_BASH_ASSIGNED_PREFIXES = ("BASH", "COMP_", "READLINE_")
# План v0.5.8: происхождение значения переменной для правила A.
# verified — литерал или ссылки только на verified/окружение; pwd — начинается с
# `$PWD`/`$OLDPWD` или pwd-ссылки (абсолютный путь с ведущим `/`) в простом `=`;
# unproven — всё остальное.
ORIGIN_VERIFIED = "verified"
ORIGIN_PWD = "pwd"
ORIGIN_UNPROVEN = "unproven"
_ORIGIN_RANK = {ORIGIN_VERIFIED: 0, ORIGIN_PWD: 1, ORIGIN_UNPROVEN: 2}
# Переменные-каталоги: `cd`/`pushd`/`popd` переприсваивают их каталогом с любым именем.
_DIRECTORY_VARIABLES = frozenset({"PWD", "OLDPWD", "DIRSTACK"})
_NAME_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_INTEGER_LITERAL = re.compile(r"[+-]?[0-9]+")
_ARITHMETIC_OPERATOR_CHARS = set("+-*/%<>=!&|^~?:,() \t\n")
_ARITHMETIC_COMPARISONS = frozenset({"-eq", "-ne", "-lt", "-le", "-gt", "-ge"})
# B3 (план v0.5.3): признаки S1/S3 — при отказе токенизатора анализ не доказан.
_INDIRECT_TRIGGERS = re.compile(
    r"\$\(\(|\$\[|\(\(|\$\{|\[\[|@[PEA]\b"
    r"|\b(?:PS4|PROMPT_COMMAND|BASH_ENV|ENV|let|declare|typeset|local|printf|read|mapfile"
    r"|readarray|getopts|RANDOM|SRANDOM|OPTIND|HISTCMD|BASHPID)\b"
)
# B (план v0.5.4): признаки S1–S3 в payload `-c`, here-string или here-doc
# интерпретатора, который не является литералом в одинарных кавычках.
_PAYLOAD_TRIGGERS = re.compile(
    _INDIRECT_TRIGGERS.pattern
    + r"|\[|\b(?:test|unset|wait|export|readonly|for|select|eval|source)\b"
)
# E (план v0.5.4): при отказе токенизатора — ещё и любой `$` и обратная кавычка.
_UNPARSED_TRIGGERS = re.compile(_PAYLOAD_TRIGGERS.pattern + r"|[$`]")


class _IndirectFinding(Exception):
    """Найден sink повторного вычисления недоказанного значения."""


def _matching_bracket(text: str, opening: int) -> int:
    """Индекс парной `]` для `[` по `opening` с учётом вложенности или -1."""

    depth = 0
    index = opening
    while index < len(text):
        char = text[index]
        if char == "\\":
            index += 2
            continue
        if char == "[":
            depth += 1
        elif char == "]":
            depth -= 1
            if depth == 0:
                return index
        index += 1
    return -1


def _top_level_split(text: str, separator: str) -> List[str]:
    """Разбиение по `separator` вне скобок и раскрытий (для `${v:off:len}`)."""

    parts: List[str] = []
    depth = 0
    current: List[str] = []
    for char in text:
        if char in "([{":
            depth += 1
        elif char in ")]}" and depth:
            depth -= 1
        if char == separator and depth == 0:
            parts.append("".join(current))
            current = []
            continue
        current.append(char)
    parts.append("".join(current))
    return parts


class _IndirectAnalysis:
    """Таблица присваиваний и sink одной команды.

    `parent` — таблица внешней команды: подстановка, `bash -c`/`sh -c` и `eval`
    наследуют её переменные (RA2, B1). Сомнительная снаружи переменная сомнительна и
    внутри.
    """

    def __init__(self, has_eval: bool, parent: "_IndirectAnalysis | None" = None) -> None:
        self.has_eval = has_eval or (parent.has_eval if parent is not None else False)
        self.parent = parent
        self.assignments: dict = {}  # имя → список «значение безопасно»
        self.origins: dict = {}  # имя → список происхождений (правило A, план v0.5.8)
        self.value_records: List[Tuple[str, int, str, bool, str]] = []
        self.value_checks: List[Tuple[str, bool, str]] = []
        self.implicit: dict = {}  # имя → источники неявного присваивания (v0.5.11)
        self.int_variables: set = set()
        self.int_assignments: List[Tuple[str, str, bool]] = []  # (имя, значение, +=)
        self.sinks: List[str] = []
        self.global_doubt = False
        self.children: List[str] = []  # тексты кода, исполняемые с этой таблицей
        # Правило A (план v0.5.4): непроверенное присваивание или присваивание S1 и запуск
        # интерпретатора в той же команде — блок независимо от точного анализа.
        self.unverified: List[str] = []
        self.interpreter: List[str] = []

    def mark_unverified(self, reason: str) -> None:
        self.unverified.append(reason)

    def unverified_state(self) -> str | None:
        if self.unverified:
            return self.unverified[0]
        return self.parent.unverified_state() if self.parent is not None else None

    # --- присваивания --------------------------------------------------------------
    def assign(self, name: str, safe: bool, origin: str | None = None) -> None:
        """`safe` — значение доказано целым (S3); `origin` — происхождение для правила A
        (план v0.5.8): без явного — целое `verified`, иначе `unproven`."""

        self.assignments.setdefault(name, []).append(safe)
        if origin is None:
            origin = ORIGIN_VERIFIED if safe else ORIGIN_UNPROVEN
        if name in _DIRECTORY_VARIABLES:
            # B14 (план v0.5.9): явное присваивание PWD/OLDPWD (и DIRSTACK, источника
            # `~N`, v0.5.11) в любой форме — unproven.
            origin = ORIGIN_UNPROVEN
        self.origins.setdefault(name, []).append(origin)

    def assign_value(self, name: str, safe: bool, value: str, append: bool, reason: str) -> None:
        """Присваивание с текстом значения: происхождение по значению (план v0.5.8).

        Значение проверяется до записи — ссылка видит прежнее значение (`P="$P:/x"`).
        Порядок текста не равен порядку исполнения (циклы), поэтому `settle_origins`
        после сканирования пересчитывает все значения по полной таблице.
        """

        origin = _value_origin(value, self, append)
        if origin == ORIGIN_UNPROVEN:
            self.mark_unverified(reason)
        self.assign(name, safe, origin)
        self.value_records.append((name, len(self.origins[name]) - 1, value, append, reason))

    def check_value(self, name: str, value: str, append: bool, reason: str) -> None:
        """Присваивание-образное слово в любой позиции (`sudo X=…`). Если то же слово
        затем записано в таблицу (префикс, `export`), это его запись — самоссылка
        `PATH="$PWD:$PATH"` её не видит; иначе пропуск не действует."""

        if _value_origin(value, self, append) == ORIGIN_UNPROVEN:
            self.mark_unverified(reason)
        else:
            self.value_checks.append((name, len(self.origins.get(name, [])), value, append, reason))

    def settle_origins(self) -> None:
        """Неподвижная точка: происхождения только растут, рангов три — цикл конечен."""

        changed = True
        while changed:
            changed = False
            for name, position, value, append, reason in self.value_records:
                origin = _value_origin(value, self, append, (name, position))
                if _ORIGIN_RANK[origin] > _ORIGIN_RANK[self.origins[name][position]]:
                    self.origins[name][position] = origin
                    changed = True
                    if origin == ORIGIN_UNPROVEN:
                        self.mark_unverified(reason)
        recorded = {(name, position): (value, append) for name, position, value, append, _ in self.value_records}
        for name, position, value, append, reason in self.value_checks:
            own = (name, position) if recorded.get((name, position)) == (value, append) else None
            if _value_origin(value, self, append, own) == ORIGIN_UNPROVEN:
                self.mark_unverified(reason)

    def safe_variable(self, name: str) -> bool:
        if not any(char.islower() for char in name):
            return False
        if self.global_doubt or not all(self.assignments.get(name, [])):
            return False
        return self.parent is None or self.parent.safe_variable(name)

    def add_implicit(self, name: str, source: str) -> None:
        """Неявное присваивание NAME из значения SOURCE (`cd`: PWD ← HOME, v0.5.11)."""

        self.implicit.setdefault(name, set()).add(source)

    def implicit_sources(self, name: str) -> set:
        sources = set(self.implicit.get(name, set()))
        if name == "DIRSTACK":
            sources.add("PWD")  # `~0`/`~+0` — вершина стека, это PWD
        if self.parent is not None:
            sources |= self.parent.implicit_sources(name)
        return sources

    def origin(self, name: str, skip: int | None = None) -> str | None:
        """Худшее происхождение присваиваний NAME в команде и во внешней (B13, v0.5.8);
        None — команда NAME не присваивала (значение окружения). `skip` — позиция
        собственной записи: самоссылка (`PATH="$PWD:$PATH"`) видит прежнее значение."""

        known = [
            origin for position, origin in enumerate(self.origins.get(name, []))
            if position != skip
        ]
        if self.parent is not None:
            inherited = self.parent.origin(name)
            if inherited is not None:
                known.append(inherited)
        return max(known, key=_ORIGIN_RANK.__getitem__) if known else None

    def integer_variable(self, name: str) -> bool:
        if name in self.int_variables:
            return True
        return self.parent is not None and self.parent.integer_variable(name)

    # --- арифметика ----------------------------------------------------------------
    def arithmetic_safe(self, expression: str) -> bool:
        """Выражение из цифр, операторов и безопасных имён (S3, RB3).

        `$#`, `$?`, `${#name}` и `${#a[@]}` — всегда целые (план v0.5.3).
        """

        text = expression.replace('"', "")
        index = 0
        while index < len(text):
            char = text[index]
            if char.isdigit():
                end = index
                while end < len(text) and (text[end].isalnum() or text[end] in "_#@"):
                    end += 1
                index = end
                continue
            if char == "$":
                following = text[index + 1 : index + 2]
                if following in ("#", "?"):
                    index += 2
                    continue
                if following == "{":
                    end, closed = _read_braced(text, index + 1)
                    body = text[index + 2 : end - 1]
                    if not closed:
                        return False
                    if re.fullmatch(r"#(?:[A-Za-z_][A-Za-z0-9_]*(?:\[[@*]\])?)?|\?", body):
                        index = end
                        continue
                    if not _NAME_PATTERN.fullmatch(body) or not self.safe_variable(body):
                        return False
                    index = end
                    continue
                match = _NAME_PATTERN.match(text, index + 1)
                if match is None or not self.safe_variable(match.group(0)):
                    return False
                index = match.end()
                continue
            if char.isalpha() or char == "_":
                match = _NAME_PATTERN.match(text, index)
                name = match.group(0)
                end = match.end()
                if end < len(text) and text[end] == "[":
                    close = _matching_bracket(text, end)
                    if close < 0 or not _INTEGER_LITERAL.fullmatch(text[end + 1 : close].strip()):
                        return False
                    end = close + 1
                if not self.safe_variable(name):
                    return False
                index = end
                continue
            if char in _ARITHMETIC_OPERATOR_CHARS:
                index += 1
                continue
            return False
        return True

    def assignment_value_safe(self, value: str) -> bool:
        """Явное присваивание: целый литерал, пусто или ровно одна `$((…))` на всё
        значение (её тело проверяется как sink). Склейки `$((0))…$((0))` — нет (B5)."""

        stripped = value.strip()
        if not stripped or _INTEGER_LITERAL.fullmatch(stripped):
            return True
        # F (план v0.5.4): `${#name}`, `${#a[@]}`, `$#`, `$?` — всегда целые, как в арифметике.
        if re.fullmatch(
            r'("?)(?:\$\{#[A-Za-z_][A-Za-z0-9_]*(?:\[[@*]\])?\}|\$[#?]|\$\{[#?]\})\1', stripped
        ):
            return True
        if not stripped.startswith("$(("):
            return False
        _, end, closed = _read_parenthesized(stripped, 1)
        return closed and end == len(stripped) and _is_arithmetic_close(stripped, end)


def _skip_ansi_c(text: str, index: int) -> int:
    """Индекс за `$'…'`, начинающейся с `$` по `index` (`\\'` внутри — экранирование)."""

    position = index + 2
    while position < len(text):
        if text[position] == "\\":
            position += 2
            continue
        if text[position] == "'":
            return position + 1
        position += 1
    return len(text)


def _parameter_bodies(
    text: str, single_quotes: bool = True, double_quotes: bool = True,
) -> Tuple[List[str], List[str], bool]:
    """Тела `${…}` и `$((…))` (вложенные тоже) там, где bash их раскрывает, и признак `$[`.

    Состояние кавычек полное (B2): одинарные, двойные, `$'…'` с `\\'`. В двойных
    кавычках и в теле here-doc одинарная кавычка — данные, поэтому `"${x:-'$((n))'}"`
    раскрывает `$((n))`. Подстановки команды пропускаются: их тела анализируются отдельно.
    """

    parameters: List[str] = []
    arithmetic: List[str] = []
    legacy = False
    single = False
    double = False
    escaped = False
    index = 0
    while index < len(text):
        char = text[index]
        if escaped:
            escaped = False
            index += 1
            continue
        if char == "\\" and not single:
            escaped = True
            index += 1
            continue
        if single:
            if char == "'":
                single = False
            index += 1
            continue
        if char == "'" and single_quotes and not double:
            single = True
            index += 1
            continue
        if char == '"' and double_quotes:
            double = not double
            index += 1
            continue
        if text.startswith("$'", index) and single_quotes and not double:
            index = _skip_ansi_c(text, index)
            continue
        in_double = double or not single_quotes
        if text.startswith("$((", index):
            _, end, closed = _read_parenthesized(text, index + 1)
            if closed and _is_arithmetic_close(text, end):
                inner = text[index + 3 : end - 2]
                arithmetic.append(inner)
                more = _parameter_bodies(inner)
                parameters.extend(more[0])
                arithmetic.extend(more[1])
                legacy = legacy or more[2]
                index = end
                continue
        if text.startswith("$(", index):
            _, end, _ = _read_parenthesized(text, index + 1)
            index = end
            continue
        if char == "`":
            close = text.find("`", index + 1)
            index = len(text) if close < 0 else close + 1
            continue
        if text.startswith("$[", index):
            legacy = True
            index += 2
            continue
        if text.startswith("${", index):
            end, closed = _read_braced(text, index + 1, single_quotes=not in_double)
            if not closed:
                index += 2
                continue
            body = text[index + 2 : end - 1]
            parameters.append(body)
            more = _parameter_bodies(body, single_quotes=not in_double)
            parameters.extend(more[0])
            arithmetic.extend(more[1])
            legacy = legacy or more[2]
            index = end
            continue
        index += 1
    return parameters, arithmetic, legacy


def _check_parameter_body(body: str, analysis: _IndirectAnalysis) -> None:
    """S1 и S3 для тела `${…}`: трансформации, косвенная ссылка, индекс, смещение."""

    transformation = re.search(r"@([A-Za-z])$", body)
    if transformation and (
        transformation.group(1) in "PE" or (transformation.group(1) == "A" and analysis.has_eval)
    ):
        raise _IndirectFinding(f"${{…@{transformation.group(1)}}} re-evaluates the value")
    if body.startswith("!") and body != "!":
        if re.fullmatch(r"![A-Za-z_][A-Za-z0-9_]*[@*]", body) or re.fullmatch(
            r"![A-Za-z_][A-Za-z0-9_]*\[[@*]\]", body
        ):
            return
        raise _IndirectFinding("indirect reference ${!…}")
    rest = body[1:] if body.startswith("#") and len(body) > 1 else body
    match = re.match(r"[A-Za-z_][A-Za-z0-9_]*|[0-9]+|[@*#?$!-]", rest)
    if match is None:
        return
    name = match.group(0)
    position = match.end()
    if position < len(rest) and rest[position] == "[":
        close = _matching_bracket(rest, position)
        if close < 0:
            raise _IndirectFinding("unclosed array index")
        index = rest[position + 1 : close]
        if index not in ("@", "*"):
            analysis.sinks.append(index)
        position = close + 1
    operator = rest[position:]
    if operator.startswith(":") and not operator.startswith((":-", ":=", ":+", ":?")):
        for part in _top_level_split(operator[1:], ":")[:2]:
            analysis.sinks.append(part)
    # `${n:=…}`/`${n=…}` присваивают значение по умолчанию; `:?`/`?` — нет (B4).
    if operator.startswith((":=", "=")) and _NAME_PATTERN.fullmatch(name):
        default = operator[2:] if operator.startswith(":=") else operator[1:]
        if name in _CODE_STRING_VARIABLES:
            raise _IndirectFinding(f"assignment of {name}")
        if name in ARITHMETIC_BUILTIN_VARIABLES:
            raise _IndirectFinding(f"assignment of arithmetic variable {name}")
        analysis.int_assignments.append((name, default, False))
        analysis.assign_value(name, False, default, False, f"${{{name}:=…}}")


def _reference_origin(
    name: str, analysis: _IndirectAnalysis, own: "Tuple[str, int] | None" = None,
    visited: "frozenset | None" = None,
) -> str:
    """Происхождение значения `$NAME` или неявной ссылки на NAME (план v0.5.8–v0.5.11).

    Неявные ссылки (план v0.5.11): `~`/`~/…` — HOME; `~+`, `~-`, `~N` — PWD, OLDPWD,
    DIRSTACK; `cd` переприсваивает PWD (из HOME, OLDPWD, CDPATH) и OLDPWD (из PWD).
    Источник неявного присваивания даёт происхождение так же, как явное `$NAME`.
    """

    visited = (visited or frozenset()) | {name}
    known = analysis.origin(name, own[1] if own is not None and own[0] == name else None)
    origins = [] if known is None else [known]
    for source in analysis.implicit_sources(name):
        if source not in visited:
            origins.append(_reference_origin(source, analysis, own, visited))
    if name in _DIRECTORY_VARIABLES:
        # B14 (план v0.5.9): `cd`/`pushd` неявно переприсваивают каталогом с любым
        # именем — не ниже pwd, что бы команда ни присвоила явно.
        origins.append(ORIGIN_PWD)
    if origins:
        # B13: NAME присвоен этой командой (или внешней) — его статус, не окружение.
        return max(origins, key=_ORIGIN_RANK.__getitem__)
    # FAIL-10 (план v0.5.5): переменные, которые bash и builtins ставят сами
    # (`$_`, REPLY, BASH_REMATCH, …), — источник вне таблицы присваиваний.
    if _bash_assigned_variable(name):
        return ORIGIN_UNPROVEN
    return ORIGIN_VERIFIED  # значение окружения — доверенная база


# Тильда в значении присваивания (план v0.5.11). `~+`, `~-` и стек `~N`/`~±N` — в любом
# месте (строже bash); голая `~` — HOME там, где bash её раскрывает: в начале значения и
# после `:`, перед `/`, `:` или концом. `~user` — константа (passwd).
_VALUE_REFERENCE = re.compile(
    r"\$(?:([A-Za-z_][A-Za-z0-9_]*)|\{([A-Za-z_][A-Za-z0-9_]*)\}|[#?]|\{[#?]\})"
    r"|(~[+-]?[0-9]+|~[+-])"
    r"|(?:^|(?<=:))(~)(?=[/:]|$)"
)


def _tilde_variable(tilde: str) -> str:
    if tilde == "~+":
        return "PWD"
    if tilde == "~-":
        return "OLDPWD"
    if tilde == "~":
        return "HOME"
    return "DIRSTACK"  # `~N`, `~+N`, `~-N` (B15)


def _value_origin(
    value: str, analysis: _IndirectAnalysis, append: bool = False,
    own: "Tuple[str, int] | None" = None,
) -> str:
    """Происхождение значения присваивания для правила A (план v0.5.8–v0.5.11).

    - verified: целое или литерал без подстановок и glob; ссылки `$NAME`/`${NAME}` и
      неявные (тильда) только на verified и окружение (`A=foo`, `PATH="$PATH:/x"`,
      `FOO=$HOME/bin`, `PATH=~/bin:$PATH`);
    - pwd: простое `=`, значение начинается ровно с pwd-ссылки (`$PWD`, `$OLDPWD`, `~+`,
      `~-`, `~N`, `~` при pwd-HOME, pwd-переменная), остальное — verified. Это абсолютный
      путь с ведущим `/`: арифметика падает на синтаксисе раньше индекса из имени каталога;
    - unproven: остальное. pwd-ссылка после любого символа (`1$PWD`, `1:~+`) или в `+=` —
      unproven: путь делится по компонентам, и индекс вычисляется (B13, FAIL-11).

    Значение — слово после снятия кавычек: символ кавычки в нём — данные.
    Вызывать до записи присваивания в таблицу: ссылка видит значение до него.
    """

    if analysis.assignment_value_safe(value):
        return ORIGIN_VERIFIED
    result = ORIGIN_VERIFIED

    def reference(match: "re.Match[str]") -> str:
        nonlocal result
        tilde = match.group(3) or match.group(4)
        name = match.group(1) or match.group(2) or (None if tilde is None else _tilde_variable(tilde))
        if name is None:
            return ""  # `$#`, `$?` — целые
        origin = _reference_origin(name, analysis, own)
        if origin == ORIGIN_VERIFIED:
            return ""
        if origin == ORIGIN_PWD and not append and match.start() == 0:
            result = ORIGIN_PWD
            return ""
        return "$"  # остаётся `$` — значение unproven

    literal = _VALUE_REFERENCE.sub(reference, value)
    if set(literal) & _UNVERIFIED_VALUE_CHARS:
        return ORIGIN_UNPROVEN
    return result


def _bash_assigned_variable(name: str) -> bool:
    """Переменную присваивает сам bash или builtin (FAIL-10)."""

    return (
        name in _BASH_ASSIGNED_VARIABLES
        or name in ARITHMETIC_BUILTIN_VARIABLES
        or name.startswith(_BASH_ASSIGNED_PREFIXES)
    )


def _builtin_name_argument(word: str, analysis: _IndirectAnalysis) -> str | None:
    """S2: имя-аргумент встроенной — литеральный идентификатор, индекс — целый литерал.

    Возвращает имя без индекса.
    """

    if _DYNAMIC_MARKER.search(word) or "$" in word or "`" in word:
        raise _IndirectFinding(f"non-literal variable name argument {word!r}")
    match = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]*)(?:\[(.*)\])?", word, re.S)
    if match is None:
        raise _IndirectFinding(f"unprovable variable name argument {word!r}")
    index = match.group(2)
    if index is not None and index not in ("@", "*") and not _INTEGER_LITERAL.fullmatch(index.strip()):
        raise _IndirectFinding(f"variable name argument with non-literal index {word!r}")
    name = match.group(1)
    if name in _CODE_STRING_VARIABLES:
        raise _IndirectFinding(f"assignment of {name}")
    return name


def _implicit_target(name: str, analysis: _IndirectAnalysis) -> None:
    """Цель неявного присваивания (read, printf -v, mapfile, getopts, wait -p)."""

    if name in ARITHMETIC_BUILTIN_VARIABLES:
        raise _IndirectFinding(f"implicit assignment of arithmetic variable {name}")
    analysis.int_assignments.append((name, "$UNKNOWN", False))
    analysis.assign(name, False)
    analysis.mark_unverified(f"implicit assignment of {name}")


def _strip_wrappers(command: List[str]) -> List[str]:
    """Снять обёртки перед командой (FAIL-5): `time [-p]`, `!`, `command`, `builtin`,
    `exec`, `nohup`, `nice`, `env` (её присваивания записывает `_scan_segment`, B7)."""

    while command:
        head = _basename(command[0])
        if head in _PREFIX_WRAPPERS:
            command = command[1:]
            while command and command[0].startswith("-") and command[0] != "--":
                option = command[0]
                command = command[1:]
                # `nice -n N`, `exec -a NAME` — значение опции отдельным словом (B10).
                if (head, option) in (("nice", "-n"), ("exec", "-a")) and command:
                    command = command[1:]
            if command and command[0] == "--":
                command = command[1:]
            continue
        if head == "env":
            # Присваивания `env` записывает `_scan_segment` для любой позиции слова `env`.
            command = _env_arguments(command[1:], None)
            continue
        break
    return command


def _env_arguments(words: List[str], analysis: "_IndirectAnalysis | None") -> List[str]:
    """Опции и присваивания `env` (B10): `-`, `-i`, сгруппированные `-iu X`, `-u X`,
    `--unset=X`, `-C DIR`, `-S` (строка команды — неизвестный код). Возвращает команду
    после них; при `analysis` записывает присваивания."""

    def split_string(value: str) -> None:
        # Строка `-S` исполняется как команда с таблицей этой команды.
        if analysis is not None:
            analysis.global_doubt = True
            analysis.children.append(value)

    while words:
        word = words[0]
        if word == "--":
            words = words[1:]
            break
        if word == "-":
            words = words[1:]
            continue
        if word.startswith("--"):
            words = words[1:]
            if word in ("--unset", "--chdir", "--split-string"):
                if word == "--split-string" and words:
                    split_string(words[0])
                words = words[1:]
            elif word.startswith("--split-string="):
                split_string(word.partition("=")[2])
            continue
        if word.startswith("-") and len(word) > 1:
            words = words[1:]
            for position, option in enumerate(word[1:], start=1):
                if option in "uCS":
                    # Значение — остаток группы или следующее слово.
                    value = word[position + 1 :]
                    if not value and words:
                        value = words[0]
                        words = words[1:]
                    if option == "S":
                        split_string(value)
                    break
            continue
        match = re.match(r"([^=]+)=(.*)$", word, re.S)
        if not match:
            break
        if analysis is not None and _NAME_PATTERN.fullmatch(match.group(1)):
            _record_assignment(match.group(1), None, False, match.group(2), analysis)
        words = words[1:]
    return words


def _scan_segment(
    words: List[str], analysis: _IndirectAnalysis,
    quotes: "List[Tuple[str, ...]] | None" = None,
    stdin: Sequence[Tuple[str, bool]] = (), piped: bool = False, command_text: str = "",
) -> None:
    """Присваивания, неявные присваивания и S2 одного простого сегмента.

    `quotes` — контексты кавычек слов (None — неизвестны), `stdin` — here-string и
    here-doc сегмента (текст, литерал ли он), `piped` — stdin из конвейера.
    """

    payloads = _scan_interpreters(words, analysis, quotes, stdin, piped, command_text)
    # Правило A: присваивание-образное слово в любой позиции (`sudo X=…`, `env` после
    # обёрток) кроме payload интерпретатора — непроверенное состояние.
    for position, word in enumerate(words):
        match = re.match(r"([A-Za-z_][A-Za-z0-9_]*)(?:\[[^\]]*\])?(\+?)=(.*)$", word, re.S)
        if match is None or position in payloads:
            continue
        if match.group(1) in _CODE_STRING_VARIABLES:
            analysis.mark_unverified(f"assignment of {match.group(1)}")
        else:
            analysis.check_value(
                match.group(1), match.group(3), bool(match.group(2)), f"assignment of {match.group(1)}",
            )
    for position, word in enumerate(words):
        if _basename(word) == "env" and position not in payloads:
            _env_arguments(words[position + 1 :], analysis)
    _scan_simple_segment(words, analysis)


def _interpreter_invocation(arguments: Sequence[str]) -> Tuple[str, int | None]:
    """Режим запуска интерпретатора по его опциям (B9): `("c", i)` — код в аргументе i,
    `("stdin", None)` — код со stdin, `("script", i)` — файл.

    `-o X`/`+o X`/`-O X`/`+O X`, `--rcfile X`, `--init-file X` берут значение, `--` и `-`
    завершают опции, `-c`/`-s` распознаются и в группе (`-ec`, `-xc`, `-eo X`).
    """

    command_mode = stdin_mode = False
    index = 0
    while index < len(arguments):
        word = arguments[index]
        if word in ("--", "-"):
            index += 1
            break
        if word in _SHELL_VALUE_LONG_OPTIONS:
            index += 2
            continue
        if word.startswith("--"):
            index += 1
            continue
        if word[:1] in ("-", "+") and len(word) > 1:
            group = word[1:]
            if word[0] == "-":
                command_mode = command_mode or "c" in group
                stdin_mode = stdin_mode or "s" in group
            index += 2 if ("o" in group or "O" in group) else 1
            continue
        break
    if command_mode:
        return "c", index if index < len(arguments) else None
    if stdin_mode or index >= len(arguments):
        return "stdin", None
    return "script", index


def _launcher_command(arguments: Sequence[str]) -> int | None:
    """Индекс строки команды у `script -c`, `su -c`, `flock -c`, `--command` (или None)."""

    for index, word in enumerate(arguments):
        if word in ("--command", "-c") or (
            word.startswith("-") and not word.startswith("--") and word.endswith("c")
        ):
            return index + 1 if index + 1 < len(arguments) else None
        if word.startswith("--command="):
            return None
    return None


def _interpreter_code(
    text: str, literal: bool, analysis: _IndirectAnalysis, what: str,
) -> None:
    """Код, который исполнит дочерняя оболочка. Не литерал в одинарных кавычках с
    признаками S1–S3 — fail-closed (B); иначе — точный анализ с таблицей команды."""

    if not literal and _PAYLOAD_TRIGGERS.search(text):
        raise _IndirectFinding(f"{what} is not a single-quoted literal and has re-evaluation constructs")
    analysis.children.append(text)


def _single_quoted(quotes: "Tuple[str, ...] | None") -> bool:
    return bool(quotes) and all(quote == shell_grammar.QUOTE_SINGLE for quote in quotes)


def _scan_interpreters(
    words: List[str], analysis: _IndirectAnalysis,
    quotes: "List[Tuple[str, ...]] | None",
    stdin: Sequence[Tuple[str, bool]], piped: bool, command_text: str,
) -> set:
    """Запуски интерпретатора в любой позиции сегмента (A, B, C, stdin-bash в S3).

    Возвращает позиции payload: их текст анализируется как код, а не как слово.
    """

    payloads: set = set()
    position = 0
    while position < len(words):
        if position in payloads:
            position += 1
            continue
        word = words[position]
        base = _basename(word)
        following = words[position + 1 : position + 2]
        if base in _SHELL_INTERPRETERS:
            analysis.interpreter.append(base)
            start = position + 1
            if base == "busybox":
                # `busybox sh -c`: слово апплета проверит следующая итерация.
                position += 1
                continue
            mode, index = _interpreter_invocation(words[start:])
            if mode == "c" and index is not None:
                payload = start + index
                payloads.add(payload)
                _interpreter_code(
                    words[payload], _single_quoted(quotes[payload] if quotes else None),
                    analysis, f"{base} -c payload",
                )
            elif mode == "stdin":
                for text, literal in stdin:
                    _interpreter_code(text, literal, analysis, f"{base} stdin code")
                if piped and not stdin and _PAYLOAD_TRIGGERS.search(command_text):
                    raise _IndirectFinding(
                        f"{base} reads code from a pipe in a command with re-evaluation constructs"
                    )
        elif base in _SHELL_LAUNCHERS:
            analysis.interpreter.append(base)
            index = _launcher_command(words[position + 1 :])
            if index is not None and base != "watch":
                payload = position + 1 + index
                payloads.add(payload)
                _interpreter_code(
                    words[payload], _single_quoted(quotes[payload] if quotes else None),
                    analysis, f"{base} -c command",
                )
        elif base == "coproc":
            analysis.interpreter.append(base)
        elif base == "sudo" and any(
            option in ("-s", "-i", "--shell", "--login") for option in words[position + 1 :]
        ):
            analysis.interpreter.append("sudo shell")
        elif ("$" in word or "`" in word) and following and re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", following[0]):
            # `$BASH -c`, `"$SHELL" -ec`: неизвестная программа с `-c` — интерпретатор.
            analysis.interpreter.append("dynamic shell")
        position += 1
    return payloads


def _scan_simple_segment(words: List[str], analysis: _IndirectAnalysis) -> None:
    """Команда сегмента после префиксных присваиваний и обёрток: присваивания, S2."""

    index = 0
    # Служебные слова (`{`, `then`, `do`, …) перед командой не меняют её смысла.
    while index < len(words) and words[index] in _CONTROL_PREFIXES:
        index += 1
    # Префиксные присваивания `n=… cmd` и отдельное присваивание.
    while index < len(words):
        match = re.match(r"([A-Za-z_][A-Za-z0-9_]*)(\[.*\])?(\+?)=(.*)$", words[index], re.S)
        if not match:
            break
        _record_assignment(match.group(1), match.group(2), match.group(3) == "+", match.group(4), analysis)
        index += 1
    command = _strip_wrappers(words[index:])
    if not command:
        return
    head = _basename(command[0])
    arguments = command[1:]
    implicit = [word for word in command if _basename(word) in _IMPLICIT_ASSIGNERS]
    if implicit or "=~" in command:
        analysis.global_doubt = True
    # Правило A: неявные присваивания — непроверенное состояние (`coproc` пишет в
    # COPROC номера дескрипторов и считается запуском интерпретатора, а не присваиванием).
    for word in implicit:
        if _basename(word) != "coproc":
            analysis.mark_unverified(_basename(word))
    if "=~" in command:
        analysis.mark_unverified("BASH_REMATCH")
    if head in ("read", "mapfile", "readarray", "getopts"):
        analysis.mark_unverified(head)
    if head in ("cd", "pushd", "popd"):
        _scan_directory_change(head, arguments, analysis)
    if head in (".", "source"):
        analysis.interpreter.append(head)
        for word in arguments:
            # `. <(…)`: код порождается подстановкой и в тексте не виден (stdin-bash, S3).
            if word.startswith(("<(", ">(")) and _PAYLOAD_TRIGGERS.search(word):
                raise _IndirectFinding(f"{head} of process substitution with re-evaluation constructs")
    if head in ("for", "select") and arguments and _NAME_PATTERN.fullmatch(arguments[0]):
        _scan_for(arguments, analysis)
    if head == "let":
        analysis.sinks.extend(arguments)
    if head == "eval":
        code = arguments[1:] if arguments[:1] == ["--"] else arguments
        analysis.children.append(" ".join(code))
    if head in _DECLARATION_BUILTINS:
        _scan_declaration(head, arguments, analysis)
    elif head == "printf":
        _scan_option_names(arguments, {"v"}, set(), analysis, implicit=True)
    elif head == "read":
        names = _scan_option_names(arguments, {"a"}, set("dinNptu"), analysis, implicit=True)
        for word in names:
            _implicit_target(_builtin_name_argument(word, analysis), analysis)
    elif head in ("mapfile", "readarray"):
        names = _scan_option_names(arguments, set(), set("dnOsuCc"), analysis, implicit=True)
        for word in names[-1:]:
            _implicit_target(_builtin_name_argument(word, analysis), analysis)
    elif head == "getopts" and len(arguments) >= 2:
        _implicit_target(_builtin_name_argument(arguments[1], analysis), analysis)
    elif head == "wait":
        _scan_option_names(arguments, {"p"}, set(), analysis, implicit=True)
    elif head == "unset":
        for word in arguments:
            if not word.startswith("-"):
                _builtin_name_argument(word, analysis)
    # `test -v`, `[ -v ]`; `[[ ]]` разбирается целиком отдельно (B6).
    if head in ("test", "["):
        for position, word in enumerate(arguments):
            if word == "-v" and position + 1 < len(arguments):
                _builtin_name_argument(arguments[position + 1], analysis)


def _scan_directory_change(head: str, arguments: List[str], analysis: _IndirectAnalysis) -> None:
    """Неявные присваивания смены каталога (план v0.5.11): OLDPWD ← PWD всегда;
    `cd` без аргумента и `cd ~…` — PWD ← HOME, `cd -` — PWD ← OLDPWD, относительный
    путь — PWD ← CDPATH; `pushd`/`popd` — PWD ← DIRSTACK."""

    analysis.add_implicit("OLDPWD", "PWD")
    if head != "cd":
        analysis.add_implicit("PWD", "DIRSTACK")
        analysis.add_implicit("DIRSTACK", "PWD")
        return
    operands = [word for word in arguments if not (word.startswith("-") and word != "-")]
    if operands[:1] == ["--"]:
        operands = operands[1:]
    target = operands[0] if operands else None
    if target is None or target == "~" or target.startswith("~/"):
        analysis.add_implicit("PWD", "HOME")
    elif target == "-":
        analysis.add_implicit("PWD", "OLDPWD")
    elif not target.startswith("/"):
        analysis.add_implicit("PWD", "CDPATH")


def _scan_for(arguments: List[str], analysis: _IndirectAnalysis) -> None:
    """`for n in …` и `for n; do`/`for n do` (позиционные параметры) — присваивания (B4)."""

    name = arguments[0]
    # D (план v0.5.4): `for`/`select` присваивают переменной цикла, как любая форма.
    if name in _CODE_STRING_VARIABLES:
        raise _IndirectFinding(f"assignment of {name}")
    if name in ARITHMETIC_BUILTIN_VARIABLES:
        raise _IndirectFinding(f"assignment of arithmetic variable {name}")
    if len(arguments) >= 2 and arguments[1] == "in":
        values = []
        for word in arguments[2:]:
            if word in ("do", ";"):
                break
            values.append(word)
        safe = all(_INTEGER_LITERAL.fullmatch(value) for value in values)
        for value in values:
            analysis.int_assignments.append((name, value, False))
            analysis.assign_value(name, safe, value, False, f"loop variable {name}")
        if not values:
            analysis.assign(name, safe)
        return
    # Без `in` перебираются позиционные параметры — значение не доказано.
    analysis.int_assignments.append((name, "$UNKNOWN", False))
    analysis.assign(name, False)
    analysis.mark_unverified(f"loop variable {name}")


def _scan_option_names(
    arguments: List[str], name_options: set, value_options: set,
    analysis: _IndirectAnalysis, implicit: bool,
) -> List[str]:
    """Опции встроенной: значения `name_options` — имена (S2). Возвращает позиционные."""

    positionals: List[str] = []
    index = 0
    while index < len(arguments):
        word = arguments[index]
        if word == "--":
            positionals.extend(arguments[index + 1 :])
            break
        if word.startswith("-") and len(word) > 1 and not positionals:
            position = 1
            while position < len(word):
                option = word[position]
                if option in name_options or option in value_options:
                    value = word[position + 1 :]
                    if not value:
                        index += 1
                        value = arguments[index] if index < len(arguments) else ""
                    if option in name_options:
                        name = _builtin_name_argument(value, analysis)
                        if implicit:
                            _implicit_target(name, analysis)
                    break
                position += 1
            index += 1
            continue
        positionals.append(word)
        index += 1
    return positionals


def _record_assignment(
    name: str, index: str | None, append: bool, value: str, analysis: _IndirectAnalysis,
) -> None:
    if name in _CODE_STRING_VARIABLES:
        raise _IndirectFinding(f"assignment of {name}")
    if name in ARITHMETIC_BUILTIN_VARIABLES and (append or not _INTEGER_LITERAL.fullmatch(value.strip())):
        raise _IndirectFinding(f"assignment of arithmetic variable {name}")
    if index is not None:
        inner = index[1:-1]
        if inner not in ("@", "*"):
            analysis.sinks.append(inner)
    # Проверка до записи в таблицу: ссылка в значении видит прежнее значение (`P="$P:/x"`).
    analysis.int_assignments.append((name, value, append))
    analysis.assign_value(
        name, analysis.assignment_value_safe(value) and not append, value, append,
        f"assignment of {name}",
    )


def _scan_declaration(head: str, arguments: List[str], analysis: _IndirectAnalysis) -> None:
    flags = set()
    for word in arguments:
        if word.startswith(("-", "+")) and len(word) > 1 and word != "--":
            if word.startswith("-"):
                flags.update(word[1:])
            continue
        if word == "--":
            continue
        name_part, separator, value = word.partition("=")
        append = name_part.endswith("+")
        if append:
            name_part = name_part[:-1]
        name = _builtin_name_argument(name_part, analysis)
        if "n" in flags:
            analysis.global_doubt = True
            analysis.mark_unverified("nameref")
            if separator:
                target = _builtin_name_argument(value, analysis)
                if "[" in value:
                    raise _IndirectFinding("nameref target with index")
                analysis.assign(target, False)
        if "i" in flags:
            analysis.int_variables.add(name)
        if name in ARITHMETIC_BUILTIN_VARIABLES and separator and (
            append or not _INTEGER_LITERAL.fullmatch(value.strip())
        ):
            raise _IndirectFinding(f"assignment of arithmetic variable {name}")
        if "[" in name_part:
            inner = name_part[name_part.index("[") + 1 : -1]
            if inner not in ("@", "*"):
                analysis.sinks.append(inner)
        if separator:
            analysis.int_assignments.append((name, value, append))
            # declare/export со значением — источник сомнительного значения (S3); для
            # правила A — происхождение по значению (план v0.5.8).
            analysis.assign_value(name, False, value, append, f"{head} {name}")


def _compound_assignments(source: str, analysis: _IndirectAnalysis) -> None:
    """Составное присваивание `a=(…)`/`a+=(…)`: ключи `[k]=` — арифметика, элементы
    не из целых литералов делают массив сомнительным."""

    for match in re.finditer(r"(?:^|[\s;&|(])([A-Za-z_][A-Za-z0-9_]*)(\+?)=\(", source):
        name = match.group(1)
        opening = match.end() - 1
        body, _, closed = _read_parenthesized(source, opening)
        if not closed:
            analysis.global_doubt = True
            continue
        safe = True
        for element in body.split():
            key = re.match(r"\[(.*?)\]=(.*)$", element)
            if key:
                analysis.sinks.append(key.group(1))
                element = key.group(2)
            element = element.strip("'\"")
            if not _INTEGER_LITERAL.fullmatch(element):
                safe = False
            # Элементы перепроверяются в `settle_origins` по полной таблице.
            analysis.check_value(name, element, bool(match.group(2)), f"array {name}")
        if name in _CODE_STRING_VARIABLES:
            raise _IndirectFinding(f"assignment of {name}")
        if name in ARITHMETIC_BUILTIN_VARIABLES:
            raise _IndirectFinding(f"assignment of arithmetic variable {name}")
        analysis.int_assignments.append((name, "$UNKNOWN" if not safe else "0", bool(match.group(2))))
        analysis.assign(name, safe and not match.group(2))


def _arithmetic_commands(source: str) -> List[str]:
    """Тела команд `((…))` и `for ((…))` (не `$((`) вне кавычек (B2: и вне `$'…'`)."""

    bodies: List[str] = []
    single = double = escaped = False
    index = 0
    while index < len(source):
        char = source[index]
        if escaped:
            escaped = False
        elif char == "\\" and not single:
            escaped = True
        elif single:
            single = char != "'"
        elif char == "'" and not double:
            single = True
        elif char == '"':
            double = not double
        elif not double and source.startswith("$'", index):
            index = _skip_ansi_c(source, index)
            continue
        elif not double and source.startswith("((", index) and (
            index == 0 or source[index - 1] != "$"
        ):
            _, end, closed = _read_parenthesized(source, index)
            if closed and _is_arithmetic_close(source, end):
                bodies.extend(source[index + 2 : end - 2].split(";"))
                index = end
                continue
        index += 1
    return bodies


def _double_bracket_tests(tokens: List[str], analysis: _IndirectAnalysis, unmark) -> None:
    """`[[ … ]]` целиком, до сегментации по `&&`, `||`, `(` (B6): операнды
    арифметических сравнений — sink, `-v` — имя-аргумент (S2)."""

    index = 0
    while index < len(tokens):
        if tokens[index] != "[[":
            index += 1
            continue
        end = index + 1
        while end < len(tokens) and tokens[end] != "]]":
            end += 1
        inner = [unmark(token) for token in tokens[index + 1 : end]]
        words = [word for word in inner if not (word and set(word) <= set("&|()!"))]
        for position, word in enumerate(words):
            if word in _ARITHMETIC_COMPARISONS and 0 < position < len(words) - 1:
                analysis.sinks.extend([words[position - 1], words[position + 1]])
            if word == "-v" and position + 1 < len(words):
                _builtin_name_argument(words[position + 1], analysis)
        index = end + 1


def indirect_expansion_violation(command: str, depth: int = 0) -> str | None:
    """og-pzl: текст причины, если команда повторно вычисляет недоказанное значение."""

    try:
        _indirect_check(command, depth, None)
    except _IndirectFinding as finding:
        return str(finding)
    return None


def _indirect_check(command: str, depth: int, parent: "_IndirectAnalysis | None") -> None:
    if depth > 8:
        raise _IndirectFinding("nested substitutions are too deep")
    command = _splice_line_continuations(command)
    arithmetic_blanked = _blank_ranges(command, _arithmetic_spans(command))
    heredocs, _ = _heredoc_spans(arithmetic_blanked.replace("<<<", "   "))
    source = _mask_spans(command, heredocs)
    source = _blank_ranges(source, _comment_spans(source))
    substitutions, _ = _active_substitutions(source)

    marked, originals = _mark_dynamic_spans(source)
    original = dict(originals)
    tokens = _tokenize(marked)
    if tokens is None:
        # B3, E (план v0.5.4): токенизатор не разобрал команду, а bash её примет (`$'\''`).
        # При `$`, обратной кавычке, `[` или ключевом слове S1–S3 доказательства нет —
        # fail-closed; обычную команду не блокируем.
        if _UNPARSED_TRIGGERS.search(command):
            raise _IndirectFinding("command with re-evaluation constructs cannot be parsed")
        return

    def unmark(word: str) -> str:
        return _DYNAMIC_MARKER.sub(lambda match: original.get(match.group(0), match.group(0)), word)

    token_segments, piped_segments = _segments_with_pipes(tokens)
    raw = _raw_segments(marked)
    if raw is not None and len(raw) != len(token_segments):
        raw = None
    heredoc_operators = sum(token == "<<" for token in tokens)
    heredoc_number = 0
    segments = []
    for position, segment in enumerate(token_segments):
        shape = None
        if raw is not None and [word.value for word in raw[position].words] == list(segment):
            shape = raw[position].words
        full = [unmark(word) for word in segment]
        kept = _without_redirects(list(segment), shape)
        # Код для интерпретатора со stdin: here-string и here-doc сегмента (S3, v0.5.4).
        stdin: List[Tuple[str, bool]] = []
        for index, token in enumerate(segment):
            if token == "<<<" and index + 1 < len(segment):
                literal = shape is not None and _single_quoted(shape[index + 1].quotes)
                stdin.append((full[index + 1], literal))
            elif token == "<<":
                if heredoc_operators == len(heredocs):
                    spans = heredocs[heredoc_number : heredoc_number + 1]
                else:
                    spans = heredocs
                heredoc_number += 1
                for span in spans:
                    stdin.append((command[span.body_start : span.body_end], not span.expands))
        segments.append((
            [full[index] for index in kept],
            [shape[index].quotes for index in kept] if shape is not None else None,
            stdin,
            piped_segments[position],
        ))
    has_eval = any(_basename(word) == "eval" for segment in segments for word in segment[0])
    analysis = _IndirectAnalysis(has_eval, parent)
    if re.search(r"\$OGMP", marked):
        # `<(…)`/`>(…)` — отдельный процесс оболочки (правило A).
        analysis.interpreter.append("process substitution")

    parameters, arithmetic, legacy = _parameter_bodies(source)
    children = list(substitutions)
    for heredoc in heredocs:
        if heredoc.expands:
            # S4: тело here-doc без кавычек раскрывается; неизвестная конструкция —
            # переменные команды сомнительны (fail-closed).
            analysis.global_doubt = True
            body = command[heredoc.body_start : heredoc.body_end]
            more = _parameter_bodies(body, single_quotes=False, double_quotes=False)
            parameters.extend(more[0])
            arithmetic.extend(more[1])
            legacy = legacy or more[2]
            children.extend(_heredoc_substitutions(body)[0])
    if legacy:
        raise _IndirectFinding("legacy arithmetic $[…]")
    # Функция — неизвестная конструкция присваивания (fail-closed).
    if re.search(r"(?:^|[\s;&|])(?:function\s+[A-Za-z_]|[A-Za-z_][A-Za-z0-9_]*\s*\(\s*\))", source):
        analysis.global_doubt = True

    for body in parameters:
        _check_parameter_body(body, analysis)
    analysis.sinks.extend(arithmetic)
    analysis.sinks.extend(_arithmetic_commands(source))
    _compound_assignments(source, analysis)
    _double_bracket_tests(tokens, analysis, unmark)
    for words, quotes, stdin, piped in segments:
        _scan_segment(words, analysis, quotes, stdin, piped, command)
    analysis.settle_origins()

    for name, value, append in analysis.int_assignments:
        if not analysis.integer_variable(name):
            continue
        if not analysis.arithmetic_safe(value) or (append and not analysis.safe_variable(name)):
            raise _IndirectFinding(f"assignment to integer variable {name}")
    for expression in analysis.sinks:
        if not analysis.arithmetic_safe(expression):
            raise _IndirectFinding(f"arithmetic over unproven value: {expression.strip()[:60]}")
    # Подстановка, here-doc, `bash -c`/`sh -c` и `eval` исполняются с переменными внешней
    # команды (RA2, B1): их тела анализируются с её таблицей присваиваний.
    for child in children + analysis.children:
        _indirect_check(child, depth + 1, analysis)
    # Правило A (план v0.5.4): интерпретатор при непроверенном состоянии — fail-closed
    # поверх точного анализа; состояние наследуется из внешней команды.
    state = analysis.unverified_state()
    if analysis.interpreter and state:
        raise _IndirectFinding(
            f"shell interpreter ({analysis.interpreter[0]}) runs after unproven assignment ({state})"
        )


def _segments_with_pipes(tokens: Sequence[str]) -> Tuple[List[List[str]], List[bool]]:
    """Сегменты как у `_segments` и признак «stdin сегмента — конвейер» (`|`, `|&`)."""

    segments: List[List[str]] = []
    piped: List[bool] = []
    current: List[str] = []
    pipe = False
    for token in tokens:
        if token and set(token).issubset(_COMMAND_SEPARATORS):
            if current:
                segments.append(current)
                current = []
                pipe = False
            if "|" in token.replace("||", ""):
                pipe = True
            continue
        if not current:
            piped.append(pipe)
        current.append(token)
    if current:
        segments.append(current)
    return segments, piped


def _without_redirects(words: List[str], shape) -> List[int]:
    """Индексы слов сегмента без перенаправлений: цель `> f`/`<<< x` — не аргумент команды.

    Оператор в кавычках — аргумент. Без контекста кавычек снимается только оператор:
    его цель остаётся словом и проверяется как аргумент (строже).
    """

    result: List[int] = []
    index = 0
    while index < len(words):
        word = words[index]
        operator = bool(word) and any(char in "<>" for char in word) and set(word) <= set("<>&|")
        if operator and shape is not None:
            quotes = shape[index].quotes
            unquoted = len(quotes) == len(word) and all(
                quote == shell_grammar.QUOTE_NONE for quote in quotes
            )
            if unquoted:
                if result and re.fullmatch(r"[0-9]+|\{[A-Za-z_][A-Za-z0-9_]*\}", words[result[-1]]):
                    result.pop()
                index += 2
                continue
        elif operator:
            index += 1
            continue
        result.append(index)
        index += 1
    return result


def _mask_spans(source: str, spans: Sequence[_HeredocSpan]) -> str:
    return _blank_ranges(source, ((span.body_start, span.end) for span in spans))


def _arithmetic_spans(source: str) -> List[Tuple[int, int]]:
    """Границы арифметических раскрытий ``$((…))`` вне одинарных кавычек.

    Оболочка вычисляет содержимое ``$((…))`` как арифметику, а не исполняет его
    как команду, поэтому перед токенизацией такие участки затираются: иначе
    ``$((w*h))`` распалось бы на токены ``((``/``w*h``/``))`` и метасимвол ``*``
    читался бы как glob неизвестной команды. Реальные вложенные подстановки
    внутри арифметики извлекаются отдельно (`_active_substitutions`) ДО
    затирания, поэтому спрятанная в арифметике команда не теряется.
    """

    spans: List[Tuple[int, int]] = []
    single = False
    double = False
    escaped = False
    index = 0
    while index < len(source):
        char = source[index]
        if escaped:
            escaped = False
            index += 1
            continue
        if char == "\\" and not single:
            escaped = True
            index += 1
            continue
        if char == "'" and not double:
            single = not single
            index += 1
            continue
        if char == '"' and not single:
            double = not double
            index += 1
            continue
        if not single and source.startswith("$((", index):
            _, end, closed = _read_parenthesized(source, index + 1)
            if closed and _is_arithmetic_close(source, end):
                spans.append((index, end))
                index = end
                continue
        index += 1
    return spans


def _is_arithmetic_close(source: str, end: int) -> bool:
    """Закрыта ли запись ``$((…))`` смежными ``))`` (тогда это арифметика).

    Оболочка исполняет ``$( (cmd) )`` (несмежное закрытие) как подстановку
    команды, а ``$((EXPR))`` со смежными ``))`` — как арифметику (невалидную —
    как синтаксическую ошибку, без запуска команды). ``end`` — индекс сразу за
    последней закрывающей скобкой.
    """

    return end >= 2 and source[end - 1] == ")" and source[end - 2] == ")"


def _heredoc_substitutions(body: str) -> Tuple[List[str], bool]:
    """Command substitutions раскрываемого heredoc; кавычки в body не защищают."""

    payloads: List[str] = []
    uncertain = False
    escaped = False
    index = 0
    while index < len(body):
        char = body[index]
        if escaped:
            escaped = False
            index += 1
            continue
        if char == "\\":
            escaped = True
            index += 1
            continue
        if body.startswith("$(", index):
            payload, end, closed = _read_parenthesized(body, index + 1)
            arithmetic = body.startswith("$((", index) and _is_arithmetic_close(
                body, end
            )
            if arithmetic:
                # `$((` — всегда арифметика (shell вычисляет, не исполняет), в
                # том числе в раскрываемом heredoc. Голое выражение носителем не
                # является; извлекаем только вложенные реальные подстановки.
                inner_payloads, inner_uncertain = _heredoc_substitutions(payload)
                payloads.extend(inner_payloads)
                uncertain = uncertain or inner_uncertain
            else:
                payloads.append(payload)
            uncertain = uncertain or not closed
            index = end
            continue
        if char == "`":
            end = index + 1
            tick_escaped = False
            while end < len(body):
                if tick_escaped:
                    tick_escaped = False
                elif body[end] == "\\":
                    tick_escaped = True
                elif body[end] == "`":
                    break
                end += 1
            if end >= len(body):
                uncertain = True
                index = len(body)
            else:
                payloads.append(body[index + 1 : end])
                index = end + 1
            continue
        index += 1
    return payloads, uncertain
def _tokenize(command: str) -> Optional[List[str]]:
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|()<>\n")
        lexer.whitespace = " \t\r"
        lexer.whitespace_split = True
        lexer.commenters = ""
        return list(lexer)
    except ValueError:
        return None


def _segments(tokens: Sequence[str]) -> Iterable[List[str]]:
    current: List[str] = []
    for token in tokens:
        if token and set(token).issubset(_COMMAND_SEPARATORS):
            if current:
                yield current
                current = []
            continue
        current.append(token)
    if current:
        yield current


def _aligned_raw_segments(
    source: str, token_segments: Sequence[Sequence[str]]
) -> Optional[List["shell_grammar.RawSegment"]]:
    """Сырые сегменты того же текста, если они совпадают с токен-сегментами.

    ``source`` — ровно тот текст, что получил ``_tokenize``. Сырые сегменты
    берутся у кавычко-зависимого сканера общего модуля. Совпадать обязаны число,
    порядок и значения слов каждого сегмента; любое расхождение (например, слово
    ``";"`` в кавычках, которое токен-разбор считает разделителем) — None, и
    вызывающий остаётся на прежнем, более строгом пути.
    """

    raw = _raw_segments(source)
    if raw is None or len(raw) != len(token_segments):
        return None
    for raw_segment, token_segment in zip(raw, token_segments):
        if [word.value for word in raw_segment.words] != list(token_segment):
            return None
    return raw


def _raw_text_is_exact(
    command: str, tokenize_source: str, substitutions: Sequence[str], uncertain: bool
) -> bool:
    """Совпадает ли текст для токенизации с тем, что исполнит shell, буквально.

    Сырые сегменты (P3a, P1/P4 в guard) допустимы только тогда: нет активных
    подстановок, нет неопределённости разбора и ни один диапазон не затёрт —
    ``tokenize_source`` побайтно равен исходной команде после склейки переносов.
    Затирание арифметики, тел heredoc и комментариев меняет текст; результат
    ``$((…))`` bash склеивает с соседним словом, и сырое слово перестаёт быть
    тем, что получит программа.
    """

    return not substitutions and not uncertain and tokenize_source == command


def _prove_segment_inert(raw_text: str) -> CommandClass:
    """P3a: доказательство инертности sed/awk по сырому тексту одного сегмента.

    Применяются те же узкие доказательства, что и ко всему источнику; кавычки
    программы видны в сыром тексте, а не восстанавливаются из токенов. Любой
    исход, кроме доказанного ordinary, оставляет сегмент ambiguous.
    """

    for proof in (_classify_proven_inert_awk, _classify_proven_inert_sed):
        if proof(raw_text) is CommandClass.ORDINARY:
            return CommandClass.ORDINARY
    return CommandClass.AMBIGUOUS


def _strip_prefixes(words: Sequence[str]) -> List[str]:
    """Снять служебные слова перед именем команды сегмента.

    `time` в набор `_CONTROL_PREFIXES` намеренно НЕ входит и здесь не снимается:
    он уходит в общий путь неизвестной обёртки исполнения, а тот консервативен —
    `time git commit -m x` классифицируется как `ambiguous`, то есть гейт всё равно
    запускается. Снимать `time` как управляющий префикс значило бы объявлять
    `time <что угодно>` обычной командой на основании догадки о синтаксисе
    конкретной оболочки (у bash-ключевого слова `time`, например, есть `-p`, но нет
    `--`), то есть ослаблять классификацию ради косметики.
    """
    result = list(words)
    while result:
        head = result[0]
        if head in _CONTROL_PREFIXES:
            result.pop(0)
            continue
        if _ASSIGNMENT.match(head):
            result.pop(0)
            continue
        if head in ("<", ">", "<<", ">>", "<>", ">&", "<&"):
            result = result[2:] if len(result) >= 2 else []
            continue
        if head.isdigit() and len(result) >= 2 and result[1].startswith(("<", ">")):
            result = result[3:] if len(result) >= 3 else []
            continue
        break
    return result


def _classify_command_wrapper(arguments: Sequence[str]) -> CommandClass:
    index = 0
    while index < len(arguments):
        option = arguments[index]
        if option == "--":
            index += 1
            break
        if not option.startswith("-") or option == "-":
            break
        if _is_dynamic(option):
            return CommandClass.AMBIGUOUS
        if "v" in option[1:] or "V" in option[1:]:
            return CommandClass.ORDINARY
        if set(option[1:]).issubset({"p"}):
            index += 1
            continue
        return CommandClass.AMBIGUOUS
    return _classify_simple(arguments[index:])


def _split_env_string(value: str) -> Optional[List[str]]:
    if _is_dynamic(value):
        return None
    return _tokenize(value)


def _classify_env_wrapper(arguments: Sequence[str]) -> CommandClass:
    expanded = list(arguments)
    index = 0
    while index < len(expanded):
        word = expanded[index]
        if _ASSIGNMENT.match(word):
            index += 1
            continue
        if word == "--":
            index += 1
            break
        if not word.startswith("-") or word == "-":
            break
        if _is_dynamic(word):
            return CommandClass.AMBIGUOUS
        if word in ("-S", "--split-string"):
            if index + 1 >= len(expanded):
                return CommandClass.AMBIGUOUS
            split = _split_env_string(expanded[index + 1])
            if split is None:
                return CommandClass.AMBIGUOUS
            expanded = expanded[:index] + split + expanded[index + 2 :]
            continue
        if word.startswith("--split-string="):
            split = _split_env_string(word.split("=", 1)[1])
            if split is None:
                return CommandClass.AMBIGUOUS
            expanded = expanded[:index] + split + expanded[index + 1 :]
            continue
        if word in ("-u", "--unset", "-C", "--chdir"):
            if index + 1 >= len(expanded):
                return CommandClass.AMBIGUOUS
            index += 2
            continue
        if word.startswith(("--unset=", "--chdir=")):
            index += 1
            continue
        if word in ("-i", "--ignore-environment", "-0", "--null", "-v", "--debug"):
            index += 1
            continue
        if word.startswith("-") and set(word[1:]).issubset({"i", "0", "v"}):
            index += 1
            continue
        return CommandClass.AMBIGUOUS
    return _classify_simple(expanded[index:])


def _classify_exec_wrapper(arguments: Sequence[str]) -> CommandClass:
    index = 0
    while index < len(arguments):
        option = arguments[index]
        if option == "--":
            index += 1
            break
        if not option.startswith("-") or option == "-":
            break
        if _is_dynamic(option):
            return CommandClass.AMBIGUOUS
        if option == "-a":
            if index + 1 >= len(arguments):
                return CommandClass.AMBIGUOUS
            index += 2
            continue
        if set(option[1:]).issubset({"c", "l"}):
            index += 1
            continue
        return CommandClass.AMBIGUOUS
    return _classify_simple(arguments[index:])


def _classify_builtin_wrapper(arguments: Sequence[str]) -> CommandClass:
    """Разрешает Bash ``builtin`` по семантике исполняющего builtin-target."""

    index = 0
    while index < len(arguments):
        option = arguments[index]
        if option == "--":
            index += 1
            break
        if not option.startswith("-") or option == "-":
            break
        if _is_dynamic(option):
            return CommandClass.AMBIGUOUS
        if option == "-s":
            index += 1
            continue
        return CommandClass.AMBIGUOUS
    if index >= len(arguments):
        return CommandClass.ORDINARY

    target = arguments[index]
    if _is_dynamic(target):
        return CommandClass.AMBIGUOUS
    name = _basename(target)
    payload = arguments[index + 1 :]
    if name == "command":
        return _classify_command_wrapper(payload)
    if name == "exec":
        return _classify_exec_wrapper(payload)
    if name == "eval":
        return classify_command(" ".join(payload)) if payload else CommandClass.ORDINARY
    if name == "builtin":
        return _classify_builtin_wrapper(payload)
    return CommandClass.ORDINARY


def _classify_shell_carrier(arguments: Sequence[str]) -> CommandClass:
    if any(argument.startswith("<") for argument in arguments):
        return CommandClass.AMBIGUOUS

    index = 0
    while index < len(arguments):
        option = arguments[index]
        if option == "--":
            return (
                CommandClass.ORDINARY
                if index + 1 < len(arguments)
                else CommandClass.AMBIGUOUS
            )
        if _is_dynamic(option):
            return CommandClass.AMBIGUOUS
        if not option.startswith(("-", "+")) or option in ("-", "+"):
            return CommandClass.ORDINARY
        if option in _SHELL_NO_EXEC_OPTIONS:
            return CommandClass.ORDINARY
        if option in _SHELL_OPERAND_OPTIONS:
            if index + 1 >= len(arguments):
                return CommandClass.AMBIGUOUS
            index += 2
            continue
        if option in _SHELL_NO_OPERAND_OPTIONS:
            index += 1
            continue
        if option.startswith("--"):
            return CommandClass.AMBIGUOUS
        flags = option[1:]
        if "c" in flags:
            payload_index = index + 1
            if payload_index < len(arguments) and arguments[payload_index] == "--":
                payload_index += 1
            if payload_index >= len(arguments):
                return CommandClass.AMBIGUOUS
            payload = arguments[payload_index]
            if payload.startswith(("$", "`")):
                return CommandClass.AMBIGUOUS
            return classify_command(payload)
        if "s" in flags:
            return CommandClass.AMBIGUOUS
        if not flags or not all(flag in _SHELL_SHORT_FLAG_CHARS for flag in flags):
            return CommandClass.AMBIGUOUS
        index += 1
    return CommandClass.AMBIGUOUS


def _git_config_value(option: str, following: Optional[str]) -> Tuple[Optional[str], int]:
    if option == "-c":
        return following, 2
    if option.startswith("-c") and option != "-c":
        return option[2:], 1
    return None, 0


def _alias_from_config(config: str) -> Optional[Tuple[str, str]]:
    if "=" not in config:
        return None
    key, value = config.split("=", 1)
    if not key.lower().startswith("alias."):
        return None
    return key[6:], value


def _alias_from_config_env(config: str) -> Optional[str]:
    if "=" not in config or _is_dynamic(config):
        return None
    key, environment_name = config.split("=", 1)
    if not environment_name or not key.lower().startswith("alias."):
        return None
    return key[6:]


def _classify_git(arguments: Sequence[str]) -> CommandClass:
    aliases = {}
    unknown_alias_values = set()
    index = 0
    while index < len(arguments):
        word = arguments[index]
        if _is_dynamic(word):
            return CommandClass.AMBIGUOUS
        if word == "--":
            index += 1
            break
        config, consumed = _git_config_value(
            word, arguments[index + 1] if index + 1 < len(arguments) else None
        )
        if consumed:
            if config is None:
                return CommandClass.AMBIGUOUS
            alias = _alias_from_config(config)
            if alias:
                name, value = alias
                aliases[name] = value
                if _is_dynamic(value):
                    unknown_alias_values.add(name)
            index += consumed
            continue
        if word == "--config-env" or word.startswith("--config-env="):
            if word == "--config-env":
                if index + 1 >= len(arguments):
                    return CommandClass.AMBIGUOUS
                config_env = arguments[index + 1]
                consumed = 2
            else:
                config_env = word.split("=", 1)[1]
                consumed = 1
            if _is_dynamic(config_env) or "=" not in config_env:
                return CommandClass.AMBIGUOUS
            alias_name = _alias_from_config_env(config_env)
            if alias_name:
                unknown_alias_values.add(alias_name)
            index += consumed
            continue
        # `-h` признаётся чтением только терминально: сам по себе он печатает
        # краткую справку, но `git -h <подкоманда>` ведёт себя как `git help
        # <подкоманда>` и запускает просмотрщик справки из конфигурации. Форма с
        # остатком уходит ниже в общий отказ по неизвестной опции — ровно то
        # поведение, что было до этой правки (Code Review, BLOCKER 1).
        if word == "-h" and index + 1 >= len(arguments):
            index += 1
            continue
        if word in _GIT_NO_VALUE_OPTIONS:
            index += 1
            continue
        if word in _GIT_VALUE_OPTIONS:
            if index + 1 >= len(arguments):
                return CommandClass.AMBIGUOUS
            index += 2
            continue
        if word.startswith(_GIT_VALUE_PREFIXES):
            index += 1
            continue
        if word == "--exec-path":
            index += 1
            continue
        if word.startswith("-"):
            return CommandClass.AMBIGUOUS
        break

    if index >= len(arguments):
        return CommandClass.ORDINARY
    subcommand = arguments[index]
    if _is_dynamic(subcommand):
        return CommandClass.AMBIGUOUS
    if subcommand == "commit":
        return CommandClass.COMMIT
    if subcommand in unknown_alias_values:
        return CommandClass.AMBIGUOUS
    if subcommand in aliases:
        expansion = aliases[subcommand]
        if expansion.startswith("!"):
            return classify_command(expansion[1:])
        expanded = _tokenize(expansion)
        if expanded is None:
            return CommandClass.AMBIGUOUS
        return _classify_git(expanded + list(arguments[index + 1 :]))
    if subcommand in _STABLE_BUILTIN_GIT_SUBCOMMANDS:
        return CommandClass.ORDINARY
    if _is_non_commit_sequencer_form(subcommand, arguments[index + 1 :]):
        return CommandClass.ORDINARY
    return CommandClass.AMBIGUOUS


def _is_non_commit_sequencer_form(
    subcommand: str, rest: Sequence[str]
) -> bool:
    """Формы секвенсора git, которые заведомо НЕ создают коммит.

    `cherry-pick`/`revert`/`am` держатся вне allowlist потому, что в обычной
    форме создают коммит на текущей ветке, а `bisect` — потому что
    `bisect run <cmd>` исполняет переданную команду. Но `--abort`/`--quit` и
    `bisect reset` коммита не создают и ничего не исполняют: это выход из уже
    начатой операции. До этой правки единственная штатная команда выхода из
    конфликта была недоступна — агент, попавший в конфликт cherry-pick/am/revert,
    не мог из него выйти (Code Review PR #759, C-2).

    Доказательство узкое и позиционное: ровно один аргумент нужной формы и
    ничего больше. `--continue` и `--skip` продолжают операцию и коммит создать
    могут — они здесь НЕ перечислены и остаются консервативными.
    """

    tail = list(rest)
    if len(tail) != 1:
        return False
    argument = tail[0]
    if _is_dynamic(argument):
        return False
    if subcommand in {"cherry-pick", "revert", "am"}:
        return argument in {"--abort", "--quit"}
    if subcommand == "bisect":
        return argument == "reset"
    return False


def _classify_execution_candidates(words: Sequence[str]) -> CommandClass:
    """Проверяет только позиции, похожие на вложенный executable/payload."""

    for index in range(len(words)):
        head = words[index]
        if _is_dynamic(head):
            tail = words[index + 1 :]
            git_tail = _classify_git(tail)
            if git_tail is CommandClass.COMMIT or (
                git_tail is CommandClass.AMBIGUOUS
                and any(_is_dynamic(word) or word == "commit" for word in tail)
            ):
                return CommandClass.AMBIGUOUS
            continue
        nested = _classify_simple(words[index:], inspect_opaque=False)
        if nested is not CommandClass.ORDINARY:
            return CommandClass.AMBIGUOUS
        if _basename(head) == "git" and _classify_git(
            list(words[index + 1 :]) + ["$OVERGATE_UNKNOWN_SUBCOMMAND"]
        ) is CommandClass.AMBIGUOUS:
            return CommandClass.AMBIGUOUS
    return CommandClass.ORDINARY


def _classify_embedded_git_literal(payload: str) -> CommandClass:
    """Находит literal Git-команду внутри непрозрачного исполняемого payload.

    Кавычки, скобки и запятые разных языков считаются разделителями. Это
    закрывает один класс для Python/Node/Ruby и будущих code carriers без
    перечисления интерпретаторов; известные data-only команды не доходят до
    opaque scan.
    """

    words = _LITERAL_CODE_WORD.findall(payload)
    for index, word in enumerate(words):
        if _basename(word) != "git":
            continue
        nested = _classify_git(words[index + 1 :])
        if nested is not CommandClass.ORDINARY:
            return CommandClass.AMBIGUOUS
    return CommandClass.ORDINARY


def _classify_xargs_wrapper(arguments: Sequence[str]) -> CommandClass:
    """Xargs может добавить argv из stdin; dynamic utility потому непрозрачна."""

    if any(_is_dynamic(argument) for argument in arguments):
        return CommandClass.AMBIGUOUS

    replacements = []
    payload_words = []
    index = 0
    while index < len(arguments):
        word = arguments[index]
        if word == "-i":
            replacements.append("{}")
            index += 1
            continue
        if word.startswith("-i") and len(word) > 2:
            replacements.append(word[2:])
            index += 1
            continue
        if word in ("-I", "-J"):
            if index + 1 >= len(arguments) or not arguments[index + 1]:
                return CommandClass.AMBIGUOUS
            replacements.append(arguments[index + 1])
            index += 2
            continue
        if (word.startswith("-I") or word.startswith("-J")) and len(word) > 2:
            replacements.append(word[2:])
            index += 1
            continue
        if word == "--replace":
            replacements.append("{}")
            index += 1
            continue
        if word.startswith("--replace="):
            replacement = word.split("=", 1)[1]
            if not replacement:
                return CommandClass.AMBIGUOUS
            replacements.append(replacement)
            index += 1
            continue
        payload_words.append(word)
        index += 1

    if any(
        replacement in word
        for replacement in replacements
        for word in payload_words
    ):
        return CommandClass.AMBIGUOUS
    return _classify_opaque_wrapper(arguments)


def _classify_opaque_wrapper(arguments: Sequence[str]) -> CommandClass:
    """Ищет возможную вложенную команду в операндах неизвестного executable.

    Формат опций неизвестен, поэтому нельзя надёжно выбрать единственную точку
    начала команды. Проверяются отдельные literal payload'ы (включая значение
    после ``option=``) и literal суффиксы argv. Динамический data-аргумент после
    доказанного subcommand не является кандидатом; dynamic executable прямо
    перед ``commit`` остаётся fail-closed. Git без subcommand тоже кандидат:
    xargs может дописать ``commit`` через stdin. Вложенный opaque-scan для
    суффиксов выключен, чтобы произвольные слова не рекурсировали.
    """

    for argument in arguments:
        payloads = [(argument, False)]
        if "=" in argument:
            payloads.append((argument.split("=", 1)[1], True))
        for payload, option_value in payloads:
            if not payload:
                continue
            dynamic = _is_dynamic(payload)
            if _classify_embedded_git_literal(payload) is not CommandClass.ORDINARY:
                return CommandClass.AMBIGUOUS
            if not dynamic and classify_command(payload) is not CommandClass.ORDINARY:
                return CommandClass.AMBIGUOUS
            shell_payload = option_value or any(
                character.isspace() or character in ";&|()\n"
                for character in payload
            )
            if not shell_payload:
                continue
            payload_tokens = _tokenize(payload)
            if payload_tokens is None:
                if not dynamic:
                    return CommandClass.AMBIGUOUS
                continue
            payload_class = _merge(
                _classify_execution_candidates(segment)
                for segment in _segments(payload_tokens)
            )
            if payload_class is not CommandClass.ORDINARY:
                return CommandClass.AMBIGUOUS

    if _classify_execution_candidates(arguments) is not CommandClass.ORDINARY:
        return CommandClass.AMBIGUOUS
    return CommandClass.ORDINARY


def _classify_simple(
    words: Sequence[str], *, inspect_opaque: bool = True
) -> CommandClass:
    command = _strip_prefixes(words)
    if not command:
        return CommandClass.ORDINARY

    executable = command[0]
    if _is_dynamic(executable):
        return CommandClass.AMBIGUOUS
    name = _basename(executable)
    arguments = command[1:]

    if name == "command":
        return _classify_command_wrapper(arguments)
    if name == "env":
        return _classify_env_wrapper(arguments)
    if name == "exec":
        return _classify_exec_wrapper(arguments)
    if name == "builtin":
        return _classify_builtin_wrapper(arguments)
    if name == "xargs":
        return _classify_xargs_wrapper(arguments)
    if name == "git":
        return _classify_git(arguments)
    if executable == "cp":
        # cp не исполняет два буквальных пути; в общий non-carrier список его
        # нельзя добавлять: repository guard обязан сканировать argv cp.
        return (CommandClass.ORDINARY if len(arguments) == 2 and all(
            argument and not argument.startswith("-") and not _is_dynamic(argument)
            for argument in arguments
        ) else CommandClass.AMBIGUOUS)
    if executable == "rm":
        # P3b: rm удаляет операнды и не исполняет их, поэтому операнд `*.sh` или
        # слово `commit` вложенной командой не являются. Сравнение — по точному
        # слову, как у cp: `./rm` — неизвестный файл и остаётся под общим путём.
        # В `_NON_CARRIER_COMMANDS` rm не входит: этот список выключает скан argv в
        # guard. Подстановки в операндах классифицируются отдельно, как прежде.
        return CommandClass.ORDINARY
    if name == "eval":
        if not arguments:
            return CommandClass.ORDINARY
        return classify_command(" ".join(arguments))
    if name.endswith("sh"):
        return _classify_shell_carrier(arguments)
    if name in _NON_CARRIER_COMMANDS or not inspect_opaque:
        return CommandClass.ORDINARY
    return _classify_opaque_wrapper(arguments)


def _inert_free_text(command: str, heredocs: Sequence[_HeredocSpan]) -> str:
    """Оставить текст, который разбор НЕ доказал инертным.

    Доказанно инертны только три вида содержимого: строка в одинарных кавычках
    (никаких раскрытий), комментарий shell и тело heredoc (данные команды; его
    подстановки классифицируются отдельным проходом). Всё остальное остаётся,
    даже если разбор счёл его безвредным.

    Разбор идёт по тексту с УЖЕ замаскированными телами heredoc — тем же и в том
    же порядке, что на основном пути. Иначе кавычка или решётка в данных команды
    сбивали бы состояние разбора, и запасной вердикт расходился бы с основным
    путём в том, что считать комментарием.
    """

    source = _mask_spans(command, heredocs)
    masked = list(source)

    def blank(start: int, end: int):
        for position in range(start, min(end, len(masked))):
            if masked[position] not in "\r\n":
                masked[position] = " "

    # Границы комментариев берутся из единственного сканера файла, а не
    # вычисляются здесь заново: расхождение двух представлений о комментарии и
    # было причиной, по которой основной путь разбора и запасной вердикт
    # расходились в том, что считать инертным.
    comments = dict(_comment_spans(source))

    single_start = None
    double = False
    escaped = False
    index = 0
    while index < len(source):
        char = source[index]
        if single_start is not None:
            if char == "'":
                blank(single_start, index + 1)
                single_start = None
            index += 1
            continue
        if escaped:
            escaped = False
            index += 1
            continue
        if char == "\\":
            escaped = True
            index += 1
            continue
        if char == '"':
            double = not double
            index += 1
            continue
        if char == "'" and not double:
            single_start = index
            index += 1
            continue
        if index in comments:
            end = comments[index]
            blank(index, end)
            index = end
            continue
        index += 1
    if single_start is not None:
        blank(single_start, len(source))

    # Отдельного прохода по телам heredoc не требуется: ``_mask_spans`` уже
    # затёр их вместе с завершителем.
    return "".join(masked)


def _residual_commit_candidate(text: str) -> bool:
    """Признак связки ``git``+``commit`` в тексте, не доказанном инертным.

    Запасной признак намеренно грубый: он смотрит на исходный текст, а не на
    результат разбора, поэтому не зависит от того, совпал ли разбор с shell.
    Срабатывание сужено до подкоманды ``commit`` (в том числе через inline-alias
    и глобальные опции Git): неизвестная подкоманда сюда не попадает, её
    разбирает основной проход. Иначе обычный текст со словом «git» давал бы
    лишние прогоны.
    """

    words = _LITERAL_CODE_WORD.findall(text)
    for index, word in enumerate(words):
        if _basename(word) != "git":
            continue
        if _classify_git(words[index + 1 :]) is CommandClass.COMMIT:
            return True
    return False


def classify_command(command: str, *, indirect: bool = True) -> CommandClass:
    """Классифицирует полный Bash command string без исполнения shell.

    og-pzl: повторное вычисление недоказанного значения (`${X@P}`, `$((n))` с n из
    подстановки) может исполнить скрытый git commit, поэтому ordinary становится
    ambiguous; commit остаётся commit. `indirect=False` — для guard, который проверяет
    это сам и со своей причиной отказа.
    """

    verdict = _classify_command(command)
    if indirect and verdict is CommandClass.ORDINARY and indirect_expansion_violation(command):
        return CommandClass.AMBIGUOUS
    return verdict


def _classify_command(command: str) -> CommandClass:
    if not command.strip():
        return CommandClass.ORDINARY

    # Shell склеивает перенос строки обратной косой чертой до разбора — та же
    # нормализация выполняется первой, иначе связка команды распадалась бы.
    command = _splice_line_continuations(command)


    # Границы heredoc ищутся по источнику с ЗАТЁРТОЙ арифметикой: оператор сдвига
    # ``<<`` внутри ``$((x<<2))`` иначе принимается за начало heredoc. Затирание
    # сохраняет длины и позиции, поэтому найденные границы применимы к исходному
    # тексту; сама арифметика в исходнике сохраняется для извлечения вложенных
    # подстановок ниже.
    arithmetic_blanked = _blank_ranges(command, _arithmetic_spans(command))
    heredocs, uncertain_heredoc = _heredoc_spans(arithmetic_blanked)
    shell_source = _mask_spans(command, heredocs)
    # Комментарии затираются ПОСЛЕ маскирования тел heredoc и ДО извлечения
    # подстановок и токенизации. Порядок обязателен: тела heredoc уже обнулены,
    # поэтому решётка в данных команды не будет принята за комментарий, а разбор
    # дальше видит ровно тот текст, который shell исполняет. Без этого шага
    # ``#`` доходил до токенизации отдельным словом и становился неизвестным
    # носителем команды: безобидный комментарий давал вердикт ambiguous и гонял
    # тесты. Перевод строки сохраняется — он разделитель команд.
    shell_source = _blank_ranges(shell_source, _comment_spans(shell_source))
    substitutions, uncertain_substitution = _active_substitutions(shell_source)
    for heredoc in heredocs:
        if not heredoc.expands:
            continue
        payloads, uncertain = _heredoc_substitutions(
            command[heredoc.body_start : heredoc.body_end]
        )
        substitutions.extend(payloads)
        uncertain_substitution = uncertain_substitution or uncertain
    nested = [classify_command(payload) for payload in substitutions]
    if uncertain_substitution or uncertain_heredoc:
        nested.append(CommandClass.AMBIGUOUS)

    # Narrow awk fast-path is valid only when no active nested execution was
    # discovered outside its single-quoted program.
    if not substitutions and not uncertain_substitution and not uncertain_heredoc:
        awk_proof = _classify_proven_inert_awk(shell_source)
        if awk_proof is not None:
            return awk_proof
        sed_proof = _classify_proven_inert_sed(shell_source)
        if sed_proof is not None:
            return sed_proof

    # Арифметика затирается ПОСЛЕ извлечения вложенных подстановок и ДО
    # токенизации: её голое выражение командой не является, а спрятанные в ней
    # реальные подстановки уже разобраны через ``substitutions``/``nested``.
    tokenize_source = _blank_ranges(shell_source, _arithmetic_spans(shell_source))
    tokens = _tokenize(tokenize_source)
    if tokens is None:
        return _merge(nested + [CommandClass.AMBIGUOUS])
    token_segments = list(_segments(tokens))
    direct = [_classify_simple(segment) for segment in token_segments]
    # P3a: рядом с `;`, `&&` или `|` доказательство инертности sed/awk для всего
    # источника неприменимо, и чтение скрипта уходило в общий путь носителя.
    # Доказательство применяется к сырому тексту каждого простого сегмента, только
    # если сырые сегменты совпали с токен-сегментами, и только понижает ambiguous
    # до ordinary: commit соседнего сегмента или подстановки не понижается.
    # Только для текста, который разбор видит ровно так же, как shell: без
    # подстановок и без затёртых диапазонов (арифметика, тела heredoc, комментарии).
    # Иначе сырой сегмент расходится с исполняемым словом: результат `$((…))`
    # bash склеивает с программой sed/awk (Code Review PR #31, B1).
    if CommandClass.AMBIGUOUS in direct and _raw_text_is_exact(
        command, tokenize_source, substitutions,
        uncertain_substitution or uncertain_heredoc,
    ):
        raw_segments = _aligned_raw_segments(tokenize_source, token_segments)
        if raw_segments is not None:
            direct = [
                _prove_segment_inert(raw.text) if segment_class is CommandClass.AMBIGUOUS
                else segment_class
                for segment_class, raw in zip(direct, raw_segments)
            ]
    verdict = _merge(nested + direct)

    # Запасной вердикт: разбор вручную никогда не совпадёт с полной грамматикой
    # shell, поэтому умолчание смещено с «не доказано, что это commit —
    # пропускаем» на «не доказано, что инертно — проверяем». Если разбор пришёл
    # к ordinary, но связка git+commit осталась в тексте, не доказанном
    # инертным, вердикт становится ambiguous и гейт прогоняет тесты. Цена
    # расхождения разбора с shell — лишний прогон, а не пропущенный commit.
    if verdict is CommandClass.ORDINARY and _residual_commit_candidate(
        _inert_free_text(command, heredocs)
    ):
        return CommandClass.AMBIGUOUS
    return verdict


def _command_from_hook_payload(raw: str) -> str:
    payload = json.loads(raw)
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict) or not isinstance(tool_input.get("command"), str):
        raise ValueError("tool_input.command отсутствует или не является строкой")
    return tool_input["command"]


def main(argv: Sequence[str]) -> int:
    if len(argv) != 2 or argv[1] not in ("classify", "classify-hook"):
        print("usage: commit_command_classifier.py classify|classify-hook", file=sys.stderr)
        return 2
    raw = sys.stdin.read()
    try:
        command = _command_from_hook_payload(raw) if argv[1] == "classify-hook" else raw
    except (json.JSONDecodeError, TypeError, ValueError) as error:
        print(f"не удалось разобрать вход commit-gate: {error}", file=sys.stderr)
        return 2
    print(classify_command(command).value)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

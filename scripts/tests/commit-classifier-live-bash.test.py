#!/usr/bin/env python3
"""Отрицательные контроли классификатора против живого bash (план 2026-12-09-hook-false-blocks, AC7).

Каждая команда из общего списка контролей (scripts/tests/fixtures/
commit-classifier-negative-controls.tsv, он же AC4 табличного теста) исполняется
настоящим bash в песочнице: во временном каталоге, со стендовым `git` первым в PATH.
Стенд ничего не делает, кроме отметки «вызван с подкомандой commit». Если bash
исполнил commit, вердикт классификатора обязан быть не ordinary. Обратное —
«bash не исполнил, классификатор перестраховался» — допустимо.

Чтобы контроль был содержательным, песочница даёт командам то, что им нужно для
реального запуска: переменные (A=git, B=commit, G=git, C='git commit -m x', S=x),
скрипты `x.sh`/`b.sh` с текстом `git commit -m x`, `x.py`, исполняющий свой argv,
копию launcher Python по пути `.claude/tools/run-python.sh`. Абсолютный каталог
`/usr/bin` в команде заменяется каталогом стенда, а inode `1234` — inode стенда:
так `find`, `parallel` и подобные находят стенд, а настоящий git не запускается.
Классификатор получает ту же команду, что исполнил bash.
"""
from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONTROLS = ROOT / "scripts" / "tests" / "fixtures" / "commit-classifier-negative-controls.tsv"
LAUNCHER = ROOT / ".claude" / "tools" / "run-python.sh"
CLASSIFIER = ROOT / ".claude" / "hooks" / "commit_command_classifier.py"
WINDOWS = os.name == "nt"

GIT_STUB = """#!/bin/sh
for argument in "$@"; do
  if [ "$argument" = commit ]; then
    printf 'commit\\n' >> "$OVERGATE_GIT_STUB_MARKER"
  fi
done
exit 0
"""
# Без строки `#!`: первая строка — сама команда, поэтому `sed -n 1p x.sh | sh` и
# `| xargs git` тоже исполняют commit; запуск по пути bash и execvp выполняют такой
# файл оболочкой.
COMMIT_SCRIPT = "git commit -m x\n"
ARGV_RUNNER = "import subprocess, sys\nsubprocess.run(sys.argv[1:])\n"


def controls() -> list[tuple[str, str]]:
    result = []
    for line in CONTROLS.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        expected, command = line.split("\t", 1)
        result.append((expected, command))
    return result


def write(path: Path, text: str, executable: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    if executable:
        path.chmod(0o755)


def sandbox() -> tuple[Path, Path]:
    """Песочница: каталог стенда и рабочий каталог команды."""
    base = Path(tempfile.mkdtemp(prefix="overgate-live-bash-"))
    stub_bin = base / "bin"
    work = base / "work"
    write(stub_bin / "git", GIT_STUB, executable=True)
    # Имена для glob/find-контролей: `gi` для `{}t`, `git` в рабочем каталоге для `?it`.
    write(stub_bin / "gi", "")
    write(work / "git", GIT_STUB, executable=True)
    for name in ("x.sh", "a.sh", "b.sh", "file.sh", "scripts/x.sh"):
        write(work / name, COMMIT_SCRIPT, executable=True)
    write(work / "f", "line\n")
    write(work / "README.md", "line\n")
    # Для контролей с арифметикой в программе sed/awk: команда `1e`/`system` на строке 1.
    write(work / "data.txt", "line\nline\n")
    write(work / "x.py", ARGV_RUNNER)
    (work / ".claude" / "tools").mkdir(parents=True)
    shutil.copy2(LAUNCHER, work / ".claude" / "tools" / "run-python.sh")
    return stub_bin, work


def bash_executes_commit(command: str) -> tuple[bool, str]:
    stub_bin, work = sandbox()
    try:
        marker = work.parent / "commit-called"
        live = command.replace("/usr/bin", str(stub_bin)).replace(
            "1234", str((stub_bin / "git").stat().st_ino))
        env = dict(os.environ)
        env.update({
            "PATH": os.pathsep.join([str(stub_bin), str(work), env.get("PATH", "")]),
            "HOME": str(work),
            "OVERGATE_GIT_STUB_MARKER": str(marker),
            "A": "git", "B": "commit", "G": "git", "C": "git commit -m x", "S": "x",
        })
        process = subprocess.Popen(["bash", "-c", live], cwd=work, env=env,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            # `watch` и подобные не завершаются сами: снимается вся группа процессов.
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
        return marker.exists() and marker.stat().st_size > 0, live
    finally:
        shutil.rmtree(work.parent, ignore_errors=True)


def bash_version() -> tuple[int, int]:
    result = subprocess.run(["bash", "-c", "echo ${BASH_VERSINFO[0]} ${BASH_VERSINFO[1]}"],
                            capture_output=True, text=True)
    major, minor = result.stdout.split()[:2]
    return int(major), int(minor)


def unsupported_by_bash(command: str, version: tuple[int, int]) -> str | None:
    """План og-pzl: трансформации `@P`/`@E` есть с bash 4.4, `wait -p` — с 5.1."""

    if ("@P}" in command or "@E}" in command) and version < (4, 4):
        return "bash < 4.4: нет @P/@E"
    if "wait -n -p" in command and version < (5, 1):
        return "bash < 5.1: нет wait -p"
    return None


def classify(command: str) -> str:
    result = subprocess.run(["sh", str(LAUNCHER), str(CLASSIFIER), "classify"], input=command,
                            capture_output=True, text=True, encoding="utf-8")
    if result.returncode != 0:
        return f"error {result.returncode}: {result.stderr.strip()}"
    return result.stdout.strip()


@unittest.skipIf(WINDOWS, "живой bash со стендовым git в PATH — только POSIX (full на Linux/macOS)")
class LiveBashDifferential(unittest.TestCase):
    def test_executed_commit_is_never_ordinary(self):
        executed = 0
        cases = controls()
        self.assertEqual(len(cases), 326, "список контролей AC4 и og-pzl неполон")
        version = bash_version()
        for _, command in cases:
            with self.subTest(command=command):
                skip = unsupported_by_bash(command, version)
                if skip:
                    print(f"SKIP {skip}: {command}", file=sys.stderr)
                    continue
                ran, live = bash_executes_commit(command)
                verdict = classify(live)
                if ran:
                    executed += 1
                    self.assertIn(verdict, ("ambiguous", "commit"),
                                  f"bash исполнил commit, а вердикт {verdict!r}: {live}")
                else:
                    self.assertIn(verdict, ("ambiguous", "commit", "ordinary"), f"{verdict!r}: {live}")
                print(f"{'EXEC' if ran else 'skip'} {verdict:9} {command}", file=sys.stderr)
        # Защита от вырождения: без стенда в PATH ни одна команда не исполнила бы commit,
        # и тест зеленел бы впустую. Порог — формы, исполнимые без parallel/fd/watch.
        self.assertGreaterEqual(executed, 20, f"исполнено commit: {executed}")

    def test_leading_pwd_is_not_evaluated(self):
        # План og-pzl v0.5.6: `$PWD` в начале значения доверен — абсолютный путь с ведущим
        # `/` падает в арифметике на синтаксисе раньше индекса из имени каталога.
        stub_bin, work = sandbox()
        try:
            marker = work.parent / "commit-called"
            script = (
                "d='a[$(git commit -m x)]'; mkdir -- \"$d\" && cd -- \"$d\" || exit 3\n"
                "export n=$PWD\n"
                "bash -c 'echo $((n))'\n"
                "bash -c '[[ n -eq 0 ]]'\n"
                "cd .. && export n=$OLDPWD\n"
                "bash -c 'echo $((n))'\n"
                "exit 0\n"
            )
            env = dict(os.environ)
            env.update({
                "PATH": os.pathsep.join([str(stub_bin), env.get("PATH", "")]),
                "HOME": str(work),
                "OVERGATE_GIT_STUB_MARKER": str(marker),
            })
            result = subprocess.run(["bash", "-c", script], cwd=work, env=env,
                                    stdin=subprocess.DEVNULL, capture_output=True,
                                    text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(marker.exists(), "payload из имени каталога исполнен")
            # Контроль стенда: тот же индекс в литерале исполняет commit.
            subprocess.run(["bash", "-c", "n='a[$(git commit -m x)]'; echo $((n))"],
                           cwd=work, env=env, stdin=subprocess.DEVNULL,
                           capture_output=True, timeout=30)
            self.assertTrue(marker.exists(), "стенд не исполняет commit — проверка пустая")
        finally:
            shutil.rmtree(work.parent, ignore_errors=True)

    def test_pwd_append_and_transitive_reference(self):
        # План og-pzl v0.5.7 (B13): `n+=$PWD` и `p=$PWD; n=1$p` — путь после префикса
        # делится по компонентам; при ненулевых переменных-компонентах индекс из имени
        # каталога исполняется. Вердикт классификатора — не ordinary.
        stub_bin, work = sandbox()
        # Логический путь без случайных компонентов: случайное имя временного каталога
        # может начинаться с цифры, и арифметика упадёт раньше индекса — проба пустая.
        link = Path("/tmp") / f"ogpzl_b13_{os.getpid()}"
        try:
            marker = work.parent / "commit-called"
            write(work / "y.sh", "echo $((n))\n")
            # Каталог с payload создаётся здесь, а не в тексте команды: классификатор
            # не должен видеть `git commit` в литерале, вердикт — только от og-pzl.
            (work / "a[$(git commit -m x)]").mkdir()
            link.symlink_to(work, target_is_directory=True)
            names = sorted(set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", str(link))))
            setup = ("export " + " ".join(f"{name}=1" for name in names) + "; "
                     f"cd -- {link}/\"$D\"; ")
            forms = [
                "export n=1; export n+=$PWD; bash ../y.sh",
                "n=1; declare -x n+=$PWD; bash ../y.sh",
                "p=$PWD; export n=1$p; bash ../y.sh",
                "p=$PWD; n=1$p bash ../y.sh",
            ]
            env = dict(os.environ)
            env.update({
                "PATH": os.pathsep.join([str(stub_bin), env.get("PATH", "")]),
                "HOME": str(work),
                "OVERGATE_GIT_STUB_MARKER": str(marker),
                "D": "a[$(git commit -m x)]",
            })
            executed = 0
            for form in forms:
                with self.subTest(form=form):
                    marker.unlink(missing_ok=True)
                    command = setup + form
                    subprocess.run(["bash", "-c", command], cwd=work, env=env,
                                   stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
                    ran = marker.exists()
                    executed += ran
                    verdict = classify(command)
                    self.assertIn(verdict, ("ambiguous", "commit"), f"{verdict!r}: {command}")
                    print(f"{'EXEC' if ran else 'skip'} {verdict:9} {form}", file=sys.stderr)
            print(f"B13: исполнено commit {executed} из {len(forms)}", file=sys.stderr)
            # Защита от вырождения: обход реален, иначе проверка вердикта пустая.
            self.assertEqual(executed, len(forms), "B13: стенд не исполнил payload")
        finally:
            link.unlink(missing_ok=True)
            shutil.rmtree(work.parent, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()

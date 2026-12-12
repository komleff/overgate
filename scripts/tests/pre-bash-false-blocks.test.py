#!/usr/bin/env python3
"""Сквозная проверка ложных блокировок через диспетчер (план 2026-12-09-hook-false-blocks, AC10).

Запись PreToolUse(Bash) из настоящего settings.json исполняется так же, как в
pre-bash-dispatch.test.py, в изолированном временном репозитории с копией хуков и
инструментов (без сети). Тяжёлый набор тестов не запускается: verify.sh фикстуры
только оставляет метку, и метка обязана отсутствовать.

Какие проверки реально исполнились, видно по журналу запусков Python: launcher
фикстуры заменён прослойкой, которая пишет имя запускаемого файла и передаёт вызов
настоящему launcher без изменений. Диспетчер, guard, гейт публикации и гейт коммита
остаются настоящими. Guard исполнился и пропустил команду, если после него в журнале
есть гейт публикации; гейт коммита разбирал команду, если в журнале есть классификатор.

На main строки GREEN блокируются (RED), на ветке исправления проходят. Отрицательные
контроли изменённой поверхности блокируются и там, и там.
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import tempfile
import unittest
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location(
    "pre_bash_dispatch", Path(__file__).resolve().parent / "pre-bash-dispatch.test.py")
dispatch = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(dispatch)

ENTRY, run, make_tree = dispatch.ENTRY, dispatch.run, dispatch.make_tree

GUARD = "check-repository-mutation.py"
PUBLISH = "check-merge-ready.py"
CLASSIFIER = "commit_command_classifier.py"
# Учитываются только запуски скриптов проверок. Прочие вызовы launcher (на macOS без
# нативного timeout помощник времени работает через `run-python.sh -c …`) в трассу не
# входят: их число зависит от платформы, а не от того, какие проверки исполнились.
CHECK_SCRIPTS = (GUARD, PUBLISH, CLASSIFIER)

# Прослойка launcher: журнал запусков и прозрачная передача вызова настоящему launcher.
LOGGING_LAUNCHER = """#!/bin/sh
if [ -n "${OVERGATE_LAUNCH_LOG-}" ]; then
  printf '%s\\n' "${1##*/}" >> "$OVERGATE_LAUNCH_LOG"
fi
exec sh "$(dirname -- "$0")/run-python-real.sh" "$@"
"""

# Полностью исправленные формы: итог диспетчера allow.
GREEN = [
    # O4: чтение скрипта через sed рядом с `;` (P3a).
    'sed -n \'1,40p\' scripts/tests/commit-command-classifier.test.sh; '
    'grep -c "expect\\|assert" scripts/tests/commit-command-classifier.test.sh',
    # og-24y: удаление файла `*.sh` (P3b).
    "rm scripts/diag-commit-tier-windows.sh",
    # Чтение GitHub API с endpoint в двойных кавычках (P4); гейт коммита — ordinary.
    'for n in 1 2; do gh api "repos/O/R/pulls/$n" --jq .title; done',
    # P6.1 (AC11): тело PR из файла `.overgate-runtime/` фикстуры — PATCH title/body.
    "gh api -X PATCH repos/O/R/pulls/31 -F body=@.overgate-runtime/b.md",
]

# O6: guard пропускает (P1/P4), гейт коммита по-прежнему блокирует (R1 вне scope).
PARTIAL_O6 = ('gh api "repos/komleff/overgate/commits/d9a4b3a/check-runs?per_page=100" '
              "--jq '.check_runs[].name'")

# Блок и на main, и на ветке исправления.
BLOCK_CONTROLS = [
    "echo a; sed -e 'e gh pr merge 1' file.sh",
    "./scripts/x.sh",
    ".claude/tools/run-python.sh -I x.py git commit -m x",
    '.claude/tools/run-python.sh -I .claude/tools/publish-pr-comment.py "$N" body.md',
    'gh api "repos/O/R/pulls/$n" -XPUT',
    "n='1/merge -X PUT'; gh api repos/O/R/pulls/$n",
    'gh api --method DELETE "repos/{owner}/{repo}/git/refs/heads/{branch}"',
]

# План P0 (2026-12-11-guard-dynamic-argv), AC1: на main a2dc694 проходили все хуки;
# теперь их блокирует сам guard (V8 здесь не проверяется — его держит классификатор).
# Причина сверяется: фикстура стоит на `main`, и G4 без неё блокировался бы правилом
# «push from protected branch», а не разбором refspec.
GUARD_P0_BLOCKS = [
    ('n=1/merge; gh api --template $((1)) --method PUT "repos/O/R/pulls/$n"',  # F1
     "dynamic gh api argument cannot prove safety"),
    ("gh api repos/o/r/git/refs/heads/main $(echo) -X DELETE",  # S1
     "dynamic gh api argument cannot prove safety"),
    ("git push -o $((1)) origin HEAD:main",  # G4
     "direct update of protected branch"),
]


class DispatcherFalseBlocks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tree = make_tree()
        tools = cls.tree / ".claude" / "tools"
        (tools / "run-python.sh").rename(tools / "run-python-real.sh")
        launcher = tools / "run-python.sh"
        launcher.write_text(LOGGING_LAUNCHER, encoding="utf-8", newline="\n")
        launcher.chmod(0o755)
        verifier = cls.tree / ".agents" / "project" / "verify.sh"
        verifier.write_text('#!/bin/sh\nprintf called > "$OVERGATE_SUITE_MARKER"\nexit 7\n',
                            encoding="utf-8", newline="\n")
        runtime = cls.tree / ".overgate-runtime"
        runtime.mkdir()
        (runtime / "b.md").write_text("body\n", encoding="utf-8", newline="\n")
        cls.aux = Path(tempfile.mkdtemp(prefix="overgate-false-blocks-"))
        cls.log = cls.aux / "launch.log"
        cls.marker = cls.aux / "suite-called"

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tree, ignore_errors=True)
        shutil.rmtree(cls.aux, ignore_errors=True)

    def dispatch(self, command: str) -> tuple[int, str, list[str]]:
        for path in (self.log, self.marker):
            if path.exists():
                path.unlink()
        code, err = run(ENTRY, command, self.tree, str(self.tree), extra_env={
            "OVERGATE_LAUNCH_LOG": str(self.log),
            "OVERGATE_SUITE_MARKER": str(self.marker),
        })
        logged = self.log.read_text(encoding="utf-8").split() if self.log.exists() else []
        launched = [name for name in logged if name in CHECK_SCRIPTS]
        self.assertFalse(self.marker.exists(), f"тяжёлый набор не должен запускаться: {command}")
        return code, err, launched

    def test_green_forms_pass_every_check(self):
        for command in GREEN:
            with self.subTest(command=command):
                code, err, launched = self.dispatch(command)
                self.assertEqual(code, 0, err)
                self.assertEqual(launched, [GUARD, PUBLISH, CLASSIFIER], err)

    def test_o6_guard_allows_but_commit_gate_still_blocks(self):
        code, err, launched = self.dispatch(PARTIAL_O6)
        self.assertEqual(code, 2, err)
        # Guard пропустил: после него исполнились гейт публикации и классификатор.
        self.assertEqual(launched, [GUARD, PUBLISH, CLASSIFIER], err)
        self.assertNotIn("BLOCKED", err)
        # Отказ гейта коммита называет применимое следующее действие (P5).
        self.assertIn("разбей команду на простые шаги", err)

    def test_negative_controls_stay_blocked(self):
        for command in BLOCK_CONTROLS:
            with self.subTest(command=command):
                code, err, launched = self.dispatch(command)
                self.assertEqual(code, 2, err)
                self.assertTrue(launched and launched[0] == GUARD, err)

    def test_p0_forms_blocked_by_guard(self):
        for command, reason in GUARD_P0_BLOCKS:
            with self.subTest(command=command):
                code, err, launched = self.dispatch(command)
                self.assertEqual(code, 2, err)
                # Блокирует именно guard: после него проверки не запускались.
                self.assertEqual(launched, [GUARD], err)
                self.assertIn(reason, err)

    def test_push_plan_forms_blocked_by_guard(self):
        # План push (2026-12-12-guard-push-dynamic-branch), AC1: D1, D8 и смена каталога.
        # Фикстура — репозиторий на защищённой ветке по умолчанию (main/master).
        dynamic = "dynamic git push refspec cannot prove protected branch safety"
        forms = [
            ('X="HEAD:main"; git push origin $X', dynamic),  # D1
            ("git push origin HEAD", "direct update of protected branch"),  # D8
            (f"cd '{self.tree}' && git push origin HEAD", dynamic),
        ]
        for command, reason in forms:
            with self.subTest(command=command):
                code, err, launched = self.dispatch(command)
                self.assertEqual(code, 2, err)
                self.assertEqual(launched, [GUARD], err)
                self.assertIn(reason, err)

    def test_indirect_expansion_blocked_by_guard(self):
        # План og-pzl, AC1: I1, I4, I10 через диспетчер — блокирует сам guard.
        reason = "re-evaluating expansion of unproven value cannot prove safety"
        forms = [
            'true "${X:=\\$(gh pr merge 1 --squash)}" "${X@P}"',  # I1
            "n='a[$(gh pr merge 1)]'; echo $((n))",  # I4
            "n='a[$(git commit -m x)]'; echo $((n))",  # I10
            # Fix-раунд 2 (план v0.5.4): FAIL-8 и FAIL-7 проходили и через pre-bash.sh.
            "n=$(cat f) bash -O extglob -c 'echo $((n))'",
            'for PS4 in "$(cat f)"; do set -x; true; done',
        ]
        for command in forms:
            with self.subTest(command=command):
                code, err, launched = self.dispatch(command)
                self.assertEqual(code, 2, err)
                self.assertEqual(launched, [GUARD], err)
                self.assertIn(reason, err)


if __name__ == "__main__":
    unittest.main()

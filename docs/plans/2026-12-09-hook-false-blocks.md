---
title: "Ложные блокировки read-only команд в commit-гейте и repository-mutation guard"
status: draft
version: "0.1"
date: 2026-12-09
tags: [overgate, hooks, guard, false-positive, critical]
related:
  - .claude/hooks/commit_command_classifier.py
  - .claude/hooks/check-tests-before-commit.sh
  - .claude/hooks/check-repository-mutation.py
  - scripts/tests/commit-command-classifier.test.sh
  - scripts/tests/repository-mutation-guard.test.sh
  - .agents/PIPELINE_ADR.md
---

# Ложные блокировки read-only команд в commit-гейте и repository-mutation guard

Режим: **CRITICAL**, named risk — ослабление fail-closed guard (пропуск реального
`git commit` или защищённой мутации). Автор: PM (Claude).
Поручение оператора 2026-12-09: «Выполни эту задачу здесь: Fix false blocks in Bash
commit/mutation hooks».

## 1. Источник и gap

**WHAT (оператор).** Read-only команды не должны блокироваться как возможный commit или
мутация. Реальные скрытые `git commit` и защищённые мутации по-прежнему блокируются.
Текст отказа должен называть применимое следующее действие.

**Наблюдения** (облачная сессия 2026-12-09, `main` `e04bec0`). Блокировки, которые агент
обходил вынесением кода в файл:

| # | Команда (сокращено) | Хук | Сообщение |
|---|---|---|---|
| O1 | `mkdir -p D && curl -sS -o F -w "%{http_code} %{size_download}\n" URL` | commit-гейт | «может скрывать git commit… Используй явный git commit» |
| O2 | `for u in …; do curl -o /dev/null -w "%{http_code}\n" "$u" …; done` | commit-гейт | то же |
| O3 | `python3 -I -c "…r'<div[^>]*…'…"` (inline Python) | commit-гейт | то же |
| O4 | `sed -n '1,40p' scripts/tests/commit-command-classifier.test.sh; grep -c "…" …` | commit-гейт | то же |
| O5 | `for n in 22 30; do gh api repos/O/R/pulls/$n --jq '…'; …; done` | mutation guard | «ambiguous executable context contains protected repository mutation» |

**As-built** (воспроизведено прямым вызовом `classify_command` и `_check_command`):

- R1. `_tokenize` (`shlex`, posix) снимает кавычки, после чего `_is_dynamic`
  (`[$`*?\[\]{}]`) считает динамикой символы `* ? [ ] { }` и внутри кавычек. По
  грамматике shell в одинарных и двойных кавычках они литеральны; в двойных кавычках
  активны только `$` и обратная кавычка. Минимальные RED: `curl -w "%{a} %{b}" URL`,
  `curl -w "%{c}" "$u"`, `curl "x}" "$u"` → `ambiguous`; при этом `curl "x}" "u"` →
  `ordinary`.
- R2. Даже без кавычек `{`/`}` раскрываются shell только в форме brace expansion (`{a,b}`,
  `{x..y}`); одиночная скобка или `{a}` литеральны. Сейчас любая скобка — динамика:
  `python3 -c "d={1: 2}; print(d)"` → `ambiguous` (перетокенизация payload непрозрачной
  обёртки: два соседних «динамических» слова `d={1:` и `2}`).
- R3. Отказ `ambiguous` советует «Используй явный git commit» и для команд, которые
  commit не делают. Следующего действия для read-only команды текст не даёт.
- R4. Mutation guard наследует вердикт R1/R2 (`classify_command` → AMBIGUOUS плюс
  `_embedded_mutation_candidate`), а затем отказывает `gh api` с динамическим endpoint
  («dynamic gh api endpoint/option cannot prove safety») и тогда, когда метод доказуемо GET:
  нет `-X/--method`, нет полей и тела запроса (`-f/-F/--field/--raw-field/--input`), все
  опции литеральны. GET не меняет состояние ни на каком endpoint, включая `…/merge`.

- R5. Доказательства инертности `sed`/`awk` (`_classify_proven_inert_sed`,
  `_classify_proven_inert_awk`) применяются только ко всему источнику из одной команды.
  Если рядом есть `;`, `&&` или `|`, `sed` идёт в общий путь непрозрачного носителя. Там
  его операнд-файл разбирается как возможная вложенная команда, и путь на `.sh`
  (`…/commit-command-classifier.test.sh`) даёт `ambiguous`. RED:
  `sed -n '1,40p' scripts/tests/commit-command-classifier.test.sh; grep -c x f` →
  `ambiguous`, а та же команда с операндом `f` → `ordinary`.

**Gap.** Сузить «динамику» до того, что shell действительно раскрывает (R1, R2), применять
доказательства `sed`/`awk` к каждому сегменту (R5), сузить отказ `gh api` до недоказанного
метода (R4) и исправить тексты отказов (R3). Принцип
§3.28/§3.32 «не доказано, что инертно, — блок» сохраняется. Литералы в кавычках и
одиночные скобки инертны по грамматике shell и доказываются разбором, а не догадкой,
поэтому изменение не требует нового ADR.

## 2. Scope

IN:
- `.claude/hooks/commit_command_classifier.py`: учёт кавычек при определении динамики
  слов верхнего уровня; скобки — динамика только в форме brace expansion; общий helper
  используется везде, где сейчас `_is_dynamic`; доказательства `sed`/`awk` — посегментно,
  с теми же whitelist программы и опций (запрет редиректов, `-i`, `-f`, `e`/`w`/`r` без
  изменений).
- `.claude/hooks/check-repository-mutation.py`: динамический endpoint `gh api` допустим
  только при доказанном GET (условия R4); при любой динамической опции или наличии
  метода/полей — прежний отказ.
- Тексты отказов в `.claude/hooks/check-tests-before-commit.sh` и mutation guard для
  ambiguous: что не доказано и что сделать (разбить команду, вынести скрипт в файл,
  для коммита — явный `git commit`).
- Тесты: `scripts/tests/commit-command-classifier.test.sh`,
  `scripts/tests/repository-mutation-guard.test.sh` (RED → GREEN).
- `CHANGELOG.md`, Memory Bank (`activeContext.md`) — одна запись.

OUT (non-goals):
- Перетокенизация payload непрозрачных обёрток сверх правила R2 (например, `{1,2}` в
  Python-коде остаётся `ambiguous`).
- Анализ значений переменных цикла (`$n`) и любые другие источники динамики (`$`,
  обратная кавычка, глоб без кавычек) — без изменений.
- Деградированный режим/тайм-ауты (ADR §3.40), dispatcher `pre-bash.sh`, Windows-маршрут.
- Выпуск/версия — решение оператора после merge.

## 3. Шаги

1. RED: добавить строки O1–O5 и минимальные RED из §1 в табличные тесты; убедиться, что
   они падают на `main`.
2. Классификатор: quote-aware признак динамики для слов (токенизатор возвращает слово и
   признак «содержит активную shell-динамику вне кавычек»), правило brace expansion.
3. Guard: ветка доказанного GET для `gh api` с динамическим endpoint.
4. Тексты отказов.
5. GREEN по таблицам, затем полный `bash scripts/verify-reference.sh`, CI на final HEAD.

## 4. Verification Contract

| AC | Ожидание | Метод |
|---|---|---|
| AC1 | O1–O4 и минимальные RED из R1/R2/R5 → `ordinary` | табличный тест классификатора |
| AC2 | O5 и `for n in 1 2; do gh api repos/O/R/pulls/$n --jq .title; done` → guard allow | табличный тест guard |
| AC3 | Все существующие ожидания обоих табличных тестов без изменений | регрессия |
| AC4 | Остаются `commit`/`ambiguous`: `nice {git,commit} -m x`, `nice {gi,xx}t commit`, `nice ?it commit`, `nice "$A" "$B"`, `nice "$G" commit`, `curl -w "%{a}" "$(git commit -m x)"`, `` nice `echo git` commit ``, незакрытая кавычка; посегментно: `echo a; sed -n 'e git commit' f`, `echo a; sed -i 1d f`, `echo a; sed -n 1p f > out`, `echo a; awk 'BEGIN{system("git commit")}'` | табличный тест классификатора |
| AC5 | Guard блокирует: `for n in 1; do gh api -X PUT repos/O/R/pulls/$n/merge; done`, `gh api repos/O/R/pulls/$n/merge -f merge_method=squash`, `gh api $OPTS repos/O/R/pulls/1`, `gh api --method "$M" repos/O/R/pulls/$n/merge`, `gh pr merge 1` | табличный тест guard |
| AC6 | Текст ambiguous-отказа commit-гейта не предписывает `git commit` как единственное действие и называет: разбить команду или вынести скрипт в файл | тест на stderr хука |
| AC7 | Полный `bash scripts/verify-reference.sh` PASS; CI Linux/macOS/Windows зелёный на final HEAD | deterministic |

Edge/error: незакрытая кавычка или ошибка токенизации → `ambiguous` (как сейчас).
Экранированный символ вне кавычек (`\{`) литерален. `$` и обратная кавычка в двойных
кавычках остаются динамикой. Invariant: ни один кейс текущих таблиц не меняет класс.

## 5. Риски и rollback

- Named risk — fail-open. Митигация: правила взяты из грамматики shell (кавычки, brace
  expansion), а не из списка «безопасных» команд; негативные контроли AC4/AC5;
  независимое Code Review по named risk.
- Rollback: revert коммитов PR; guard возвращается к прежней строгости, данные не
  затрагиваются.

## 6. Бюджет проверок (CRITICAL, 6)

Plan Review → QA → Code Review → affected QA → scoped re-review (резерв 1).

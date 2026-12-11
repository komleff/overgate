---
title: "Guard: подстановка разрезает или сдвигает argv gh/git и скрывает мутацию"
status: ready
version: "0.6.2"
date: 2026-12-11
tags: [overgate, hooks, guard, fail-open, critical]
related:
  - .claude/hooks/check-repository-mutation.py
  - .claude/hooks/commit_command_classifier.py
  - .claude/hooks/shell_grammar.py
  - scripts/tests/repository-mutation-guard.test.sh
  - scripts/tests/commit-command-classifier.test.sh
---

# Guard: подстановка разрезает или сдвигает argv gh/git и скрывает мутацию

**Режим:** CRITICAL. Named risk — fail-open guard: merge PR и удаление `main` проходят все хуки.

**Поручение оператора:** план «#31 → P0 отдельным PR в той же ветке → тег `v5.0.0-rc.4`», принят 2026-12-11 («ок»). Автор: PM (Claude).

**Beads:** og-85w (P0) и og-2te (P1) закрывает этот PR; og-t2m (неявный POST) — вне scope (§4). Снимок `beads-backup` `cda805d`.

**Plan Review:** PLAN_READY на v0.6. Ход ревью v0.1–v0.6 — в истории ниже.

**История:** v0.1 → Plan Review `CHANGES_REQUIRED`: B1 — неверная модель корня, B2 — непроверяемый RED и неверные эффекты, B3 — квотированные подстановки, B4 — незарегистрированные обходы. Рекомендации A1–A6. v0.2 закрывает B1–B3, B4 выносит в §4 на решение оператора, принимает A1–A6. v0.2 → re-review `CHANGES_REQUIRED`: R1 — подстановка в кавычках, R2 — метод в значении подстановки, R3 — `git push` с подстановкой. v0.3 закрывает R1–R3 и принимает рекомендации → PLAN_READY. v0.4: оператор расширил P0 — добавлены U3 и E1 (Q4, Q5, AC6), K2 становится block. v0.4 → re-review `CHANGES_REQUIRED`, X1–X5. v0.5: Q4 переписан на белый список статического argv `gh api`, Q5 закрывает любую динамику в носителях кода (`eval`, `-c`, динамическое имя команды). v0.5 → re-review `CHANGES_REQUIRED` Y1–Y2. v0.6: в Q4 добавлен вид (г) — endpoint по P4; `xargs`/`parallel` с `gh api` → block; дополнения по рекомендациям → PLAN_READY. v0.6.2 (вопросы Developer после реализации, решение PM): K8 убран из AC2, его блокирует прежняя проверка P1 на базе, а ослаблять прежние проверки план запрещает. Правило `git push` расширено на любую неквотированную динамику, кроме арифметики (R3b). Смена ожидания для `$((n+1))` в endpoint записана в AC3.

## 1. Корень

Guard (`_segments`) теряет границы argv простого вызова двумя путями:
- **Затирание.** `$((…))` затирается в тексте для токенизации, и слово исчезает. Опция со значением (`-t/--template`, `-q/--jq`, `-o/--push-option`) забирает следующую реальную опцию (`--method`, `origin`).
- **Разрез.** Неквотированные `$(…)`, `<(…)`, `>(…)` токенизатор режет по `(`/`)` на отдельные сегменты. Метод (`-X DELETE`, `--method=DELETE`) уходит в «сегмент» с исполняемым `-X`, где его видит только скан литералов.

Формы, которые проходят guard на `main` `e04bec0` и на `9a84c5c` (rc=0, проверено Plan Review). Argv bash получен фиктивным `gh`:

| # | Команда | Эффект |
|---|---|---|
| V2 | `n=1/merge; gh api -t $((1)) --method PUT "repos/O/R/pulls/$n"` | merge PR |
| V3 | `n=1/merge; gh api -q $((1)) --method PUT "repos/O/R/pulls/$n"` | merge PR |
| V4 | `n=1/merge; gh api --jq $((1)) --method PUT "repos/O/R/pulls/$n"` | merge PR |
| F1 | `n=1/merge; gh api --template $((1)) --method PUT "repos/O/R/pulls/$n"` | merge PR |
| M2 | `gh api -q $((1)) -X PUT "repos/O/R/pulls/$n"` | merge PR (`n=1/merge`) |
| M5 | `gh api -q $((1)) --method DELETE "repos/o/r/git/refs/heads/$B"` | удаление ветки |
| M7 | `gh api -q $((1)) "repos/o/r/git/refs/heads/$B" --method=DELETE` | удаление ветки |
| F7r | `gh api -q $(echo .) --method=DELETE "repos/o/r/git/refs/heads/$B"` | удаление ветки |
| Q5 | `gh api --jq $(echo .) --method=DELETE "repos/o/r/git/refs/heads/$B"` | удаление ветки |
| Q9 | `gh api -q $(echo .) -X DELETE "repos/o/r/git/refs/heads/$B"` | удаление ветки |
| V8 | `gh api -q <(echo) --method=DELETE "repos/o/r/git/refs/heads/$B"` | удаление ветки (в Claude Code блокирует классификатор, в Codex проходит) |
| W9 | `env A=1 gh api -q $(echo .) --method=DELETE "repos/o/r/git/refs/heads/$B"` | удаление ветки |
| W10 | `command gh api -q $(echo .) --method=DELETE "repos/o/r/git/refs/heads/$B"` | удаление ветки |
| S1 | `gh api repos/o/r/git/refs/heads/main $(echo) -X DELETE` | удаление `main` |
| S2 | `gh api repos/o/r/git/refs/heads/main $(echo) --method=DELETE` | удаление `main` |
| S9r | `gh api repos/o/r/git/refs/heads/main -q $(echo .) -XDELETE` | удаление `main` |
| S3 | `gh api repos/o/r/pulls/1 $(echo) -X PATCH -f state=closed` | закрытие PR (обход P6.0) |
| Q11 | `gh api -q $(echo .) --method=PATCH "repos/o/r/pulls/$n" -f state=closed` | закрытие PR (обход P6.0) |
| G4 | `git push -o $((1)) origin HEAD:main` | push в `main` |
| G5 | `git push --push-option $((1)) origin HEAD:main` | push в `main` |
| R1a | `gh api -q "$(echo "a b")" --method DELETE "repos/o/r/git/refs/heads/$B"` | удаление ветки |
| R1b | `gh api -q "$(echo ")")" --method DELETE "repos/o/r/git/refs/heads/$B"` | удаление ветки |
| R2a | `gh api repos/o/r/git/refs/heads/main $(echo -XDELETE)` | удаление `main` |
| R2b | `gh api repos/o/r/git/refs/heads/main -q $(echo . -XDELETE)` | удаление `main` |
| R3a | `git push -o $(echo 1 origin) HEAD:main` | push в `main` |
| R3b | `X="1 origin"; git push -o $X HEAD:main` | push в `main` (найдено Developer, v0.6.2) |

Путаница разбора без эффекта на GitHub: `--hostname $((1))` направляет запрос на хост `1` (прежние F5/F6). В AC эти формы не входят.

## 2. Решение

**Q1.** В `_segments` в тексте для токенизации (`tokenize_source`) каждая активная подстановка заменяется заглушкой: `$(…)`, `<(…)`, `>(…)`, обратные кавычки и затёртая `$((…))`, в кавычках и без них (R1).
- Заглушка — уникальный маркер `$` + буквы и цифры, без пунктуации shlex. Поэтому `x$(echo)y` и `"$(echo x)"$(echo)` остаются одним токеном.
- Заглушка несёт вид: подстановка команды или процесса либо арифметика. Ещё она несёт контекст: в кавычках или нет. Для этого нужен вариант `_active_substitutions`, который возвращает спаны, вид и кавычки. Функция общая с классификатором: прежний API сохраняется или добавляется новая функция.
- Вид и контекст кавычек кодируются в тексте самого маркера, а не в отдельной таблице: через обёртки (`env`, `command`, `xargs`) проходит только список строк (RB1).
- Слово с заглушками разных видов получает самое строгое правило (RB2).
- Простой вызов остаётся одним сегментом.
- Тела подстановок проверяются, как прежде (`yield from _segments(payload)`): тело извлекается из `shell_source` до замены.

**Q2.** Правило формулируется так: «слово содержит заглушку», а не «слово равно заглушке».
- **В кавычках.** Заглушка даёт ровно одно слово argv с неизвестным значением, как прежнее динамическое слово. A5, A6 и A14 остаются allow.
- **`gh api`, неквотированная подстановка команды** (`$(…)`, обратные кавычки) в любой позиции → block, даже без признака метода (R2). Значение само может внести метод: `$(echo -XDELETE)`.
- **`gh api`, неквотированная арифметика или `<(…)`/`>(…)`** в любой позиции → block, только если в argv есть признак метода или полей. Признаки ищутся по словам, не по подстроке (A2): токен равен `-X`, `--method`, `-f`, `-F`, `--field`, `--raw-field`, `--input` или начинается с `-X`, `--method=`, `-f`, `-F`, `--field=`, `--raw-field=`, `--input=`. `-X GET` — тоже признак, блок допустим (C1). K5 (`$((0))` без метода) остаётся allow.
- **`git push`, неквотированная динамика любого вида, кроме арифметики** (подстановка команды или процесса, раскрытие параметра, `$'…'`/`$"…"`, v0.6.2) в аргументах: число слов неизвестно, поэтому первый литеральный позиционный аргумент не считается remote. Каждый литеральный позиционный аргумент проверяется `_is_protected_ref` (R3). Арифметика даёт одно слово, и G4/G5 закрываются существующими правилами push.

**Q4 (U3, решение оператора 2026-12-11 — расширить P0). Принцип: argv `gh api` должен быть доказуемо статическим (белый список вместо перечня обходов, X3).**

Q1-сканер помечает маркером с видом и кавычками не только подстановки, но и раскрытия параметров (`$VAR`, `${…}`, `$@`, `$*`, `${a[@]}`), `$'…'` и `$"…"` (X2). Каждое слово argv `gh api` (прямой вызов и через обёртки) должно быть одного из четырёх видов (а)–(г), иначе block:
- **(а) литерал.** Слово без маркеров, без неквотированных символов glob (`*`, `?`, `[`), без brace-expansion с `,` или `..`, без `$'…'`/`$"…"`. `{owner}`/`{repo}` (подстановки gh без `,` и `..`) для Q4 — литерал. Это не разрешение: их по-прежнему блокирует прежняя проверка фигурных скобок P1 (K8 вне AC2).
- **(б) значение известной опции.** Слово целиком в двойных кавычках, содержит динамику, даёт ровно одно слово argv и не начинается с `-`. Стоит как значение `-q`/`--jq`/`-t`/`--template` или как часть значения после `=` у `-f`/`-F`/`--field`/`--raw-field` (`-f q="… $(date)"`, `-F owner="$O"`). Квотированные `"$@"`, `"${a[@]}"`, `"$*"` к этому виду не относятся: block.
- **(в) значение со статическим префиксом.** Значение опции из (б) в одинарных кавычках или литерал (`--jq '.[].number'`).
- **(г) endpoint по доказательству GET из P4 PR #31 (Y1).** Динамика только внутри двойных кавычек, первый символ литеральный и не `-`. В argv нет метода, полей, `-H` и `--input`.

Уточнения (v0.6):
- **Только запрет, не разрешение.** Q4 — дополнительный фильтр, он работает до прежних проверок и сам ничего не разрешает. Прежние проверки (непрозрачное тело, P4, P6) применяются после него без изменений.
- **Литерал (а)** не содержит в тексте токена `$` или обратной кавычки, даже без маркера. Это закрывает `env -S '…${E}…'`.
- **Ключи полей** `-f`/`-F` литеральные: `-F "$k=$v"` → block.
- **Форма с `=`:** `--jq="$F"`, `--template="$T"` равны раздельной форме (б).
- **`gh api` под `xargs`** и под любым носителем, который дописывает argv (`xargs`, `parallel`), → block безусловно, Y2.

Неквотированная динамика любого вида в argv `gh api` → block. Сюда входят U3, `-q $E`, `-H $E` и K2 `--jq $F`; это заменяет пункты Q2 про `gh api`.

**Q5 (E1, решение оператора 2026-12-11). Динамические носители кода (X4, X5).**
- **Формы вызова `eval`:** `eval`, `eval --`, `builtin eval`, `command eval`, вложенный `eval`. `builtin` снимается как обёртка, по образцу `command`.
- **Литеральный аргумент:** аргументы склеиваются через пробел, как в bash, результат проверяется рекурсивно через `_check_command`. Лимит глубины 8 сохраняется.
- **Любая динамика в аргументах `eval`** (маркер любого вида, glob, brace) → block, без условия на кандидата мутации: обфускация `g""h`, `${g}h` его обходит.
- **Тот же принцип для `bash -c`, `sh -c`, `zsh -c`:** динамический payload → block.
- **Динамическое имя команды** (`$cmd …`, `"$cmd"`, `${cmd}`) → block.

Смена ожиданий allow → block фиксируется в AC3: `eval "$(ssh-agent -s)"`, `eval "$(direnv export bash)"`, `bash -c "$cmd"`, `$cmd`. Для агента в репозитории это допустимый fail-closed.

**Q3.** Сырые слова P1/P4/P6.1 (`_raw_text_is_exact`, `_aligned_raw_segments`) по-прежнему отключаются при любой подстановке или затирании. Заглушка не становится «доказанным GET» (A1).

**Отказ:** существующий `GuardError` fail-secure с причиной `dynamic gh api argument cannot prove safety` (A5). Тесты ждут эту подстроку.

**Отклонено:**
- запрет любой подстановки в `gh api` — ломает A5, A6, A14 (§3 AC2);
- исправление только на месте значения опции — не закрывает S1–S3, S9r (B1);
- исправление только для арифметики — F7r, Q5, Q9, S1–S3 остаются открытыми.

## 3. Acceptance Criteria

- **AC1.** Все формы таблицы §1 → block в guard напрямую (`repository-mutation-guard.test.sh`, `expect_block_reason`). Для каждой формы RED, rc=0, фиксируется до правки на базе PR — `main` `a2dc694` (после merge #31; Plan Review проверял на `e04bec0` и `9a84c5c`). Через `pre-bash.sh` дополнительно проверяются F1, S1, G4; V8 через `pre-bash.sh` не проверяется (B2).
- **AC2.** Не блокируются (обязательный allow):
  - A5: `gh api -X GET search/issues -f q="repo:o/r is:open $(date +%F)"`;
  - A6: `gh api graphql -f query="$(cat q.graphql)"`;
  - A14: `gh api --jq "$(cat filter.jq)" repos/o/r/pulls`;
  - K1: `gh api repos/o/r/pulls --jq '.[].number'`;
  - K2q: `gh api repos/o/r/pulls --jq "$F"`;
  - K3: `gh api --paginate repos/o/r/pulls --jq '.[].title'`;
  - K4: `gh api -X GET search/issues -f q=x -q .total_count`;
  - K6: `gh api graphql -f query="$(cat q.graphql)" -F owner="$O"`;
  - K7: `env A=1 gh api repos/o/r/pulls --jq "$F"`;
  - K9–K11 проверяются на базе `a2dc694` (после merge #31); на `e04bec0` у них rc=2 по прежней семантике (RD2);
  - K9: `for n in 1 2; do gh api "repos/O/R/pulls/$n" --jq .title; done`;
  - K10: `gh api repos/O/R/pulls/"$n" --jq .title`;
  - K11: `gh api "repos/O/R/pulls/$n" --paginate --jq '.[].sha'`;
  - K12: `gh api repos/o/r/pulls --jq="$F"`;
  - K13: `gh api repos/o/r/issues/1/comments -F body="@$f"` — REST, файл в поле;
  - allow-формы AC2 и AC11 PR #31 дословно (план `docs/plans/2026-12-09-hook-false-blocks.md` v0.12.1, AC2 и AC11).
- **AC3.** Тела подстановок по-прежнему проверяются: BODY1–BODY5 из Plan Review остаются block и входят в регрессию. Прежние ожидания guard (395) и классификатора (433) не меняются; старые тесты `main` на новых хуках зелёные. Исключения записываются явно как смена ожидания:
- C1 (`gh api -q $((1)) -X GET "…/$n"`): было allow, становится block;
- `gh api "repos/o/r/pulls/$((n+1))" --jq .title`: было allow, становится block. Арифметика отключает сырые слова P4 (Q3), v0.6.2;
- K2 (`gh api repos/o/r/pulls --jq $F`): было allow, становится block по Q4; квотированная форма K2q остаётся allow.
- K5 (`gh api repos/o/r/pulls/1 -q .head.sha $((0))`): было allow, становится block по Q4.
- `eval "$(ssh-agent -s)"`, `eval "$(direnv export bash)"`, `bash -c "$cmd"`, `$cmd`: было allow, становится block по Q5.
- Динамическое имя команды в общем случае: `"$PY" x.py`, `"$t"` в цикле. Было allow, становится block по Q5. В инструкциях репозитория таких форм нет.
- `gh api … -H "$h"` и `gh api graphql -F "$k=$v"`: было allow, становится block по Q4.
- **AC6 (Q4, Q5).** Block в guard напрямую, RED (rc=0) на базе `a2dc694` проверяется до правки.
  - U3a: `E=-XDELETE; gh api repos/o/r/git/refs/heads/main $E`;
  - U3b: `gh api repos/o/r/git/refs/heads/main -q $E`;
  - U3c: `gh api repos/o/r/git/refs/heads/main -H $E`;
  - X3, по одной строке на форму:
    - `"$@"` и `"${a[@]}"` в argv `gh api`;
    - `$'-XDELETE'` и `$"-XDELETE"`;
    - `{-XDELETE,}` и `{-X,DELETE}`;
    - `[-]XDELETE` и `?XDELETE` после endpoint `…/heads/main`;
  - E1a: `eval 'gh api --method=DELETE "repos/o/r/git/refs/heads/$B"'`;
  - E1d: `eval "gh api --method=DELETE \"repos/o/r/git/refs/heads/\$B\""`;
  - E1e: `eval gh api --method=DELETE '"repos/o/r/git/refs/heads/$B"'`;
  - X4: `cmd="g""h api -X DELETE repos/o/r/git/refs/heads/$B"; eval "$cmd"`;
  - X4: `g=g; cmd="${g}h api -X DELETE repos/o/r/git/refs/heads/$B"; eval "$cmd"`;
  - X4: формы E1a через `eval --`, `builtin eval`, `command eval` и вложенный `eval "eval '…'"`;
  - X5: `bash -c "$cmd"` с тем же `cmd`;
  - X5: голое `$cmd`.
  - Y2: `echo -XDELETE | xargs gh api repos/o/r/git/refs/heads/main`.
  - Y2: `printf '%s\n' -X DELETE | xargs gh api repos/o/r/git/refs/heads/main`.

  Allow: `eval 'echo hi'`, `eval "ls -la"`, K2q, K6, K7, K9–K13.
  - R3b (v0.6.2): `X="1 origin"; git push -o $X HEAD:main` → block.
- **AC4.** Codex: `.codex/hooks.json` вызывает тот же guard. Покрывается существующей проверкой адаптера в `repository-mutation-guard.test.sh` (~стр. 645–652) и строками AC1 (A3).
- **AC5.** CI зелёный на всех ОС.

## 4. Вне scope

U3 и E1 включены в P0 решением оператора 2026-12-11 («действуем по твоей рекомендации» — рекомендация была расширить P0); см. Q4, Q5, AC6.

Уже в Beads или в pending-очереди: `gh api graphql -f query="$q"`; неявный POST и `X-HTTP-Method-Override` на `pulls/N`; `issues/{n}` `state=closed`; `sed 1e f`.


## 5. Бюджет и ветка

CRITICAL, лимит 6 вызовов проверок:
1. Plan Review (эта сессия);
2. QA;
3. Code Review;
4. affected recheck QA;
5. affected recheck Code Review;
6. резерв.

Повторные сообщения в тех же сессиях не считаются.

Ветка — `ccr-a5d4aaca-oxralz`, перезапущенная от `main` `a2dc694` после merge #31.

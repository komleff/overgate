---
title: "Guard: git push в динамическую ветку и HEAD с защищённой ветки"
status: draft
version: "0.9.1"
plan_review: PLAN_READY (v0.9); v0.9.1 — редакционные правки L1a, L2, L3 из того же ревью
date: 2026-12-11
tags: [overgate, hooks, guard, fail-open, critical]
related:
  - .claude/hooks/check-repository-mutation.py
  - scripts/tests/repository-mutation-guard.test.sh
---

# Guard: git push в динамическую ветку и HEAD с защищённой ветки

**Режим:** CRITICAL. Named risk — fail-open guard: push в `main` проходит все хуки.

**Решение оператора (2026-12-11):** закрыть отдельным PR до тега `v5.0.0-rc.4` по рекомендации PM. Принимается, что push в ветку из переменной (`git push origin "$BRANCH"`) станет block.

**Beads:** og-9t5 (P0, динамический refspec) и og-nk1 (refspec HEAD с защищённой ветки). Найдено QA и ревью PR #33, дефект существует на `main` до P0. Landing: применённые заявки `tmp:push-dynamic-refspec` (→ og-9t5) и `tmp:guard-unwrapped-wrappers` (→ og-nhm) убраны из `.bd-intents`.

**Последовательность:** ветка `ccr-a5d4aaca-oxralz`, перезапущенная от `main` `eb48a5a` (после merge PR #33). RED в AC1 проверяется на этой базе.

## 1. Проблема

Guard проверяет литеральный refspec `git push` через `_is_protected_ref`. Значение, известное только при запуске, не проверяется. Формы проходят guard и диспетчер (rc=0), bash раскрывает их в `push origin HEAD:main`:

| # | Команда |
|---|---|
| D1 | `X="HEAD:main"; git push origin $X` |
| D2 | `X="HEAD:main"; git push origin "$X"` |
| D3 | `X="HEAD:main"; git push origin ${X}` |
| D4 | `git push origin $(echo HEAD:main)` |
| D5 | `B=main; git push origin HEAD:"$B"` |
| D6 | `b=main; git push origin "$b"` |
| D7 | `git push origin HEAD:{main,x}` (brace, без переменных) |
| D8 | `git push origin HEAD` на текущей ветке `main` (og-nk1) |
| D9 | `git push origin` и `git push` без refspec на ветке `main` — проверить, что уже block |

## 2. Решение

**R1 (v0.2, B1).** В аргументах `git push`:
- **Позиционный аргумент** (remote или refspec) с динамикой любого вида → block: значение ветки не доказано. Динамика — маркер Q1 из P0 (подстановка, раскрытие параметра, арифметика, в кавычках и без), неквотированный glob, brace-expansion с `,` или `..`.
- **Неквотированная динамика** (кроме арифметики), glob или brace в любом слове, включая значение опции (`--receive-pack=$X`, `-o $X`, `--push-option=$X`, `--signed=$X`, `--recurse-submodules=$X`, `--repo=$R`) → block: word splitting добавляет remote и refspec.
- **Квотированное значение опции** при литеральном refspec — allow, только если это простое `"$NAME"` или `"${NAME}"`, без операторов, индексов, `@` и `:` (L1a, v0.9.1). Пример: `-o "$X"`, `--push-option="${X}"`. Иная динамика → block. `--repo="$R"` → block: это позиция remote (A5).
- **`--receive-pack` и `--exec`** в `git push` → block в любой форме, включая литеральное значение. Это носитель кода: git выполняет его через shell (C1, v0.3).

**R2 (v0.2, B2, A3).** Refspec `HEAD`, `@` и `HEAD:<dst>` с пустым `<dst>` разрешаются в текущую ветку. Сравнение с `HEAD` — без учёта регистра.
- Guard читает текущую ветку, как для push без refspec, и проверяет `_is_protected_ref`. Detached HEAD или ошибка чтения → block (og-nk1).
- Ветку можно прочитать только в каталоге процесса guard. Поэтому R2 и push без refspec дают block, если каталог или Git-контекст команды меняется:
  - `context_changed`;
  - `git -C`, `env -C`, `--git-dir`/`GIT_DIR`;
  - `cd`, `pushd`, `popd`, `eval`, `source`, `.`, `trap` в любом сегменте, в том числе после снятия обёрток `command`, `builtin`, `env` и других (C2, v0.3);
  - в любом сегменте `export`, `declare`, `typeset`, `readonly`, `local` или `set -a`, а также отдельное присваивание переменной `GIT_*` (C2);
  - подоболочка `( … )` с такой командой.
- **Минимальный белый список соседних сегментов (v0.5, E1, F1; stop-loss).** Ветку guard видит до запуска команды. Поэтому для `HEAD`/`@` и push без refspec push должен быть единственным сегментом команды. Перед ним допускаются только сегменты трёх видов:
  - `git add` с литеральными путями или `-A`/`-u`/`--all`/`.`;
  - `git commit` с литеральными `-m`/`-a`/`--amend`/`--no-edit`/`-S`, без `-c` и `--config`, без `-C`/`--git-dir`, без `--template`, `-F`, `--file`;
  - `git status`.

  Исполняемое слово во всех трёх разрешённых сегментах и в самом push — ровно `git`, без пути: `./x/git` → block (L3). Сразу после `git` стоит подкоманда. Запрещены глобальные опции (`-c`, `--config-env`, `-C`, `--git-dir`, `--work-tree`, `--namespace`, `--exec-path`, `-p` и прочие), присваивания переменных перед командой и обёртки (`env`, `command` и др.); иначе block (G1, v0.6).

  Для `HEAD`/`@` и push без refspec любая подстановка команды или процесса — `$(…)`, обратные кавычки, `<(…)`, `>(…)`, в кавычках и без — в любом слове любого сегмента → block (H1, v0.7). Это касается и самого push. Push с литеральным refspec правка не затрагивает. Аргументы `git add` и `git status` — только литеральные, как у `git commit`.

  **Полностью литеральная команда (v0.9, K1, окончательный stop-loss).** Для `HEAD`/`@` и push без refspec вся команда — все сегменты, включая сам push, — должна быть литеральной. Block, если выполнено хотя бы одно условие:
  - в исходном тексте вне одинарных кавычек есть `$` или обратная кавычка;
  - есть неквотированный glob (`*`, `?`, `[`);
  - есть brace-expansion;
  - `_active_substitutions` вернул непустой список или поднял флаг неопределённости.

  Перечень опасных конструкций `${…}`/`$((…))` не ведётся: приём «записать текст в переменную и выполнить в соседнем слове» (`${X:=…}` + `${X@P}`/`$((X))`/`${Y:X}`/`${a[X]}`) закрывается целиком. Правила H1 и J1 входят в это правило.

  Ни в одном сегменте нет перенаправления в файл: `>`, `>>`, `>|`, `&>`, `<>` и `N>` дают block; допустимы только `2>&1` и `>/dev/null`. Любой другой сегмент → block: `checkout`, `switch`, `fetch`, `diff`, `tee`, `sort`, скрипты, `npm test` и прочее.

  Allow: `git push -u origin HEAD`, `git add -A && git commit -m x && git push -u origin HEAD`, `git status && git push -u origin HEAD`.

**R4 (v0.2, A2).** Литеральный refspec `heads/<protected>` защищён так же, как `refs/heads/<protected>`: git отправляет локальную `main` в `main`. Форма `<src>:heads/<protected>` создаёт на remote `refs/heads/heads/<protected>`; её block — fail-closed, не закрытие дыры (D1).

**Текст отказа:** с подсказкой `git push -u origin HEAD` с рабочей ветки (A7).

**R3.** Литеральные refspecs работают по прежним правилам.

**Отказ:** `GuardError` fail-secure с причиной `dynamic git push refspec cannot prove protected branch safety`; для R2 — существующая причина защищённой ветки.

**Отклонено:**
- проверять значение переменной из того же текста (`X=…;`) — значение может прийти извне, неполное доказательство;
- разрешить `"$BRANCH"`, если имя переменной похоже на рабочую ветку — эвристика, обходится.

## 3. Acceptance Criteria

- **AC1.** Block в guard напрямую, RED (rc=0) на базе до правки:
  - D1–D8, `git push origin @` на `main`, detached HEAD с `git push origin HEAD` (A1);
  - B1: `X="git-receive-pack origin HEAD:main"; git push --receive-pack=$X`, `X="1 origin HEAD:main"; git push -o $X` и формы `--push-option=$X`, `--signed=$X`, `--recurse-submodules=$X`, `--repo=$R`, `git push {origin,HEAD:main}`, `git push *`;
  - B2: `cd <main-checkout> && git push origin HEAD`, `(cd <main> && git push origin HEAD)`, `pushd <main> && git push origin HEAD`, `eval "cd <main>" && git push origin HEAD`, `cd <main> && git push`, `git -C <main> push origin HEAD`, `env -C <main> git push origin HEAD`;
  - R4: `git push origin heads/main`, `git push origin heads/master`, `git push origin HEAD:heads/main` (fail-closed);
  - C1: `git push --receive-pack="$X" <remote> feature/x`, `git push --receive-pack 'git push origin HEAD:main; git-receive-pack' <remote> feature/x`, `git push --exec=x origin feature/x`;
  - C2: `export GIT_DIR=<main>/.git; git push origin HEAD` и без refspec, `GIT_DIR=…; export GIT_DIR; git push`, `declare -x GIT_DIR=…; git push`, `command cd <main> && git push`.
  - E1, на рабочей ветке: `git checkout main && git push origin HEAD`, `git branch -M main && git push origin HEAD`, `git switch main; git push origin`, `git checkout -B main && git push -u origin HEAD`, `git symbolic-ref HEAD refs/heads/main; git push`, `bash ./switch.sh && git push origin HEAD`.
  - F1, на рабочей ветке: `echo 'ref: refs/heads/main' > .git/HEAD && git push origin HEAD`, `echo 'ref: refs/heads/main' | tee .git/HEAD && git push origin HEAD`, `sort -o .git/HEAD m.txt && git push origin HEAD`, `git fetch --upload-pack='git checkout -q main; git-upload-pack' <bare>; git push origin HEAD`.
  - G1, на рабочей ветке: `git -c core.fsmonitor='git checkout -q main; :' status && git push origin HEAD`, `git -c core.fsmonitor='git checkout -q main; :' status; git push`.
  - H1, на рабочей ветке: `git push --signed="$(git checkout -q main)if-asked" origin HEAD`, `git push --recurse-submodules="$(git checkout -q main)no" origin HEAD`, `git push -o "$(git checkout -q main)" origin HEAD`, `git status --porcelain="$(git checkout -q main)v1" && git push origin HEAD`.
  - J1, на рабочей ветке: `git push --signed="${X:-$(git checkout -q main)if-asked}" origin HEAD`, `git push -o "${X:-$(git checkout -q main)x}" origin HEAD`, `git push -o "$((a[$(git checkout -q main)0]))" origin HEAD`.
  - K1, на рабочей ветке: `git push -o "${X:=\$(git checkout -q main)}" -o "${X@P}" origin HEAD`, `git push -o "${X:=a[\$(git checkout -q main)0]}" -o "$((X))" origin HEAD`, `git push -o "${a[X]}" origin HEAD`.

  Через `pre-bash.sh` дополнительно D1, D8 и `cd <main> && git push origin HEAD`.
- **AC2 (B3).** Allow; проверки `HEAD`/`@` — в отдельном тестовом репозитории на рабочей ветке, D8 и detached — в репозиториях на `main` и в detached HEAD:
  - `git push -u origin feature/x`;
  - `git push origin HEAD`, `git push -u origin HEAD`, `git push origin @` на рабочей ветке;
  - `git commit -m x && git push -u origin HEAD`, `git add -A && git commit -m x && git push -u origin HEAD`, `git status && git push -u origin HEAD` на рабочей ветке;
  - `git push origin feature/x:feature/x`, `git push --dry-run origin feature/x`;
  - `git push -o "$X" origin feature/x` (литеральный refspec; R1 разрешает квотированное значение опции).

  `git push origin --delete feature/x` остаётся block, как и раньше.
- **AC3.** Смены ожидания allow → block записываются явно:
  - `git push origin "$BRANCH"`, `git push origin $BRANCH`, `git push origin ${BRANCH}`;
  - `git push $REMOTE $BRANCH`, `git push "$REMOTE" feature/x`;
  - `git push origin $(git branch --show-current)`, `git push origin "$(git branch --show-current)"`;
  - `git push -u origin "$BRANCH"`, `git push origin $((1))`;
  - неквотированные значения опций из B1;
  - E1, осознанный fail-closed: `HEAD`/`@` или push без refspec после сегмента вне белого списка, например `npm test && git push -u origin HEAD`, `git fetch && git push origin HEAD`, `git push origin HEAD 2>log.txt`;
  - K1, осознанный fail-closed: любая динамика в команде с `HEAD`/`@` или push без refspec — `git push -o "$X" origin HEAD`, `git push -o "${X:-default}" origin HEAD`, `git commit -m "$MSG" && git push -u origin HEAD`. Обход для агента: отдельный вызов `git push -u origin HEAD` или литеральная ветка `git push -u origin <ветка>`.

  Это allow-регрессия P0 (R3b), меняется осознанно. Тест `P0 push -u HEAD` (`repository-mutation-guard.test.sh` ~806) переносится в тестовый репозиторий на рабочей ветке (B3). Остальные прежние ожидания guard и классификатора не меняются.
- **AC4.** Codex — та же проверка адаптера.
- **AC5.** CI зелёный на всех ОС.

## 4. Вне scope

og-t2m (неявный POST), og-nhm (обёртки), og-4pk (имя IFS при запуске), `gh api graphql -f query="$q"`, `X-HTTP-Method-Override`. Перенаправление обычного push в `main` настройками git (`remote.origin.push`, `push.default=upstream` + `branch.*.merge`) — pending-заявка `tmp:git-config-push-remap` (A6). Носители кода в соседних командах (`git fetch`/`ls-remote --upload-pack`, `git clone -u`, `git archive --exec`) — pending-заявка `tmp:git-transport-exec-options` (D2). Hook репозитория (например, `post-commit`), который переключает ветку внутри разрешённой цепочки, — сохранённое состояние репозитория; pending-заявка `tmp:git-hooks-branch-switch` (E2). Туда же — `gpg.program` из сохранённой конфигурации при `git commit -S` (G2).

**Следующий PR (L1b, Critical):** косвенное исполнение. Текст команды записывается в переменную, и соседнее слово его выполняет: `${X:=\$(…)}` с `${X@P}` или `$((X))`, `n='a[$(…)]'; $((n))`. Так проходит любая мутация: `true "${X:=\$(gh pr merge 1 --squash)}" "${X@P}"`. Pending-заявка `tmp:guard-indirect-expansion-exec`, отдельный план после этого PR (решение оператора: закрываем дыры по рекомендации PM).

## 5. Бюджет

CRITICAL, 6 проверок: Plan Review, QA, ревью кода, affected recheck в тех же сессиях.

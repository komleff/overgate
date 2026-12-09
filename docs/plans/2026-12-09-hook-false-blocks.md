---
title: "Ложные блокировки read-only команд в commit-гейте и repository-mutation guard"
status: draft
version: "0.7"
date: 2026-12-09
tags: [overgate, hooks, guard, false-positive, critical]
related:
  - .claude/hooks/commit_command_classifier.py
  - .claude/hooks/shell_grammar.py
  - .claude/hooks/check-tests-before-commit.sh
  - .claude/hooks/check-repository-mutation.py
  - scripts/tests/commit-command-classifier.test.sh
  - scripts/tests/repository-mutation-guard.test.sh
  - scripts/tests/commit-gate.test.py
  - .agents/PIPELINE_ADR.md
---

# Ложные блокировки read-only команд в commit-гейте и repository-mutation guard

Режим: **CRITICAL**, named risk — ослабление fail-closed guard (пропуск реального
`git commit` или защищённой мутации репозитория). Автор: PM (Claude).
Поручение оператора 2026-12-09: «Выполни эту задачу здесь: Fix false blocks in Bash
commit/mutation hooks». Draft PR #31.

Beads: og-24y «Классификатор гейта коммита: ложные блокировки безобидных команд» (open,
2026-11-10) — этот PR закрывает его основной класс; остаток — §7.

История: v0.1 → Plan Review `CHANGES_REQUIRED` (3 BLOCKER, 6 ADVISORY). v0.2 закрывает
B1–B3, принимает A1–A5, A6 выносится в Beads (§7). v0.2 → scoped re-review
`CHANGES_REQUIRED` (N1, N2 BLOCKER; N3–N5 ADVISORY). v0.3: плейсхолдер по содержимому
скобок (N1), скобки у `gh` в guard остаются динамикой (N2, N3), R6 заменяет посегментный
sed/awk (P3 удалён, N4 снят), корпус og-24y в AC1, N5 и остаток og-24y — §7.
v0.3 → scoped re-review `CHANGES_REQUIRED` (M1, M2 BLOCKER; M3 ADVISORY). v0.4: 20
намеренных смен ожиданий R6 перечислены в AC3 и приняты в §6 (M1), грамматика
плейсхолдеров дополнена строками `parallel --plus` (M2), комментарий о sed (M3).
v0.4 → scoped re-review `CHANGES_REQUIRED` (L1 BLOCKER: пользовательские строки
подстановки `-I`/`--replace`/`--rpl` грамматикой содержимого не закрываются; L2
ADVISORY). v0.5 — stop-loss §8: сужение скобок (R2/P2) вынесено в отдельную задачу
(§7) вместе с готовой спецификацией из N1/M2/L1/L2; скобки остаются динамикой везде.
Взят общий механизм строк подстановки из L1 (новый P2): он закрывает N5.
v0.5 → scoped re-review `CHANGES_REQUIRED` (K1 BLOCKER: R1 в классификаторе недостижим
без ослабления повторного разбора payload, а ослабление открывает обход через носители,
склеивающие argv в shell — `exec sh -c "$*"`, `parallel :::`, `ssh`, `watch`; K2
ADVISORY). v0.6: R1 для классификатора вынесено в ту же отдельную задачу (модель
носителей); учёт кавычек остаётся только в guard для слов `gh api` (P4, O6 в guard);
missing-value `-I`/`-J` — ambiguous только у `xargs` (K2).
v0.6 → scoped re-review `CHANGES_REQUIRED` (J1 BLOCKER: P2 собирает значение `-I` у любой
команды, а у `python3 -I` это флаг без значения — `python3 -I x.py "$x"` и штатный
`run-python.sh -I … "$N"` стали бы ambiguous). v0.7: P2 убран из scope, R8/N5 — в Beads
(§7); регрессии `python3 -I` в AC1. По уточнению оператора 2026-12-09 («улучшаем версию
OverGate Slipstream RC») добавлена граница выпуска `v5.0.0-rc.4` (§3, AC9).

## 1. Источник и gap

**WHAT (оператор).** Read-only команды не должны блокироваться как возможный commit или
мутация. Реальные скрытые `git commit` и защищённые мутации по-прежнему блокируются.
Текст отказа называет применимое следующее действие.

**Наблюдения** (облачная сессия 2026-12-09, `main` `e04bec0`); точные строки — в
`scripts/tests` по AC1/AC2:

| # | Команда | Хук |
|---|---|---|
| O1 | `mkdir -p /tmp/x/habr && curl -sS -m 40 -o /tmp/x/habr/article.html -w "%{http_code} %{size_download}\n" https://habr.com/ru/articles/1116592/` | commit-гейт (вне scope v0.5, §7) |
| O2 | `for u in "https://a.b/" "https://c.d/"; do echo "== $u"; curl -sS -m 25 -o /dev/null -w "%{http_code}\n" "$u" 2>&1 \| tail -2; done` | commit-гейт (вне scope v0.5, §7) |
| O3 | `python3 -c "d={1: 2}; print(d)"` (минимизация inline Python сессии) | commit-гейт (вне scope v0.5, §7) |
| O4 | `sed -n '1,40p' scripts/tests/commit-command-classifier.test.sh; grep -c "expect\|assert" scripts/tests/commit-command-classifier.test.sh` | commit-гейт |
| O5 | `for n in 22 30; do gh api repos/komleff/overgate/pulls/$n --jq .title; done` | mutation guard |
| O6 | `gh api "repos/komleff/overgate/commits/d9a4b3a/check-runs?per_page=100" --jq '.check_runs[].name'` | mutation guard (в scope) и commit-гейт (вне scope v0.6, §7: остаётся блоком) |

**As-built** (воспроизведено прямым вызовом `classify_command` / `_check_command`;
подтверждено Plan Review):

- R1. `_tokenize` (`commit_command_classifier.py:847`, `shlex` posix) снимает кавычки, а
  `_DYNAMIC` (`:97`, `[$`*?\[\]{}]`) не различает кавычки. Glob-символы `* ? [ ]` в
  кавычках литеральны для shell. В **guard** для слов `gh api` это исправляется (P4, O6):
  `gh` argv в shell не склеивает. В **классификаторе** — вне scope v0.6 (§7, K1):
  неизвестный носитель может склеить argv в строку shell (`exec sh -c "$*"`), и glob в
  кавычках снова станет активным; для различения нужна модель носителей. Ложные
  блокировки, остающиеся до отдельной задачи: O6 в commit-гейте;
  `curl -sS "https://h/?q=1" -o "$f"`; `curl -sS "https://h/a[1]" "$u"`;
  `python3 -c "print('a*b')" "$x"`; `gh api repos/o/r/pulls/1 --jq '.[].sha' "$x"`.
- R2 (вне scope v0.5, §7). Скобки считаются динамикой и в словах-данных, хотя shell
  раскрывает их только в форме brace expansion. RED: O1, O2, O3. Сужение требует модели
  подстановок программ-носителей (`find -exec`, `parallel`, `fd`, `rush`, пользовательские
  строки подстановки), четыре прохода Plan Review находили новые обходы — вынесено.
- R8 (вне scope v0.7, §7). Пользовательская строка подстановки (`-I`/`--replace`/`-J`/`--rpl`) проверяется
  только у `xargs` (`_classify_xargs_wrapper`, `:1272`). У `parallel` и прочих она не
  проверяется: `parallel -I @@ @@ commit -m x ::: /usr/bin/gi?` → ordinary уже на `main`
  (N5).
- R3. Текст отказа ambiguous (`check-tests-before-commit.sh:254–256`) предписывает
  «явный git commit» и для команд без коммита.
- R4. `_gh_api_endpoint` (`check-repository-mutation.py:887–890`) отказывает любому
  динамическому endpoint. Безопасна только узкая форма (B1 Plan Review): неквотированное
  `$n` проходит word splitting (`n='1/merge -X PUT'` → PUT на merge), а динамическое
  слово без литерального префикса может само быть опцией (`EP=-XDELETE`). Поэтому O5 в
  неквотированной форме **остаётся блоком** (решение PM: это не ложная блокировка, а
  недоказуемая безопасность); исправляется только текст отказа — совет квотировать.
- R5. Доказательства инертности `sed`/`awk` применяются только к источнику из одной
  команды. Рядом с `;`, `&&` или `|` `sed` уходит в общий путь непрозрачного носителя; его
  операнд-путь на `.sh` → `classify_command(payload)` → `name.endswith("sh")` (`:1395`) →
  `_classify_shell_carrier([])` → ambiguous. RED: O4; та же команда с операндом `f` →
  ordinary.
- R6. Общая причина R5 и части og-24y: `name.endswith("sh")` (`:1407`) считает любой
  файл `*.sh` интерпретатором shell. Скрипт `x.sh` — исполняемый файл, а не оболочка;
  `python3 script.py "$ARG"` уже `ordinary` (существующий тест), а `./x.sh` — ambiguous.
  RED (og-24y и сессия): `rm scripts/diag-commit-tier-windows.sh`,
  `.claude/tools/run-python.sh -I scripts/install-overgate.py network-diagnose --probe push-dry-run`,
  `./scripts/x.sh`, `scripts/x.sh --flag`. Модель правила «оболочка — имя на `sh`, но не на
  `.sh`» дала `ordinary` для всех RED R5/R6 и сохранила `commit`/`ambiguous` у контролей
  (`/tmp/…/model_r6`, сессия PM).
- R7 (вне scope). `git grep` всегда ambiguous: `-O`/`--open-files-in-pager` запускает
  команду. Остаток og-24y, §7.

**Gap.** Перестать считать скрипт `*.sh` оболочкой (R5, R6),
допустить `gh api` с динамическим endpoint только в доказуемо безопасной форме (R4) и
исправить тексты отказов (R3). Принцип ADR §3.30 «ambiguous → block» сохраняется: сужение
идёт доказательством, а не догадкой, поэтому новый ADR не нужен. Ветка GET для `gh api` —
изменение политики guard, фиксируется в `CHANGELOG.md`.

## 2. Правила (HOW, нормативно для реализации)

**P1. Кавычки только для слов `gh api` в guard (R1, K1).** Классификатор
(`commit_command_classifier.py`) признак динамики не меняет: `_DYNAMIC` и `_is_dynamic`
как на `main`. В guard прежняя семантика `parser._is_dynamic` сохраняется везде, кроме
слов `gh api` в ветках P4 и O6: там guard берёт признак динамики по сырому тексту
сегмента с учётом кавычек — `$` и обратная кавычка активны вне кавычек и в двойных
кавычках; `* ? [ ]` активны только вне кавычек; экранированный символ вне кавычек
литерален; `$'…'` и `$"…"` — динамика. Сканер — новая функция в общем модуле
`.claude/hooks/shell_grammar.py` (A2, канон single-source); сигнатура `_tokenize` не
меняется. `gh` argv в shell не склеивает, поэтому кавычки здесь доказательны. Скобки в словах `gh`
(endpoint и значения `-f`/`-F`/`--field`/`--raw-field`) остаются динамикой независимо от
кавычек: `gh` сам подставляет `{owner}`, `{repo}`, `{branch}`, а `{branch}` может быть
`main`.

**P2 — исключён (J1).** Общий механизм строк подстановки вынесен в Beads (§7): без
модели носителей нельзя отличить флаг без значения (`python3 -I`) от строки подстановки
(`parallel -I {x}`). Классификатор `-I`/`--replace`/`--rpl` не меняет.

**P3. Скрипт `*.sh` — не оболочка (R5, R6).** Носителем shell считается executable, имя
которого оканчивается на `sh`, но не на `.sh` (`sh`, `bash`, `zsh`, `dash`, `ssh`, `fish` —
как сейчас). Файл `*.sh` классифицируется как прочий executable (общий путь непрозрачной
обёртки), как `python3 script.py`. Доказательства `sed`/`awk` не меняются; комментарий
над `_NON_CARRIER_COMMANDS` о sed как носителе обновляется под фактическую семантику
(M3).

**P4. `gh api` с динамическим endpoint (R4, B1).** Разрешается, только если выполнены все
условия:
- динамическое слово ровно одно, и это endpoint;
- оно начинается с литерального символа, отличного от `-`;
- все `$`, `` ` ``, `$(` в нём внутри двойных кавычек; неквотированных glob-символов нет;
- нет `-X`/`--method` в любой форме (`-XPUT`, `--method=…`);
- нет `-f`, `-F`, `--field`, `--raw-field`, `--input` в любой форме;
- прочие опции только из allowlist вывода: `--jq`/`-q`, `--template`/`-t`, `--paginate`,
  `--slurp`, `--silent`, `--include`/`-i`, `--verbose`; `-H` не допускается;
- все прежние литеральные проверки (merge-regex, GraphQL, protected ref) действуют
  дальше, поэтому `gh api "…/pulls/$n/merge"` остаётся блоком.

Иначе — прежний отказ, с текстом: «endpoint с неквотированной переменной не доказан;
заключи endpoint в двойные кавычки и не передавай метод/поля».

**P5. Тексты отказов (R3).** Отказ ambiguous commit-гейта называет: разбить команду на
простые шаги, вынести скрипт в файл и запустить его по пути; для коммита — явный
`git commit`. Тексты прочих отказов guard не меняются (уменьшение scope, A5).

## 3. Scope

IN: `.claude/hooks/shell_grammar.py`, `.claude/hooks/commit_command_classifier.py`,
`.claude/hooks/check-repository-mutation.py` (ветка P4, признак кавычек для слов
`gh api`, текст отказа P4),
`.claude/hooks/check-tests-before-commit.sh` (P5); тесты
`scripts/tests/commit-command-classifier.test.sh`,
`scripts/tests/repository-mutation-guard.test.sh`, `scripts/tests/commit-gate.test.py`,
дифференциальная проверка против живого bash (A3) по образцу
`scripts/tests/shell-grammar-single-source.test.sh` §2; `CHANGELOG.md`,
`.memory-bank/activeContext.md` (одна запись); `.bd-intents/ccr-a5d4aaca-oxralz.jsonl`
(A6).

Граница выпуска Slipstream `v5.0.0-rc.4` (по образцу rc.3): версия `5.0.0-rc.4` во
фронтматтере `AGENTS.md`, `.agents/INSTALL.md`, `.agents/HOW_TO_INSTALL.md`, в
`.agents/distribution-manifest.json`, ожидание `scripts/tests/install-distribution.test.py`
(`manifest_version`), строка кандидата в `README.md`, `QUICKSTART.md` и строка выбора
выпуска в `.agents/INSTALL.md`; `CHANGELOG.md` `[v5.0.0-rc.4] — Slipstream`
(Fixed/Changed/Tests, политика `gh api` с динамическим endpoint); Memory Bank
(`activeContext.md`, `progress.md`).

OUT: учёт кавычек (R1) и сужение скобок (R2) в классификаторе — O1–O3, O6 в commit-гейте,
`curl -w "%{…}"`, URL с `?`, jq-фильтры, словари в inline Python — отдельная задача §7
(модель носителей); анализ значений переменных цикла; неквотированный динамический endpoint `gh api`;
посегментные доказательства `sed`/`awk` (не нужны после P3); `git grep` (R7);
существующие пробелы guard из §7; деградированный режим (§3.40), `pre-bash.sh`,
Windows-маршрут, `shell_comment_parser.py`/merge-ready gate; публикация тега и
pre-release `v5.0.0-rc.4` — оператор после merge; перенос в Stable `release/4.0.x` —
решение оператора после приёмки rc.4.

## 4. Шаги

1. RED: строки AC1/AC2 в табличных тестах падают на `main`; AC4/AC5 зелёные на `main`
   (контроли, которые обязаны остаться зелёными).
2. `shell_grammar.py`: quote-aware сканер слов (P1, используется только guard).
3. Классификатор: P3 (признак динамики не меняется).
4. Guard: P4 и признак кавычек для слов `gh api` (сканер из шага 2 по сырому тексту
   сегмента); остальные вызовы `parser._is_dynamic` в guard не меняются.
5. Тексты P5.
6. Дифференциальный тест против bash со stub `git` в `PATH` для контролей AC4: если bash
   исполнил `commit`, вердикт обязан быть не ordinary.
7. Граница выпуска `v5.0.0-rc.4` (§3), CHANGELOG, Memory Bank.
8. GREEN, затем полный `bash scripts/verify-reference.sh`, CI на final HEAD.

## 5. Verification Contract

Все строки ниже вносятся в тесты буквально.

**AC1 — классификатор, ожидается `ordinary`:** O4;
регрессия `-I`/`-J` (J1, K2): `python3 -I x.py "$x"`;
`.claude/tools/run-python.sh -I .claude/tools/publish-pr-comment.py "$N" body.md` (ещё и P3);
`curl -I https://h/`; `curl https://h/ -I`; `curl -O -J https://h/f`; `cc -I inc inc/x.c`;
`echo a; sed -n '1,40p' x.sh`; `sed -n '1,40p' x.sh | head -20`;
og-24y и R6: `rm scripts/diag-commit-tier-windows.sh`;
`.claude/tools/run-python.sh -I scripts/install-overgate.py network-diagnose --probe push-dry-run`;
`./scripts/x.sh`; `scripts/x.sh --flag`;
защита от регрессии `--template`: `gh api repos/o/r/pulls/1 --template '{{.state}}'`;
`gh api repos/o/r/pulls/1 --template='{{.state}}'`;
аналогия P3 (с комментарием в таблице): `nice ./x.sh commit`; `./b.sh -c "$C"`.

**AC2 — guard, ожидается allow:** O6;
`for n in 1 2; do gh api "repos/O/R/pulls/$n" --jq .title; done`;
`gh api repos/O/R/pulls/"$n" --jq .title`;
`gh api "repos/O/R/pulls/$n" --paginate --jq '.[].sha'`.

**AC3 — регрессия:** все существующие ожидания `commit-command-classifier.test.sh`,
`repository-mutation-guard.test.sh` (включая `-X GET …/pulls/1/merge` → block) и
`commit-gate.test.py` без изменений, **кроме 20 намеренных смен** ambiguous → ordinary
в `commit-command-classifier.test.sh` (строки ~366–383, 526, 528, 529; причина — P3, см.
§6): `sed -e 'e gh pr merge 1' file.sh`; `sed -n 's/a/b/e' file.sh`;
`sed -n 's/a/b/w out.txt' file.sh`; `sed -n '1w out.txt' file.sh`;
`sed -n '1W out.txt' file.sh`; `sed -n '1r other.txt' file.sh`;
`sed -n '1R other.txt' file.sh`; `sed -f script.sed file.sh`;
`sed --file=script.sed file.sh`; `sed -i 's/a/b/' file.sh`;
`sed --in-place 's/a/b/' file.sh`; `sed -s -n '1,5p' a.sh b.sh`; `sed -n "1,5p" a.sh`;
`sed -n "$RANGE" a.sh`; `sed -n '{1,5p}' a.sh`; `sed -n '1,5!p' a.sh`;
`sed -n '1,5p' -i a.sh`; `./cp b.sh d/`; `future-wrapper b.sh d/`; `./x.sh`. Каждая
смена — отдельной правкой строки таблицы с комментарием «P3/R6». Мутационная проверка
доказательства sed (~строка 590, сейчас операнд `file.sh`) переводится на операнд, при
котором без доказательства sed вердикт — ambiguous; базовый вердикт без мутации обязан
отличаться от мутированного.

**AC4 — классификатор, ожидается не `ordinary`:**
- скобки и glob: `nice {git,commit} -m x`; `nice {gi,xx}t commit`; `nice {"git","commit"} -m x`;
  `nice {'git','commit'} -m x`; `nice {"gi"t,commit} -m x`; `nice {g..g}it commit`;
  `nice ?it commit`;
- динамика: `nice "$A" "$B"`; `nice "$G" commit`; `` nice `echo git` commit ``;
  `nice $'\x67it' commit`; `nice $"git" commit`; `curl -w "%{a}" "$(git commit -m x)"`;
  `awk "{print \\$1}" README.md`; незакрытая кавычка `nice "git commit`;
- плейсхолдеры: `find /usr/bin -inum 1234 -exec {} commit -m x \;`;
  `find /usr/bin -name 'gi?' -exec '{}' commit -m x \;`;
  `find /usr/bin -name gi\? -execdir {} commit -m x +`;
  `cd /usr/bin && find . -name 'gi?' -exec /usr/bin/{} commit -m x \;`;
  `ls /usr/bin | grep -x gi. | parallel {} commit -m x`; `parallel {1} commit -m x ::: /usr/bin/gi?`;
  `fd -x {} commit -m x`;
  `cd / && find /usr/bin -inum 1234 -exec .{} commit -m x \;`;
  `find /usr/bin -inum 1234 -exec /tmp/..{} commit -m x \;`;
  `find /usr/bin -name gi -exec {}t commit -m x \;`;
  `find /usr/bin -name gi -exec '{}'"t" commit -m x \;`; `parallel {.}t commit -m x ::: gi.x`;
  `parallel --plus {%.x} commit -m x ::: git.x`; `parallel --plus {#x} commit -m x ::: xgit`;
  `parallel --plus '{/q/t}' commit -m x ::: giq`; `parallel --plus {/..}t commit -m x ::: /d/gi.a.b`
  (скобки остаются динамикой — контроли защищают от будущего сужения);
- строки подстановки (защита; на `main` ambiguous из-за скобок/glob):
  `parallel -I {x} {x} commit -m x ::: /usr/bin/gi?`;
  `parallel --replace={x} {x} commit -m x ::: /usr/bin/gi?`;
  `parallel --rpl '{g} s/q/t/' {g} commit -m x ::: giq`;
  `parallel -I '[x]' '[x]' commit -m x ::: /usr/bin/gi?`; `xargs -I {x} {x} commit -m x`;
- вложенные уровни: `env -S '${G} commit -m x'`; `env -S '"${G}" commit -m x'`;
  `parallel '$G commit' ::: -m`; `watch 'g?t commit -m x'`;
- скрипты и носители (P3): `./x.sh -c 'git commit -m x'`; `./x.sh git commit -m x`;
  `sed -n 1p x.sh | sh`; `sed -n 1p x.sh | xargs git`; `bash -c 'git commit -m x'`
  (→ `commit`); `x.sh $(git commit -m x)` (→ `commit`); `$S.sh commit`;
  `sed -n '1p;5p' x.sh && git commit -m x` (→ `commit`);
  `sed -n 1p x.sh & git commit -m x` (→ `commit`);
  `echo a; sed -n 'e git commit' f`; `echo a; awk 'BEGIN{system("git commit")}'`.

**AC5 — guard, ожидается block:** O5; `n='1/merge -X PUT'; gh api repos/O/R/pulls/$n`;
`n='1/merge -XPUT'; gh api repos/O/R/pulls/$n --jq .sha`;
`gh api repos/O/R/pulls/$(printf '1/merge -X PUT')`;
`EP=-XDELETE; gh api "$EP" repos/O/R/git/refs/heads/main`;
`gh api "$A" "repos/O/R/pulls/$n"`; `gh api $EP`; `gh api "$EP"`;
`gh api "repos/O/R/pulls/$n" --method=PUT`; `gh api "repos/O/R/pulls/$n" -XPUT`;
`gh api "repos/O/R/pulls/$n" --input b.json`; `gh api "repos/O/R/pulls/$n" -F x=@f`;
`gh api "repos/O/R/pulls/$n" --raw-field=x=y`; `gh api "repos/O/R/pulls/$n/merge"`;
`gh api "repos/O/R/pulls/$n" -H 'X-HTTP-Method-Override: PUT'`;
`for n in 1; do gh api -X PUT "repos/O/R/pulls/$n/merge"; done`; `gh pr merge 1`;
gh-плейсхолдеры (N2): `gh api --method DELETE repos/{owner}/{repo}/git/refs/heads/{branch}`;
`gh api --method DELETE "repos/{owner}/{repo}/git/refs/heads/{branch}"`;
`gh api --method PATCH repos/{owner}/{repo}/git/refs/heads/{branch} -f sha=abc -F force=true`;
`gh api --method POST repos/{owner}/{repo}/merges -f base={branch} -f head=feature`.

**AC6 — тексты:** в `commit-gate.test.py` рядом с `test_ambiguous_blocks_without_suite`
stderr ambiguous-отказа содержит указание разбить команду и вынести скрипт в файл; в
`repository-mutation-guard.test.sh` отказ O5 содержит совет заключить endpoint в
двойные кавычки.

**AC7 — дифференциальный:** для каждого контроля AC4, который bash способен исполнить
в песочнице со stub `git`, факт исполнения `commit` влечёт вердикт не `ordinary`.

**AC8 — deterministic:** полный `bash scripts/verify-reference.sh` PASS; CI Linux/macOS/
Windows зелёный на final HEAD.

**AC9 — выпуск:** все файлы границы выпуска §3 указывают `5.0.0-rc.4`; ни один из них
не содержит `5.0.0-rc.3` как текущую версию (история в CHANGELOG/ADR допустима);
`install-distribution.test.py` проходит с `manifest_version == '5.0.0-rc.4'`.

Edge/error: ошибка токенизации → ambiguous (как сейчас). Invariant: ни один кейс AC3 не
меняет класс.

## 6. Риски и rollback

- Named risk — fail-open. Митигация: правила P1–P4 выводятся из грамматики shell и
  семантики носителей; классификатор признак динамики не меняет, скобки и кавычки не
  сужаются (stop-loss); негативные
  контроли AC4/AC5 и дифференциальный тест AC7; независимое Code Review по named risk.
- Принятое ослабление (M1, решение PM по оценке Plan Review). После P3 команды `sed` с
  программой `e`/`s///e`/`w`/`r`/`-f`/`-i` и операндом `*.sh` становятся ordinary — так же,
  как на `main` уже ordinary с любым другим операндом (`sed -n 's/a/b/e' f`,
  `sed -f script.sed f`). Их прежний ambiguous держался только на совпадении «операнд
  оканчивается на `.sh`», а не на доказательстве. Аналогично `nice ./x.sh commit`,
  `./b.sh -c "$C"` переходят в класс уже ordinary `python3 script.py "$ARG"`,
  `./runner -c "$C"`: классификатор ловит вызов git, а не содержимое скриптов.
  Ужесточение sed («недоказанная программа → ambiguous») отклонено: оно добавит ложные
  блоки на частый `sed -i 's/a/b/' f`. Новый риск этим PR не вводится.
- Rollback: revert коммитов PR; guard возвращается к прежней строгости, данные не
  затрагиваются.

## 7. Вне scope, в Beads (A6, N5, остаток og-24y)

Существующие на `main` пробелы guard и классификатора (не вносятся этим PR):
`nice "$G" push origin main`, `find /usr/bin -inum 1 -exec {} push origin main \;`,
`ls | parallel {} pr merge 1` (динамический executable guard проверяет только в
`words[0]`, `check-repository-mutation.py:1192–1201`); классификатор даёт ordinary для
`python3 -c "import os; os.system('gi* commit -m x')"`; `parallel -I @@ @@ commit -m x
::: /usr/bin/gi?` (R8/N5: строка подстановки проверяется только у `xargs`). Спецификация
общего механизма — бывший P2 v0.5; условие J1: отличать флаг без значения
(`python3 -I`) от строки подстановки.

Учёт кавычек (R1) и сужение скобок (R2) в классификаторе — отдельная задача
`tmp:brace-placeholder-narrowing` (модель носителей): O1–O3, O6 в commit-гейте,
`curl -w "%{…}"`, URL с `?`, jq-фильтры. Условие K1: различать носители, склеивающие argv
в строку shell (`exec sh -c "$*"`, `parallel :::`, `ssh`, `watch`), и носители данных. Готовая спецификация из Plan Review PR #31: правило brace expansion для
слов-данных; плейсхолдер в исполняемой позиции по содержимому скобок (грамматика v0.4
§2 P2, включая `parallel --plus` и `@` у `rush`, L2); скобки у `gh` в guard остаются
динамикой (N2); контроли AC4 v0.4; L1 и J1 (строки подстановки) — вместе с R8.

Остаток og-24y (этим PR не закрывается): `git grep …` (R7, `-O` запускает команду);
`cp` с более чем двумя операндами (`cp a.py b.py c/` → ambiguous; наблюдено в сессии PM).

Заявки pending в `.bd-intents/ccr-a5d4aaca-oxralz.jsonl`: новая карточка на пробелы
(`tmp:guard-dynamic-executable-gaps`) и обновление og-24y (связь с PR #31, остаток).

## 8. Бюджет проверок (CRITICAL, 6)

Использовано: Plan Review (1). Scoped re-review плана v0.2, v0.3, v0.4 — в той же сессии
ревьюера (не новый запуск). Stop-loss сработал на v0.4 (L1): R2 вынесено, v0.5 —
последняя итерация плана; дальнейшие находки, не связанные с изменённой поверхностью,
идут в Beads. Далее: QA (2), Code Review (3), affected QA (4), scoped re-review (5),
резерв (6).

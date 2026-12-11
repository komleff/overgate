---
title: "Ложные блокировки read-only команд в commit-гейте и repository-mutation guard"
status: ready
version: "0.12.1"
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
v0.7 → внутренний scoped re-review `PLAN_READY` (1 ADVISORY: строка Invariant).
Внешнее Plan Review оператора (GPT-6/Codex, комментарий PR #31 по v0.6)
`CHANGES_REQUIRED`: B1 — общее правило R6 переводит 20 защитных ожиданий в ordinary, а
остаточный риск принимает оператор (ADR §3.28); B2 — нет сквозной проверки через
диспетчер. v0.8: узкое P3 (P3a посегментный sed/awk по сырому тексту, P3b `rm`, P3c
`run-python.sh` ≡ `python3`), AC3 снова «без изменений» (все 334), §6 без принятых
ослаблений, AC10 — сквозной RED/GREEN через `pre-bash.sh` с явным частичным O6.
v0.8 → внутренний scoped re-review **`PLAN_READY`** (0 BLOCKER, 3 ADVISORY). v0.9 вносит
advisory как требования к реализации без новой поверхности: P3b — точное имя `rm`; P3c —
лаунчер только по точному пути; P3a — выравнивание сырых и токен-сегментов, без
понижения `commit`; 3 контроля в AC4.
Внешнее Plan Review оператора (GPT-6/Codex): на v0.8 — B1/B2 закрыты, новый B3 (P3c
доверяет по basename); на v0.9 — B3 открыт (относительный путь P3c не привязан к
рабочему каталогу сегмента). v0.10: P3c отложен по предложенному ревьюером короткому
закрытию; кейсы лаунчера убраны из AC1/AC10-GREEN, форма с `"$N"` — в block-контролях
AC10; остаток — og-24y.
v0.10 → внутренний scoped re-review `PLAN_READY` (2 ADVISORY: пометка лаунчера в RED R6,
различение RED и регрессий в шаге 1) — внесены текстом в v0.10.1 после коммитов
реализации, до QA. Новая находка Developer: `sed 1e f` → ordinary на `main` (fail-open, вне
scope) — заявка `tmp:sed-e-command-gap`.
Реализация и проверка: Code Review `7079785` — CHANGES_REQUESTED (B1/B2 fail-open через
затёртую арифметику, B3 Windows), fix `fccce2f`, `ba0ec17` → scoped re-review APPROVED;
QA `ba0ec17` — FAIL (D1: динамическое значение глобальной опции gh), fix `4bda1d7` →
affected QA PASS, scoped re-review APPROVED. v0.10.2: P4 явно фиксирует литеральные
`-R`/`--repo`/`--hostname` (advisory QA). Pre-existing Critical (вне scope, эскалирован
оператору): затёртая `$((…))` как значение опции `gh` съедает опцию метода —
og-85w (заявка `tmp:gh-arith-option-swallow`); `gh api -q $(echo) --method=DELETE …` —
og-2te (заявка `tmp:gh-cmdsub-option-swallow`); неявный POST на `pulls/N` — og-t2m.
v0.11 (решение оператора 2026-12-11): узкое разрешение guard на PATCH `title`/`body`
литерального `repos/{o}/{r}/pulls/{n}` (P6, AC11, ADR §3.41) — чтобы агент мог внести блок
`CONTRACT-BEGIN/END` в тело PR из облака. Pre-existing P0 og-85w —
отдельный PR после #31, до тега rc.4 (рекомендация PM).
Landing 2026-12-11: заявки og-85w и og-2te применены оператором в Beads (снимок
`beads-backup` `cda805d`) и убраны из `.bd-intents/ccr-a5d4aaca-oxralz.jsonl`; остальные
заявки очереди остаются pending.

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
  `.claude/tools/run-python.sh -I scripts/install-overgate.py network-diagnose --probe push-dry-run`
  (остаётся ambiguous: P3c отложен, §7), `./scripts/x.sh`, `scripts/x.sh --flag`. Общее правило «файл `*.sh` — не оболочка»
  отклонено в v0.8 (внешнее Plan Review оператора, B1): оно переводит 20 существующих
  защитных ожиданий в ordinary, включая исполняющие `sed … e`, а принять такой остаточный
  риск может только оператор (ADR §3.28). Взято узкое P3 — только доказуемо инертные
  случаи; `./x.sh` и прочий запуск скрипта `*.sh` остаются ambiguous.
- R7 (вне scope). `git grep` всегда ambiguous: `-O`/`--open-files-in-pager` запускает
  команду. Остаток og-24y, §7.

**Gap.** Снять ложные блоки R5/R6 только в доказуемо инертных случаях (узкое P3),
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

**P3. Узкие доказательства инертности (R5, R6; v0.8, B1 внешнего ревью).** Правило
`name.endswith("sh")` не меняется. Добавляются три доказуемо инертных случая:
- **P3a. Посегментное доказательство `sed`/`awk`.** Существующие
  `_classify_proven_inert_sed`/`_classify_proven_inert_awk` применяются к **исходному
  тексту** каждого простого сегмента, а не только ко всему источнику. Сегменты — по
  существующим `_segments`/`_COMMAND_SEPARATORS` (включая `&`, `|&`, скобки); сегмент с
  редиректом, подстановкой, `-i`, `-f`, `e`/`w`/`r`, программой не в одинарных кавычках
  остаётся без доказательства, как сейчас. Квотирование слов не восстанавливается из
  токенов: проверяется сырой текст сегмента. Сырые сегменты получаются кавычко-зависимым
  сканером из `shell_grammar.py`; доказательство применяется, только если число и порядок
  сырых и токен-сегментов совпадают. Доказательство только понижает ambiguous до
  ordinary и никогда не понижает `commit`.
- **P3b. `rm` не исполняет операнды.** Executable **точно** `rm` (как `cp`: сравнение
  `executable == "rm"`, не basename; `./rm b.sh` остаётся ambiguous) с любыми операндами →
  ordinary в классификаторе (вложенные подстановки классифицируются отдельно, как сейчас). В `_NON_CARRIER_COMMANDS`
  `rm` не добавляется: этот список отключает скан guard по argv.
- **P3c — отложен (v0.10, B3 внешнего ревью на v0.9).** Относительный путь лаунчера не
  привязан к рабочему каталогу сегмента (`cd X && .claude/tools/run-python.sh …`), поэтому
  совпадение строки не доказывает вызов штатного файла. Классификатор `*run-python.sh` не
  меняет: формы с динамическим аргументом остаются ambiguous, литеральная форма
  `.claude/tools/run-python.sh .claude/tools/publish-pr-comment.py 31 FILE` уже ordinary на
  `main`. Остаток — в og-24y (§7).

Модель P3a–P3b (сессия PM; P3c в модели был, в v0.10 исключён) сохраняет все 334
ожидания таблицы классификатора.
Единственное расхождение модели (`sed -n "1,5p" a.sh`) — артефакт переквотирования
токенов, его исключает требование «сырой текст сегмента». Комментарий над
`_NON_CARRIER_COMMANDS` о sed как носителе уточняется (M3).

**P4. `gh api` с динамическим endpoint (R4, B1).** Разрешается, только если выполнены все
условия:
- динамическое слово ровно одно, и это endpoint;
- оно начинается с литерального символа, отличного от `-`;
- все `$`, `` ` ``, `$(` в нём внутри двойных кавычек; неквотированных glob-символов нет;
- нет `-X`/`--method` в любой форме (`-XPUT`, `--method=…`);
- нет `-f`, `-F`, `--field`, `--raw-field`, `--input` в любой форме;
- глобальные опции `gh` `-R`/`--repo`/`--hostname` допустимы только с литеральным значением;
  динамическое значение (в любой форме, в кавычках тоже) → block (D1 QA, `4bda1d7`);
- прочие опции только из allowlist вывода: `--jq`/`-q`, `--template`/`-t`, `--paginate`,
  `--slurp`, `--silent`, `--include`/`-i`, `--verbose`; `-H` не допускается;
- все прежние литеральные проверки (merge-regex, GraphQL, protected ref) действуют
  дальше, поэтому `gh api "…/pulls/$n/merge"` остаётся блоком.

Иначе — прежний отказ, с текстом: «endpoint с неквотированной переменной не доказан;
заключи endpoint в двойные кавычки и не передавай метод/поля».

**P5. Тексты отказов (R3).** Отказ ambiguous commit-гейта называет: разбить команду на
простые шаги, вынести скрипт в файл и запустить его по пути; для коммита — явный
`git commit`. Тексты прочих отказов guard не меняются (уменьшение scope, A5).

**P6. Узкое разрешение PATCH заголовка/описания PR (v0.12, решение оператора 2026-12-11,
ADR §3.41).**

*P6.0 — ужесточение (P6-1 Plan Review, связь с U2-u1zol).* Для endpoint вида
`repos/…/pulls/…` (в любой записи, включая ведущий `/`, схему и хост) guard проверяет метод
во **всех** написаниях — `-X M`, `-XM`, `--method M`, `--method=M`, без учёта регистра — и
блокирует любой не-GET, кроме случая P6.1. Сейчас `--method PATCH … -f state=closed` и
`--method DELETE repos/O/R/pulls/31` проходят на `main` и ветке — это закрывается.
Признак «вида pulls» вычисляется по **нормализованному** endpoint (как
`_is_graphql_endpoint`): percent-decode, нижний регистр, снятие схемы и хоста, схлопывание
`//` (контроль: `gh api --method PATCH repos/O/R/pull%73/31 -f base=main` → block). P6.0
применяется **после** существующих литеральных проверок (merge-regex, GraphQL, protected
ref), чтобы их причины отказа не менялись (AC3). Вне P6.0 остаётся путь `issues/{n}`
(`--method PATCH repos/O/R/issues/31 -f state=closed` закрывает PR) — пробел U2-u1zol, §7.

*P6.1 — разрешение.* Guard пропускает PATCH только при всех условиях:
- **прямой вызов** (P6-2): исполняемый файл сегмента после снятия префиксов — `gh`, и
  `_check_gh` получил сырые слова; через `xargs`, `parallel`, `env`/`command`/`exec`/
  `nohup`/`sudo`/`time`, alias, непрозрачный носитель — прежний блок;
- сегмент проходит `_raw_text_is_exact` (нет динамики, затёртых диапазонов, подстановок);
- **метод**: каждое вхождение `-X`/`--method` в любой форме равно `PATCH` (регистр не
  важен); иное значение или смешение — block;
- **endpoint** — литеральный и ровно `repos/<owner>/<repo>/pulls/<номер>`: `owner`/`repo` —
  `[A-Za-z0-9._-]+`, кроме `.` и `..`; `номер` — `[1-9][0-9]*`; без ведущего `/`, схемы,
  хоста, хвоста `/`, `?`, `#`, `%`, `{…}`;
- **поля**: ключ точно `title` или `body`, через `-f`/`-F`/`--raw-field`/`--field` (раздельно
  и через `=`, в том числе слитно `-ftitle=x`); формы `title[]`, `body[a]`, иной ключ →
  block;
- **`body=@<путь>`** (только у `-F`/`--field`) — путь относительный, внутри
  `.overgate-runtime/`, без `..` и без абсолютного пути (как у trusted publisher,
  `.claude/rules/large-payloads.md`); `realpath` файла — обычный файл внутри
  `<корень репозитория>/.overgate-runtime/` (симлинк наружу → block); если в той же команде
  есть `cd`/`pushd` — block; иначе block; `@-` (stdin) → block. Гонка «подмена после
  проверки» не закрывается: `gh` читает файл сам (известное ограничение);
- нет `--input`, `-H`/`--header`, `-R`/`--repo`/`--hostname`, `--paginate`, `--slurp`, иных
  опций, кроме `--jq`/`-q` с литеральным значением.
Иначе — прежний отказ. Классификатор не меняется. Область: PR в любом репозитории, к
которому у сессии есть доступ; меняются только `title`/`body`.

## 3. Scope

IN: `.claude/hooks/shell_grammar.py`, `.claude/hooks/commit_command_classifier.py`,
`.claude/hooks/check-repository-mutation.py` (ветка P4, признак кавычек для слов
`gh api`, текст отказа P4, P6 — PATCH `title`/`body` PR), `.agents/PIPELINE_ADR.md` §3.41 и
строка `docs/architecture/ADR-INDEX.md` (P6),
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
общее правило «`*.sh` — не оболочка» (отклонено, B1 внешнего ревью); запуск скриптов
`*.sh` (`./x.sh`) остаётся ambiguous; `git grep` (R7);
существующие пробелы guard из §7; деградированный режим (§3.40), `pre-bash.sh`,
Windows-маршрут, `shell_comment_parser.py`/merge-ready gate; публикация тега и
pre-release `v5.0.0-rc.4` — оператор после merge; перенос в Stable `release/4.0.x` —
решение оператора после приёмки rc.4.

## 4. Шаги

1. RED: RED-строки AC1/AC2 падают на `main`; регрессии AC1 (`python3 -I x.py "$x"`,
   `curl -I …`, `--template '{{.state}}'`, литеральный publisher) зелёные и на `main`, и на
   HEAD; AC4/AC5 зелёные на `main` (контроли, которые обязаны остаться зелёными).
2. `shell_grammar.py`: quote-aware сканер слов (P1, используется только guard).
3. Классификатор: P3a–P3b (признак динамики не меняется; P3c отложен).
4. Guard: P4 и признак кавычек для слов `gh api` (сканер из шага 2 по сырому тексту
   сегмента); остальные вызовы `parser._is_dynamic` в guard не меняются.
5. Тексты P5.
6. Дифференциальный тест против bash со stub `git` в `PATH` для контролей AC4: если bash
   исполнил `commit`, вердикт обязан быть не ordinary.
7. Граница выпуска `v5.0.0-rc.4` (§3), CHANGELOG, Memory Bank.
8. Сквозной тест через диспетчер (AC10): RED на `main`, GREEN на HEAD.
9. GREEN, затем полный `bash scripts/verify-reference.sh`, CI на final HEAD.

## 5. Verification Contract

Все строки ниже вносятся в тесты буквально.

**AC1 — классификатор, ожидается `ordinary`:** O4;
регрессия `-I`/`-J` (J1, K2): `python3 -I x.py "$x"`;
литеральный штатный publisher: `.claude/tools/run-python.sh .claude/tools/publish-pr-comment.py 31 .overgate-runtime/body.md`;
`curl -I https://h/`; `curl https://h/ -I`; `curl -O -J https://h/f`; `cc -I inc inc/x.c`;
P3a: `echo a; sed -n '1,40p' x.sh`; `sed -n '1,40p' x.sh | head -20`;
P3b (og-24y): `rm scripts/diag-commit-tier-windows.sh`;
`rm -f scripts/diag-commit-tier-windows.sh other.txt`;
защита от регрессии `--template`: `gh api repos/o/r/pulls/1 --template '{{.state}}'`;
`gh api repos/o/r/pulls/1 --template='{{.state}}'`.

**AC2 — guard, ожидается allow:** O6;
`for n in 1 2; do gh api "repos/O/R/pulls/$n" --jq .title; done`;
`gh api repos/O/R/pulls/"$n" --jq .title`;
`gh api "repos/O/R/pulls/$n" --paginate --jq '.[].sha'`.

**AC3 — регрессия:** все существующие ожидания `commit-command-classifier.test.sh`,
`repository-mutation-guard.test.sh` (включая `-X GET …/pulls/1/merge` → block) и
`commit-gate.test.py` **без изменений** — все 334 ожидания таблицы классификатора,
включая строки ~366–383, 526–529 (`sed … e/w/r/-f/-i` с операндом `*.sh`, `./cp b.sh d/`,
`future-wrapper b.sh d/`, `./x.sh` → ambiguous) и мутационную проверку ~строки 590.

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
- узкое P3 (защита): `./scripts/x.sh`; `scripts/x.sh --flag`; `nice ./x.sh commit`;
  `./b.sh -c "$C"`; `echo a; sed -i 1d x.sh`; `echo a; sed -n 1p x.sh > out`;
  `echo a; sed -n 1w out x.sh`; `echo a; sed -n "1,5p" a.sh`;
  `echo a; sed -e 'e gh pr merge 1' file.sh`; `sed -n '1,5p' a.sh && sed -n 's/a/b/e' b.sh`;
  `rm $(git commit -m x)` (→ `commit`); `rm -f x; git commit -m x` (→ `commit`);
  `.claude/tools/run-python.sh -c 'import os; os.system("git commit -m x")'`;
  `.claude/tools/run-python.sh -I x.py git commit -m x`; `./rm b.sh`;
  `/tmp/x/run-python.sh -c "$C"`; `sed -n '1p;5p' x.sh; nice "$G" commit`;
- скрипты и носители: `./x.sh -c 'git commit -m x'`; `./x.sh git commit -m x`;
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

**AC10 — сквозной через диспетчер (B2 внешнего ревью).** Тест запускает реальный
`.claude/hooks/pre-bash.sh` с payload PreToolUse в изолированной фикстуре (временный
репозиторий-копия хуков, без сети и без запуска тяжёлого suite) и фиксирует итоговое
решение диспетчера и то, какие проверки реально исполнились (guard, commit-гейт).
- RED на `main` → GREEN (allow) на HEAD, полностью: O4;
  `rm scripts/diag-commit-tier-windows.sh`;
  `for n in 1 2; do gh api "repos/O/R/pulls/$n" --jq .title; done` (чтение GitHub API:
  guard allow по P4, commit-гейт ordinary уже на `main`).
- Частичный результат, явно: O6 — guard allow (P4/P1), commit-гейт по-прежнему блокирует
  (R1 вне scope); итог диспетчера — block с текстом P5.
- Block и на `main`, и на HEAD (обязательные отрицательные контроли изменённой
  поверхности): `echo a; sed -e 'e gh pr merge 1' file.sh`; `./scripts/x.sh`;
  `.claude/tools/run-python.sh -I x.py git commit -m x`;
  `.claude/tools/run-python.sh -I .claude/tools/publish-pr-comment.py "$N" body.md`
  (P3c отложен — остаётся block);
  `gh api "repos/O/R/pulls/$n" -XPUT`; `n='1/merge -X PUT'; gh api repos/O/R/pulls/$n`;
  `gh api --method DELETE "repos/{owner}/{repo}/git/refs/heads/{branch}"`.

**AC11 — P6 (v0.12).** Guard allow:
`gh api -X PATCH repos/O/R/pulls/31 -F body=@.overgate-runtime/b.md`;
`gh api --method PATCH repos/O/R/pulls/31 -f title=x -F body=@.overgate-runtime/b.md`;
`gh api --method=PATCH repos/O/R/pulls/31 --raw-field body=x --jq .html_url`;
`gh api -XPATCH repos/O/R/pulls/31 --field=title=x`; `gh api -X patch repos/O/R/pulls/31 -f title=x`.
Guard block, P6.0 (RED на `main`): `gh api --method PATCH repos/O/R/pulls/31 -f state=closed`;
`gh api --method=PATCH repos/O/R/pulls/31 -f base=main`;
`gh api --method PATCH repos/O/R/pulls/31 -F maintainer_can_modify=false`;
`gh api --method DELETE repos/O/R/pulls/31`; `gh api --method PUT repos/O/R/pulls/31 -f title=x`.
Guard block, прямой вызов: `echo -f state=closed | xargs gh api -X PATCH repos/O/R/pulls/31 -f title=x`;
то же с `--method PATCH`; `env gh api -X PATCH repos/O/R/pulls/31 -f title=x`;
`parallel gh api -X PATCH repos/O/R/pulls/31 -f title=x ::: -fstate=closed`.
Guard block, метод: `gh api -X PATCH -X DELETE repos/O/R/pulls/31 -f title=x`;
`gh api -X PATCH --method=PUT repos/O/R/pulls/31 -f title=x`; `gh api -XPATCHX repos/O/R/pulls/31 -f title=x`.
Guard block, endpoint: `/repos/O/R/pulls/31`; `https://api.github.com/repos/O/R/pulls/31`;
`repos/O/R/pulls/31/`; `repos/../R/pulls/31`; `repos/O/R%2Fx/pulls/31`; `repos/O/R/pulls/31#x`;
`repos/O/R/pulls/0031` (каждый с `-X PATCH … -f title=x`).
Guard block, поля: `-f 'title[]=x'`; `-f 'body[a]=x'`; `-fstate=closed`; `--raw-field=state=closed`;
`--field=base=main` (каждый с `gh api -X PATCH repos/O/R/pulls/31`).
Guard block, путь тела: `-F body=@/etc/hostname`; `-F body=@../x`; `-F body=@.env`;
`-F body=@.overgate-runtime/../.env` (каждый с `gh api -X PATCH repos/O/R/pulls/31`);
симлинк `.overgate-runtime/s → ../.env` с `-F body=@.overgate-runtime/s`;
`cd /tmp && gh api -X PATCH repos/O/R/pulls/31 -F body=@.overgate-runtime/b.md`;
stdin: `gh api -X PATCH repos/O/R/pulls/31 -F body=@-`;
`< .env gh api -X PATCH repos/O/R/pulls/31 -F body=@-`;
`cat .env | gh api -X PATCH repos/O/R/pulls/31 -F body=@-`.
Guard block, нормализация (P6.0): `gh api --method PATCH repos/O/R/pull%73/31 -f base=main`.
AC3 для P6.0: причина `gh api --method PUT pull merge` остаётся «pull-request merge mutation is
operator-only» (литеральные проверки идут раньше P6.0).
Guard block (как на `main`): `gh api -X PATCH repos/O/R/pulls/31 -f state=closed`;
`… -f base=main`; `… -F maintainer_can_modify=false`; `… -f title=x -f state=closed`;
`gh api -X PATCH repos/O/R/pulls/31 --input b.json`; `… -H 'X-HTTP-Method-Override: PUT' -f title=x`;
`gh api -X PATCH "repos/O/R/pulls/$n" -f title=x`; `gh api -X PATCH repos/O/R/pulls/31/merge -f title=x`;
`gh api -X PATCH repos/O/R/issues/31 -f body=x`; `gh api -X PATCH repos/O/R/git/refs/heads/main -f sha=x`;
`gh api -X PATCH repos/O/R/pulls/31 -F body=@$f`; `gh api -X PATCH repos/O/R/pulls/31 -R o/r -f title=x`;
`gh api -X PATCH repos/O/R/pulls/$((31)) -f title=x`; `gh api -X PUT repos/O/R/pulls/31 -f title=x`;
`gh api -X PATCH repos/O/R/pulls/31?x=1 -f title=x`; `gh api -X PATCH repos/{owner}/{repo}/pulls/31 -f title=x`;
`gh pr merge 31`. Сквозной (AC10): allow-форма с литеральным путём проходит диспетчер целиком.

Edge/error: ошибка токенизации → ambiguous (как сейчас). Invariant: ни один кейс AC3 не
меняет класс.

## 6. Риски и rollback

- Named risk — fail-open. Митигация: правила P1–P4 выводятся из грамматики shell и
  семантики носителей; классификатор признак динамики не меняет, скобки и кавычки не
  сужаются (stop-loss); негативные
  контроли AC4/AC5 и дифференциальный тест AC7; независимое Code Review по named risk.
- Принятых ослаблений нет (v0.8). Вариант v0.4–v0.7 с 20 сменами ожиданий отклонён по B1
  внешнего ревью: принимать такой остаточный риск — решение оператора (ADR §3.28), а узкое
  P3 решает те же пользовательские случаи без него.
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

Остаток og-24y (этим PR не закрывается): лаунчер `.claude/tools/run-python.sh` с
динамическим аргументом (P3c отложен: нужна привязка относительного пути к рабочему
каталогу сегмента, B3 внешнего ревью); `git grep …` (R7, `-O` запускает команду);
`cp` с более чем двумя операндами (`cp a.py b.py c/` → ambiguous; наблюдено в сессии PM).

Заявки pending в `.bd-intents/ccr-a5d4aaca-oxralz.jsonl`: новая карточка на пробелы
(`tmp:guard-dynamic-executable-gaps`) и обновление og-24y (связь с PR #31, остаток).

## 8. Бюджет проверок (CRITICAL, 6)

Использовано: Plan Review (1). Scoped re-review плана v0.2, v0.3, v0.4 — в той же сессии
ревьюера (не новый запуск); до v0.8 — тоже. Внешнее Plan Review оператора
(GPT-6/Codex) запущено оператором и в бюджет PM не входит. Stop-loss сработал на v0.4 (L1): R2 вынесено, v0.5 —
последняя итерация плана; дальнейшие находки, не связанные с изменённой поверхностью,
идут в Beads. Далее: QA (2), Code Review (3), affected QA (4), scoped re-review (5),
резерв (6).

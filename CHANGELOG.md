# Changelog

Все значимые изменения OverGate документируются в этом файле.
Формат — [Keep a Changelog](https://keepachangelog.com/ru/1.1.0/); версия = версия спецификации пайплайна с SemVer-суффиксом.

## [Unreleased]

Защита репозитория: подстановка разрезала или сдвигала argv `gh`/`git`
(план `docs/plans/2026-12-11-guard-dynamic-argv.md`, og-2te; арифметика в значении
опции — og-85w, вошла в rc.4).

### Security

- Закрыто косвенное исполнение через повторное вычисление значения (og-pzl; план
  `docs/plans/2026-12-12-guard-indirect-expansion.md`): `true "${X:=\$(gh pr merge 1)}" "${X@P}"`,
  `n='a[$(gh pr merge 1)]'; echo $((n))`, `[[ n -eq 0 ]]`, `let n`, `${s:n}`, `${!X}`,
  `PS4='$(…)'; set -x`, `printf -v 'a[$(…)]' x`, `RANDOM='a[$(…)]'` и прочие формы.
  Guard и классификатор commit-гейта проверяют места повторного вычисления (`@P`/`@E`,
  косвенная ссылка, арифметика, имя-аргумент встроенной с индексом, `-i`-переменные) и
  происхождение значения по таблице присваиваний команды: безопасна только переменная со
  строчной буквой, которой команда присваивает лишь целый литерал или арифметику. Отказ guard —
  `re-evaluating expansion of unproven value cannot prove safety` с подсказкой
  `[ "$n" -gt 0 ]` или `awk`; классификатор — ambiguous.
  Fix-раунд (план v0.5.3): подстановка и дочерний `bash -c`/`eval` проверяются с
  присваиваниями внешней команды, сканер sink ведёт полное состояние кавычек, отказ
  токенизатора при признаках повторного вычисления — block, учтены `for n; do`,
  `${n:=…}` у `-i`, склейка `$((…))`, `[[ ]]` целиком, `time read`; `BASH_ENV`/`ENV`
  в любой форме присваивания — отказ, как `PS4`. `$#`, `$?`, `${#name}` в арифметике — allow.
  Fix-раунд 2 (план v0.5.4): интерпретатор (`bash`/`sh`/… в любой позиции после обёрток,
  `source`, `<(…)`, `coproc`, `script -c`, `env -S`) при непроверенном присваивании или
  присваивании `PS4`/`BASH_ENV`/… в той же команде — отказ; payload `-c` не в одинарных
  кавычках с признаками повторного вычисления — отказ; корректный разбор опций `-O X`,
  `--rcfile X`, `--`, `-ec`; код интерпретатора со stdin (here-string, here-doc, конвейер)
  проверяется как `-c`; `for`/`select` с `PS4`/`RANDOM`/`OPTIND` — отказ; при отказе
  токенизатора — отказ по `$`, обратной кавычке, `[` и ключевым словам; `n=${#arr[@]}` — allow.
  Fix-раунд 3 (план v0.5.5): `export n=$_`, `$REPLY`, `$BASH_REMATCH`, `$1` и прочие
  переменные, которые ставит сам bash, в правиле A — непроверенное значение; `rbash` —
  интерпретатор. План v0.5.6: `$PWD`/`$OLDPWD` в начале значения доверены
  (`export PYTHONPATH=$PWD && bash …` — allow), после префикса — нет. План v0.5.7: в `+=`
  `$PWD` не доверен; ссылка на переменную, которой команда присвоила не целое
  (`p=$PWD; n=1$p`), в правиле A — непроверенное значение. План v0.5.8: происхождение
  verified/pwd/unproven — `A=foo; B=$A/x bash …`, `ROOT=$PWD; OUT=$ROOT/out bash …`,
  `export A=1; B=$A bash …` снова allow; `p=$PWD; q=$p; n=1$q` — отказ. План v0.5.9:
  `PWD=1; cd …; n=1$PWD`, `p=~+; n=1$p` — отказ (`cd` переприсваивает PWD/OLDPWD).
  План v0.5.10: тильда стека каталогов (`p=~0; n=1$p`, `n=x~1`) — тоже pwd-ссылка.
  План v0.5.11: неявные ссылки без `$` берут происхождение источника — `~`/`~/…` (HOME),
  `cd` (PWD ← HOME/OLDPWD/CDPATH, OLDPWD ← PWD), DIRSTACK; `HOME=$PWD; p=~; n=1$p` — отказ.
- Закрыт fail-open защиты репозитория (og-2te): подстановка разрезала argv `gh`/`git`,
  и merge PR, удаление `main` и push в `main` проходили все хуки
  (`gh api …/heads/main $(echo) -X DELETE`, `gh api -q $(echo .) --method=DELETE "…/$B"`,
  `git push -o $(echo 1 origin) HEAD:main`). Подстановки, арифметика и раскрытия параметров
  теперь одно слово-маркер с видом и контекстом кавычек (второе чтение отрицательной
  арифметики и правило `IFS` из og-85w сохранены), а argv `gh api` обязан быть доказуемо
  статическим; отказ — `dynamic gh api argument cannot prove safety`.
- Закрыты обходы через переменную в argv `gh api` (`E=-XDELETE; gh api …/heads/main $E`,
  `"$@"`, `$'…'`, brace и glob), через `eval` (в том числе `eval --`, `builtin eval`,
  `command eval`, вложенный `eval`, собранная строка `eval "$cmd"`), через `bash -c "$cmd"`
  и динамическое имя команды, через `xargs`/`parallel`, которые дописывают argv `gh api`,
  и через неквотированную переменную в argv `git push` (`X="1 origin"; git push -o $X HEAD:main`).
  Оператор в кавычках среди аргументов `eval` (`eval 'true' ';' 'gh pr merge 1'`) —
  fail-closed. Прежний скан литералов носителя кода видит исходный текст подстановки
  (`python3 -c "…os.system('$(echo gh pr merge 1)')"` по-прежнему блок).
- Закрыт push в защищённую ветку через значение, известное только при запуске (og-9t5,
  og-nk1; план `docs/plans/2026-12-12-guard-push-dynamic-branch.md`): `X="HEAD:main";
  git push origin $X`, `b=main; git push origin "$b"`, `git push origin HEAD:{main,x}`,
  `git push origin HEAD` и `@` на ветке `main`, `heads/main`, `--receive-pack`/`--exec`.
  Позиционный аргумент `git push` с динамикой и неквотированная динамика в любом слове —
  отказ `dynamic git push refspec cannot prove protected branch safety` с подсказкой
  `git push -u origin HEAD`. `HEAD`/`@` и push без refspec проверяются по текущей ветке
  только в полностью литеральной команде, где push — единственный `git push`, а соседи —
  литеральные `git add`/`git commit`/`git status`; detached HEAD — отказ.
  Перенаправление и его цель не считаются refspec (`git push origin 2>&1` на `main` —
  push без refspec), при `--repo` проверяется и разбор, где первый позиционный аргумент —
  repository; шаблонный (`'refs/heads/*:refs/heads/*'`) и matching (`:`) refspec — отказ,
  как `--all`; `git symbolic-ref refs/heads/<ветка> refs/heads/main` — отказ, как `update-ref`.
  Именованный дескриптор (`git push origin {fd}>/dev/null`) снимается, как цифровой;
  `head`/`Head` — не `HEAD`: такой refspec и `git symbolic-ref head …` на защищённую
  ветку — отказ.
- Перенаправление в любом месте простой команды больше не прячет мутацию (og-7zb):
  guard снимает оператор, его цель и дескриптор до разбора команды, как bash
  (`git >/dev/null push origin HEAD:main`, `git 2>&1 push origin main`,
  `gh pr >/dev/null merge 5` — блок). Оператор в кавычках остаётся аргументом; если
  кавычки в сегменте с `git`/`gh` не доказуемы, — отказ.
  Here-string `<<<` в любом написании (`git <<<x push`, `git 0<<< x push`,
  `gh pr <<<x merge 5`) больше не принимается за незакрытый here-doc.

### Changed (allow → block)

- Арифметика по значению из подстановки или неявного присваивания (по плану og-pzl AC3):
  `n=$(wc -l <f); echo $((n+1))`, `count=$(grep -c x f); [[ $count -gt 0 ]]`,
  `$(( $(wc -l <f)+1 ))`, любое `@P`. Классификатор: `echo "$(( COUNT + 1 ))"` (заглавное
  имя) — ambiguous. Обход: `[ "$n" -gt 0 ]` или `awk`. План v0.5.4: непроверенное
  присваивание вместе с запуском интерпретатора — `ver=$(bash --version)`,
  `n=$(cat f); bash x.sh`, `sh -c` с непроверенной переменной.
- `gh api` с неквотированной динамикой любого вида: `-q $((1)) -X GET …`, `--jq $F`,
  `-q .head.sha $((0))`; с динамическим заголовком или ключом поля: `-H "$h"`,
  `graphql -F "$k=$v"`. Квотированные формы (`--jq "$F"`, `-f q="… $(date)"`,
  `-F owner="$O"`) и endpoint в двойных кавычках без метода остаются allow.
- `gh api` с арифметикой в endpoint (`"repos/o/r/pulls/$((n+1))"`): арифметика отключает
  доказательство GET по сырым словам.
- `gh api repos/O/R/issues/$((n)) --jq .title` (было allow по og-85w AC4 в rc.4): по плану
  P0 AC3 (Q4: неквотированная арифметика в argv gh api); обход — отдельный вызов с
  литеральным номером.
- `git push origin $((1))`: второе (отрицательное) чтение арифметики даёт опцию — block,
  как и в rc.4.
- Динамика в аргументах `eval`: `eval "$(ssh-agent -s)"`, `eval "$(direnv export bash)"`.
- Динамический payload оболочки: `bash -c "$cmd"`.
- Динамическое имя команды: `$cmd`, `"$PY" x.py`, `"$t"` в цикле.
- `git push` в ветку из переменной или подстановки (по плану push AC3):
  `git push origin "$BRANCH"`, `$BRANCH`, `${BRANCH}`, `git push $REMOTE $BRANCH`,
  `git push "$REMOTE" feature/x`, `git push origin $(git branch --show-current)` и
  в кавычках, `git push -u origin "$BRANCH"`, `git push origin $((1))`, неквотированные
  значения опций (`-o $X`). `HEAD`/`@` или push без refspec рядом с другой командой
  (`npm test && git push -u origin HEAD`, `git fetch && git push origin HEAD`,
  `git push origin HEAD 2>log.txt`) или с любой динамикой в команде
  (`git push -o "$X" origin HEAD`, `git commit -m "$MSG" && git push -u origin HEAD`).
  Обход: отдельный вызов `git push -u origin HEAD` или литеральная ветка.
- `gh api` под `xargs`/`parallel` — безусловно.

### Tests

- Формы fail-open guard (AC1, AC6) — блок с проверкой причины, обязательные allow (AC2),
  тела подстановок и смены ожиданий allow → block (AC3); F1, S1, G4 — ещё и через
  `pre-bash.sh`; регрессия Code Review (скан носителя кода, оператор в кавычках у `eval`).

## [v5.0.0-rc.4] — Slipstream

Ложные блокировки read-only команд в гейте коммита и защите репозитория
(план `docs/plans/2026-12-09-hook-false-blocks.md`). Принцип «ambiguous → block»
(ADR §3.30) сохраняется: сужение идёт доказательством, а не догадкой.

### Security

- og-85w (P0, план `docs/plans/2026-12-11-og-85w-arith-option-swallow.md`): защита
  репозитория больше не пропускает защищённую мутацию, когда арифметика `$((…))` стоит
  значением опции `gh`/`git` (`gh api --template $((1)) --method PUT "…/pulls/$n"`,
  `gh api --hostname $((1)) -XDELETE …/refs/heads/main`, `gh pr -R $((1)) merge`,
  `git push -o $((1)) origin main`). Guard на месте арифметики видит одно слово, как bash,
  и проверяет оба знака результата (`$((-4))` — опция). Команда `gh`/`git` с арифметикой и
  `IFS` блокируется: число слов результата не доказуемо.

### Fixed

- Чтение скрипта через `sed`/`awk` рядом с `;`, `&&` или `|` (например,
  `sed -n '1,40p' x.sh; grep -c … x.sh`) больше не блокируется: узкие доказательства
  инертности применяются к сырому тексту каждого простого сегмента и только понижают
  ambiguous до ordinary.
- `rm` с операндом `*.sh` больше не считается запуском оболочки (точное имя `rm`;
  `./rm` по-прежнему под общим путём).
- Защита репозитория учитывает кавычки у слов прямого `gh api`: `?`, `[ ]` и `*` в
  кавычках литеральны (`gh api "…/check-runs?per_page=100" --jq '.check_runs[].name'`).

### Changed

- Политика `gh api` с динамическим endpoint: допускается только доказанный GET —
  единственное динамическое слово это endpoint, начинается с литерала, все `$` и
  обратные кавычки внутри двойных кавычек, нет неквотированных glob-символов, нет метода
  (`-X`/`--method`), полей (`-f`/`-F`/`--field`/`--raw-field`), `--input` и `-H`, прочие
  опции только вывода (`--jq`, `--template`, `--paginate`, `--slurp`, `--silent`,
  `--include`, `--verbose`). Литеральные проверки merge/GraphQL/защищённой ветки действуют
  дальше. Неквотированный endpoint (`…/pulls/$n`) остаётся блоком; отказ советует
  заключить endpoint в двойные кавычки и не передавать метод/поля.
- Отказ ambiguous гейта коммита называет следующее действие: разбить команду на простые
  шаги или вынести скрипт в файл и запустить его интерпретатором по пути; для коммита —
  явный `git commit`.

### Tests

- Отрицательные контроли классификатора (68 команд, общий файл
  `scripts/tests/fixtures/commit-classifier-negative-controls.tsv`) и блоки `gh api` с
  динамическим endpoint; все прежние ожидания без изменений.
- Шаги полного набора: `classifier-live-bash` — контроли против живого bash со стендовым
  git; `pre-bash-false-blocks` — сквозной путь через диспетчер `pre-bash.sh`.
- og-85w: 52 кейса guard — арифметика в значении опции, отрицательный результат в
  репозитории на `main`, `IFS`, read-only формы с арифметикой без ложного блока.

### Известные ограничения

- Учёт кавычек и сужение скобок в классификаторе, лаунчер `.claude/tools/run-python.sh` с
  динамическим аргументом, `git grep`, `cp` с тремя и более операндами — отдельные задачи
  (план §7, og-24y).
- Перенаправление посреди argv (`gh pr >/dev/null merge 5`, og-7zb) и refspec `HEAD` при
  push с ветки `main` (og-nk1), динамическое имя `gh` с динамическим endpoint (og-9zg) защита
  репозитория пока не распознаёт — открытые задачи P0.

## [v5.0.0-rc.3] — Slipstream

Перенос срочного исправления Stable [v4.0.1](https://github.com/komleff/overgate/releases/tag/v4.0.1)
в линию Slipstream (ADR §3.40). Хуки `v5.0.0-rc.1`/`rc.2` совпадали с `v4.0.0` и содержали тот же баг.
С `v4.0.1` обновляться только на `v5.0.0-rc.3` и новее: на `rc.1`/`rc.2` исправление теряется.

### Fixed

- Если быстрая проверка диспетчера `.claude/hooks/pre-bash.sh` не укладывается в предел
  (например, iCloud выгрузил файлы хуков — флаг `dataless`), агент больше не заперт: простые
  команды чтения и диагностики из короткого списка проходят с предупреждением; git, gh, коммит и
  всё, что может их запустить, по-прежнему блокируются. Сообщение называет вероятную причину и
  iCloud на macOS, без ложной подсказки `checkout -- .claude/hooks`.
- Гейт тестов перед коммитом при истечении предела классификации пропускает только статичную
  команду по вердикту диспетчера.

### Tests

- Живые сценарии деградированного режима — шаг полного набора `pre-bash-degraded`; в commit
  tier — корпус вердиктов триажа.

### Docs

- ADR §3.40; `.agents/HOW_TO_USE.md` — раздел «Bash заблокирован: проверка не уложилась».

## [v5.0.0-rc.2] — Slipstream

- Проект с активированным managed Beads может обновить поставку в рабочей ветке.
  До коммита установщик восстанавливает прежнюю версию и сохраняет задачи,
  которые зарегистрированный publisher опубликовал после обновления.

## [v5.0.0-rc.1] — Slipstream

- Краткий вход в Delivery First и общий контекст задачи для Developer, QA и Reviewer.
- Памятки PM и SV по самосверке и выбору проверок для документальных PR.
- Финализатор связывает review с base, HEAD и контрактом PR и перепроверяет все три поля
  перед выдачей результата. Ревью можно переиспользовать при совпадении отпечатка содержания.
- Установщик поставляет общий helper для Docker Desktop. Проект сам подключает его к своему
  `.agents/project/verify.sh` и сохраняет собственные команды и локальные настройки.
- На macOS перед запуском и после остановки Docker Desktop проверяются локальный сокет и процессы.
  Если CLI сообщает `stopped`, а движок ещё отвечает, helper сохраняет существующий журнал владения.
- Для проектов с managed Beads подтверждение берётся из опубликованного снимка. При установке
  с `--no-beads` финализатор может проверить открытую GitHub Issue того же проекта.

## [v4.0.0]

OverGate 4.0.0 Delivery First объединяет роли и проверки Delivery First,
управляемую поставку с сохранением файлов проекта и откатом, managed Beads с
опциональной установкой без Beads и квалификацию Windows Git Bash route.

### Обычный вход в Git для Beads

Изменения PR #20 входят в базу `769ddc42`.

#### Fixed
- Beads синхронизирует и публикует задачи с обычным входом пользователя в Git: если обычный
  `git push` работает, `bd-sync-export/restore`, `bd-read`, `bd-wt`, managed publisher,
  activation, upgrade и installer проходят без ручной `git config --local credential.helper`
  и repo-local identity (osxkeychain Apple Git, `gh auth setup-git`, Git Credential Manager).

#### Changed
- Только сетевые вызовы (`ls-remote`/`fetch`/`push`) и `commit-tree` снимка получают перенос
  `credential.*`, `user.name`, `user.email` из пользовательского config (system, global,
  встроенный Apple Git, `include`/`includeIf`) через приватный временный файл; прочие
  Git-вызовы остаются в полной изоляции, origin — только repo-local (ADR §3.39).
- Preflight publisher/activation проверяет effective identity и helper для каждого HTTPS push
  URL по правилам git; без входа — прежний отказ `HTTPS authentication unavailable`.

#### Added
- Диагностика без значений: `bash scripts/lib/bd-env.sh --diagnose [ls-remote|push-dry-run]`
  (также mjs и `install-overgate.py network-diagnose`).

#### Known limitations (residual)
- Не переносятся `http.*` (proxy, CA, `sslBackend=schannel`), global `url.<ssh>.insteadOf`,
  `core.sshCommand`, `author.*`/`committer.*`, обязательный `commit.gpgSign`; если обычный
  push зависит от них, маршрут падает с подсказкой, называющей ключи (без значений).

### Защита репозитория и гейт коммита на Windows

Проверяемый источник изменений — PR #19, `b307e7f051f29466b887ba4c75286115625cc50c`.

#### Security
- Guard репозитория блокирует git-alias при явном `--git-dir`/`GIT_DIR`/`GIT_COMMON_DIR`,
  который git не открывает: раньше lookup отвечал «нет alias» и команда проходила (`og-5l6`).
- На Windows guard ищет alias через Git Bash той же установки Git for Windows, что исполняет
  команды агента (`.claude/hooks/git_bash_route.py`): MSYS-пути (`/d/...`) в `-C`, `--git-dir`,
  `GIT_CONFIG_GLOBAL`, `HOME`, `XDG_CONFIG_HOME`, `include.path`, `GIT_CONFIG_KEY_n` видны так же,
  как при реальном запуске. **Поддерживается только Git Bash из Git for Windows**: WSL, Cygwin,
  отдельный MSYS2 или bash другой установки дают блок (ADR §3.38).
- Окружение команды не управляет процессом Git Bash на этом маршруте: bash получает только
  allowlist системных переменных, а окружение команды доходит до git отдельно (`env -i`);
  `BASH_ENV`, `SHELLOPTS`/`PS4`, `BASH_FUNC_*`, `OSTYPE` больше не могут скрыть alias.
- Guard видит опасный git-alias за `env` с неидентификаторным присваиванием (`env 'A%B=1' git
  ship`, `env 'BASH_FUNC_x%%=…'`, после `--`, с `-i`/`-u`/`-S`) и за `GIT_CONFIG=<файл> git ship`:
  раньше `env` принимал такое слово за команду, а `GIT_CONFIG` прятал alias от lookup, хотя
  `git ship` его находит. Пустое или динамическое имя присваивания `env` — блок (`og-5sm`,
  ADR §3.38 п.6). Существовало до rc.5.2, на любой ОС.

#### Changed
- Commit tier гейта коммита — ядро из 12 шагов; publisher, with-timeout, gate/merge-gate,
  finalize, bd и complexity-наборы идут в полном `bash scripts/verify-reference.sh` и CI.
  Каждый шаг печатает своё время, commit tier — сумму (ADR §3.38, `og-1lg` п.1).

#### Added
- CI-джоба `windows-commit-tier`: Git Bash, Python 3.14 без UTF-8 override, временный каталог
  на `D:` с кириллицей и пробелом; commit tier и все вынесенные из него шаги.

#### Fixed
- Тесты на Windows: Git Bash вместо WSL-заглушки, UTF-8 вывод, обёртки вместо symlink,
  заглушка `gh.exe` для нативного Python, PATH фикстур с git/jq, пути с апострофом (`og-0pu`).
- `publish-pr-comment.py` и guard читают вывод git строгим UTF-8: на Windows репозиторий с
  кириллицей и пробелом в пути больше не ломает publisher и не даёт ложного блока guard;
  невалидный UTF-8 — отказ/блок, как прежде.

#### Known limitations
- Windows: поддерживается только Git Bash из Git for Windows (WSL, Cygwin, отдельный MSYS2 —
  блок guard). Shim-установки git (Scoop, Chocolatey), стоящие в PATH раньше Git for Windows,
  тоже дают блок (fail-closed): решающий признак — `git.exe` и bash из одной установки.
- Windows: апостроф в пути проекта или TEMP (`C:\Users\O'Brien\…`) — MSYS не преобразует такой
  argv-путь для нативных программ, часть скриптов получит `/d/...` (`og-gcf`). Guard не ослаблен.
- Windows: сигналы и группы процессов `with-timeout.sh` автоматическим тестом не покрыты
  (POSIX-секции теста там явно пропускаются).

## [v4.0.0-rc.5.1] — 2026-11-09 (og-bo6)

Hotfix точки входа оператора (PR #18, merge `b04b21c`), опубликованный как prerelease.
`manifest.version` оставался `4.0.0-rc.5`, версию различал `source_sha`.

### Fixed
- `.agents/HOW_TO_USE.md` снова начинается со шпаргалки оператора: копируемые промпты всех
  ролей, частые команды, решение о merge. Промпты пропали в rc.1 (`3766036`, PR #7).
- Агент Claude снова может коммитить в overgate: гейт коммита вызывает
  `verify-reference.sh --commit-tier` (без длинных installer/Beads наборов); полный набор —
  `/verify` и обязательный CI (ADR §3.37, `og-cfx`).

### Added
- Generic `.agents/GD_ROLE.md` — роль проекта для гейм-дизайна; ставится в каждый проект,
  использование необязательно; проектный GD при upgrade не перезаписывается (ADR §3.36).
- `check-reference` GUIDE-001/GUIDE-002: промпт каждой роли в шпаргалке и Beads anchor.
- QUICKSTART и шаблон `AGENTS.md` ведут к шпаргалке и объясняют скрытую папку `.agents`.

### Upgrade
- Проект с изменённым managed `AGENT_ROLES.md` или `HOW_TO_USE.md` получит штатный managed
  conflict; разрешается в target PR.

## [v4.0.0-rc.5] — 2026-11-05

Prerelease (merge commit `9addb79`, PR #17); Stable/Latest остаётся v3.9.0.

### Added
- Managed Beads v1: typed queue, registered trusted-main publisher, non-force
  `beads-backup` publication и peer read-back на qualified native `bd` 1.2.2.
- Fresh install PR ставит полный managed closure без Beads DB/task write. После merge
  отдельный `bd-activate.sh` создаёт реальную задачу, подтверждает claim и peer state.
- Legacy `legacy-v0` preservation packet, fence всех известных old-writer clones и
  отдельный принятый `--switch-managed`; pending не переносится автоматически.
- Восстановление из подкаталога проверенного checkout через одну shell-safe команду
  `cd` к root, включая пробелы, кириллицу, скобки и апостроф.

### Changed
- `--no-beads` и upgrade прежнего `beads:false` сохраняют `none`; неизвестное
  local/remote/pending состояние останавливает upgrade до записи.
- Reader, wrappers и правила установки различают managed и legacy route.

## [v4.0.0-rc.4.1] — consumer bootstrap hotfix, 2026-11-04

Prerelease; fresh-clone legacy restore требует подтверждённый project prefix и
сохраняет существующее task состояние. `bd init` при staged index останавливается;
Windows Git Bash restore читает frozen snapshot по SHA.

## [v4.0.0-rc.4] — WI-1, 2026-11-04

Prerelease; WI-2 og-7sr перенесён в rc.5 по решению оператора 2026-11-03.
Stable/Latest не меняется.

### Added
- QUICKSTART для неспециалиста; helpers Memory Bank (шесть файлов), bd1.2.2 bootstrap и
  усиление/readback GitHub main protection с явными исходами2/3/4/5/6.
- --mode auto/bypass и --no-beads; component payload/closure, tracker defer открытого issue
  только в no-beads. Explicit Claude CLI startup документирует effective mode boundary.

### Changed
- Settings source auto без U2 deny; known rc.1–rc.3 canonical fingerprints обновляют точные
  установки, custom permissions/mode сохраняются. Codex пустой deny артефакт снимается.
- Install-state format2 без абсолютных путей, legacy upgrade и all-or-nothing rollback сохранены.
- ADR3.33 фиксирует установку, authorisation protection и trusted upstream финализацию WI-1.


### Fixed
- Bootstrap og-159 генерируется независимо от тела: actual scriptSHA можно включить в FINAL,
  а проверенный bodySHA передаётся runtime из отдельного attestation без самоссылочного цикла.
- **RV-F1 (og-159):** collation вызывающей среды больше не смешивает русские имена колонок
  triage: byte locale назначается только parser awk; окружение остальных инструментов сохраняется.
- **og-159:** автоматические проверки `/finalize-pr` и публикация выполняются единым
  managed `finalize-gate.sh` для Claude Code и Codex. `--check` не публикует; `--publish`
  использует private snapshot тела и сохраняет его точные bytes. Trusted code берётся из
  дерева скрипта, данные — из текущего checkout; отказ инструмента останавливает гейт.
- Добавлен детерминированный bootstrap-извлекатель из frozen rc.3 для финализации самого
  og-159. Ручные проверки PM и operator-only merge сохранены; guards не меняются.

## [v4.0.0-rc.3] — побайтное соответствие установленного проекта, 2026-10-24

Prerelease; stable `v3.9.0` остаётся Latest. Контракт — `docs/plans/2026-10-24-v4.0.0-rc.3.md`.
Изменён только установщик `scripts/install-overgate.py`; payload guards, dispatcher, bd-обёртки
и skills не менялись.

### Fixed
- **`.codex/hooks.json` больше не получает `"permissions": {"deny": []}`.** Merge settings создаёт
  `permissions` и его поля только если они есть в source; project-owned ключи сохраняются.
- **Upgrade с rc.1/rc.2 без overrides побайтно (байты и mode) равен source** во всех managed- и
  settings-файлах: settings больше не пересортировываются (`sort_keys`), если merge ничего не меняет.
- **`.gitignore` больше не переводится в LF и не получает второй фрагмент.** Блок фрагмента
  ищется построчно без учёта EOL; найденный целый блок оставляет файл побайтно неизменным.
- Повторный `plan` сразу после `apply` — все operations с `before == after`, без conflicts.

### Changed
- Правило записи settings: результат merge по смыслу (строго по типам: `true` ≠ `1`) равен
  source → байты source; иначе равен файлу проекта → файл не меняется; иначе JSON в порядке
  ключей проекта, новые ключи в конце, `indent=2`, без `sort_keys`, UTF-8 без `\u`, финальный LF.
- `.gitignore` fresh (нет файла или 0 байт) = ровно байты фрагмента; в rc.2 было `\n\n` + фрагмент.
- Фрагмента нет → байты проекта сохраняются, недостающий перевод строки в конце добавляется,
  затем пустая строка и фрагмент в EOL файла (CRLF, если все строки CRLF, иначе LF).
- Несколько целых блоков фрагмента сводятся к первому; прочие байты не меняются.
- **Новый conflict upgrade:** заголовок `# OverGate personal state (managed fragment)` вне целого
  блока → `conflict: managed .gitignore fragment modified; resolve in target PR`, без записи.
  В rc.2 к такому файлу дописывался второй фрагмент. Разрешение — в target PR, затем новый план.
- Legacy-строка `.codex/` (v3.9) удаляется ровно с её EOL; прочие байты сохраняются.
- Формат плана, журнала rollback и `install-state.json`, порядок operations и conflict-политика
  для managed-файлов не изменены.

### Limits and migration
- Побайтное соответствие после upgrade заявлено только для точных установок rc.1 и rc.2: merge
  переносит из source только hooks и `deny`. Для upgrade v3.9 → rc.3 оно не заявляется.
- Проект с project overrides settings получает только необходимые изменения: без пересортировки,
  а без добавленных данных — без записи.
- Windows не хранит POSIX execute bit: fixtures сверяют mode только на POSIX, байты — везде.

## [v4.0.0-rc.2] — перенос исправлений пайплайна после rc.1, 2026-10-23

Prerelease; stable `v3.9.0` остаётся Latest. Источники: U2 `4a7354ea766854cca3fa1cbb2d15f1044522ff55`
(#862, #859) и установленный rc.1-проект U2 Lab `5586b43356841b8e0b0156dc129bf31e5a436224` (#30),
в обезличенном виде; file-level provenance — `docs/baselines/2026-10-01-delivery-first-provenance.json`.

### Changed
- **`scripts/bd-wt.sh` фильтрует подкоманды в любом окружении, включая основной checkout.**
  Проходит только allowlist `ready show list search blocked children create q update close reopen
  dep comment comments note label`; прочие подкоманды, пустая подкоманда и неизвестный глобальный
  флаг → код 2 до запуска bd. Раньше в основном checkout обёртка была полным pass-through.
- **`--global` больше не разрешённый глобальный флаг обёртки** — отказ кодом 2 в любой позиции.
  Также отклоняются `-C`/`--directory`, `--ignore-schema-skew`, `--repo`, флаги чтения локального
  файла (`--body-file` и скрытый в `--help` алиас `--description-file` у `create`/`update`,
  `--design-file`, `--reason-file`, `--file`, `--graph`, `-f`, `--metadata @файл`) и непустые
  `BEADS_DIR`/`BEADS_DB`; `--db` по-прежнему запрещён. Длинный текст — `--stdin`/`--description`.
- Предписания запуска `scripts/bd-*.sh` в docs, rules, сообщениях скриптов и finalize — `bash scripts/...`:
  прямой запуск файла без аргументов гейт коммита блокирует (задокументированное поведение гейта).
- Тексты recovery-ограничений нейтральны к версии: `DECLARED_LIMIT` rc.1 и отложенный `og-7sr`
  действуют и в rc.2.

### Added
- `bd_env_resolve_main_db` в `scripts/lib/bd-env.sh`: основная база по `dolt_mode` из
  `.beads/metadata.json` — `embedded` → `.beads/embeddeddolt` без сервера, `server` → `.beads/dolt`
  и живой dolt-сервер; отсутствующий/неизвестный режим, нечитаемый metadata, нет каталога базы или
  исправного Python — fail-closed с путём и причиной. Python — через `.claude/tools/run-python.sh`.
  Прежние функции `bd-env.sh` сохранены.
- Лексический страж bash 3.2 `scripts/tests/shell-nonascii-expansion.test.py`: `$имя` вплотную к
  не-ASCII в shell-поверхности и `command` хуков; опоры перечисления против пустого зелёного прогона.
- Тесты обёртки на заглушке bd: embedded/server, fail-closed metadata, allowlist и запрещённые
  флаги в обеих формах вызова, вызов launcher проекта. Шаг Git Bash в `windows-native` CI.
- Upgrade-фикстура из точной установки `v4.0.0-rc.1`: чистый upgrade, адресный conflict по каждому
  изменённому проектом `bd-wt.sh`/`bd-env.sh`, побайтный rollback.

### Documentation
- Порядок доступа к Beads по окружениям из U2 ADR-0042: основной checkout, локальная
  worktree через `bd-wt.sh`, облако через снимок и pending-заявки `.bd-intents/` (PR #8).
- Чтение exact-SHA снимка и публикация PR через авторизованный GitHub-коннектор без
  обязательного login Git CLI; конечное ожидание и сверка результата после timeout записи.
- Исправлен blanket-запрет worktree-мутаций: обёртка пишет в основную базу.
- Указана фактическая граница поставки: applier не включён; подключение trusted tooling,
  lifecycle очереди, частичные сбои и обновление preserved project rules описаны явно.
- Класс локального окружения (обёртка, allowlist, embedded/server, ограничение блокировки
  embedded Dolt) — `.claude/rules/beads.md`, `HOW_TO_USE.md`, `INSTALL.md`, `PIPELINE_ADR` §3.7.

### Limits and migration
- Preserve-файлы `AGENTS.md` и `.claude/rules/beads.md` upgrade не обновляет: правила `bash scripts/...`
  и класса локального окружения перенести в них вручную по diff reference-файлов между тегами.
- Проект с изменёнными managed `scripts/bd-wt.sh`/`scripts/lib/bd-env.sh` получает conflict по
  каждому файлу; override разрешается в target PR, тихой перезаписи нет.
- Allow-правила settings для обёрток не поставляются: managed `allow` уже содержит `Bash(*)`, а
  allowlist обёртки — защитный слой, не граница безопасности. Applier/engine Beads не поставляется.
- Штатной команды bd 1.2.x для восстановления `dolt_mode` не найдено: при отказе — к оператору.

## [v4.0.0-rc.1] — candidate refresh, 2026-10-03

### Changed
- Delivery First: FAST/PRODUCT/CRITICAL, budget 2/5/6, Plan Review до реализации, независимая QA,
  один scoped Code Review, affected rechecks и одна финализация после landing.
- Mandatory four-aspect/second/external/Copilot/dual-finalize routes superseded в active instructions;
  historical ADR сохранены. Product authority задаётся проектом, fallback — оператор.
- Reference `/verify` исполняет реальный единый suite; project verification template отделён.

### Added
- Шесть delivery owners и пять generic skills с conditional triggers, без обязательной designer-роли.
- Claude dispatcher с mutation, commit и readiness guards; Codex adapter сохраняет единственный
  source U2 repository guard, без commit/readiness hook entries. Source parser/policy/timeout/publisher closure.
- Explicit inventory, frozen-source plan/apply, preserved overrides, pre-write backup и byte-restoring rollback.
- Read-only `verify-reference` CI job, structural negatives, static positive/non-trigger scenarios,
  behavioural runtime tests и fresh/v3.9 upgrade/rollback fixtures.
- File-level provenance из frozen U2 `c450fa7b0d90fecf970f9931011255ea836da258`.

- Portable Claude Bash dispatcher из U2 #829: одна managed запись, root по расположению файла,
  последовательные guards, сужение реального project test budget; macOS Bash 3.2 interpolation fix.
- Нативный read-only Windows CI для dispatcher и installed fresh/previous-RC/v3.9/rollback.

### Limits and migration
- [INSTALL.md](.agents/INSTALL.md) — единственный RC installation/upgrade/rollback путь.
- Stable Dreadnought и прежние beta/v3.9 refs не меняются; RC release остаётся prerelease/not Latest.
- Claude сессия для полного dispatcher запускается из checkout root; subdirectory/package
  монорепо работает в recovery режиме. Только одна unquoted absolute `cd`, путь из
  латиницы/цифр/`_ : / . -`. Пробелы/кириллица/скобки/кавычки требуют новой сессии в root;
  расширение recovery и косметические внутренние U2 prefixes отложены в `og-7sr`.
- Вне любого Git-репозитория Claude Bash hook блокирует кодом 2, но выводит заглушку
  `cd <корень репозитория>`. Это принятый оператором `DECLARED_LIMIT` rc.1 для совместимости
  с U2; ожидаемый путь — новая сессия из root. Literal hint вне Git отложен в `og-7sr`.
  Для собственного subdirectory напечатанная literal absolute recovery остаётся обязательной.
- Source installer требует чистый Git checkout с exact SHA; release ZIP без `.git` не подходит.
- Windows/live runtime activation не подтверждаются static fixtures; окончательное platform evidence — в PR.
- Local hooks не защищают remote writes; ручные accepted-risk checks и shared-account trust limit сохранены.
- U2 Almanac/domain content исключён. Полная лицензия на U2 этим переносом не заявляется.

## [v3.9.0-beta.1] — 2026-06-16

**Первый публичный beta-релиз.** OverGate — переносимый AI-пайплайн разработки для solo-оператора, управляющего флотом ИИ-агентов (PM-оркестрация, разделение ролей, hard-гейты перед merge, кросс-модельное adversarial-ревью). Релиз рассчитан на ранних адаптеров, которые устанавливают пайплайн в свои проекты через [`.agents/INSTALL.md`](.agents/INSTALL.md) и присылают фидбек.

### Added
- `LICENSE` — MIT.
- `CHANGELOG.md` (этот файл).
- Таблица пререквизитов (Python, `gh`, Node.js, `bd`, инструменты внешнего ревью) в `README.md` и `.agents/INSTALL.md §A`.
- Fail-closed гейт на незаполненные `<PLACEHOLDER>` в **исполняемых блоках** `/verify` + **advisory** (не блокирующее предупреждение) для `.claude/rules/tests.md` (baseline-числа) при установке (`.agents/INSTALL.md`).
- Helper-скрипты синхронизации Beads: `scripts/bd-sync-export.sh`, `bd-sync-restore.sh`, `bd-sync-common.sh` (PR #3).

### Changed
- **Де-догфудинг** generic-артефактов: убраны операционные U2-утечки — hardcoded Windows-пути dogfood-репо → `<REPO_ROOT>`, хост публичного сайта → `<SITE_HOST>`, npm-скоп tooling → `@overgate/openai-review`. Provenance-упоминания U2 (родословная, reference baseline) сохранены намеренно.
- Правила Beads и `AGENTS.md` приведены к **bd 1.0.2**: синхронизация через служебную ветку `beads-backup` (`bd export`/`bd import`), Dolt-remote и `bd dolt push/pull` отключены (PR #1, #3).
- Cost-warning для Mode A-legacy внешнего ревью (Platform API дорогой; предпочтителен Codex CLI + ChatGPT subscription).
- Канон heredoc-делимитеров для безопасной публикации больших payload'ов в PR (PR #2).

### Fixed
- `/verify` Шаг 1: `npm ci` запускается из корня репозитория в npm-workspace структуре (раньше из leaf-папки не доустанавливались `vite`/`vitest`) — баг `og-xxj` (PR #4).

### Removed
- Tracked Python-байткод `.claude/skills/sync-site-gdd/scripts/__pycache__/find-missing.cpython-314.pyc`.

### Known limitations (beta)
- `og-mk4` (P3) — hardening helper-скриптов bd-sync (целостность JSONL первого export, drop-guard на гибридном tip, детерминизм порядка ключей). Не дефект контракта синхронизации.
- Узкое окно совместимости трекера: helper-скрипты завязаны на command surface **bd 1.0.2**.
- EXAMPLE-артефакты (`/verify`, `.claude/rules/tests.md`, `/sync-docs`, `/sync-site-gdd`) поставляются с `<PLACEHOLDER>` — требуют адаптации под стек проекта (см. `.agents/INSTALL.md §B.4`).

[v3.9.0-beta.1]: https://github.com/komleff/overgate/releases/tag/v3.9.0-beta.1

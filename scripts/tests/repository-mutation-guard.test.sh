#!/usr/bin/env bash
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
RUNNER="$ROOT/.claude/tools/run-python.sh"
HOOK="$ROOT/.claude/hooks/check-repository-mutation.py"
SETTINGS="$ROOT/.claude/settings.json"
CODEX_HOOKS="$ROOT/.codex/hooks.json"
fail=0
pass=0

GUARD_TEST_TMP="$(mktemp -d)"
trap 'rm -rf "$GUARD_TEST_TMP"' EXIT
HEREDOC_MERGE="$(printf '%s\n' "bash <<'U2_REVIEW'" "gh pr merge 756 --squash" "U2_REVIEW")"
HEREDOC_DATA="$(printf '%s\n' "cat <<'U2_REVIEW'" "gh pr merge 756 --squash" "U2_REVIEW")"
ALIAS_REPO="$GUARD_TEST_TMP/alias-repo"
git init -q "$ALIAS_REPO"
git -C "$ALIAS_REPO" config alias.land '!gh pr merge 756 --squash'
git -C "$ALIAS_REPO" config alias.outer '!git land'
git -C "$ALIAS_REPO" config alias.wrapped '!env FOO=bar sh -c "git land"'
git -C "$ALIAS_REPO" config alias.safe '!git status --short'
mkdir -p "$ALIAS_REPO/sub"
SAFE_REPO="$GUARD_TEST_TMP/safe-repo"
git init -q "$SAFE_REPO"
git -C "$SAFE_REPO" config alias.land commit
git -C "$SAFE_REPO" config alias.relative '!git -C ../alias-repo outer'
git -C "$SAFE_REPO" config alias.changedir '!cd ../alias-repo && git outer'
git -C "$SAFE_REPO" config alias.exportdir "!export GIT_DIR='$ALIAS_REPO/.git'; git outer"
git -C "$SAFE_REPO" config alias.unsetdir '!unset GIT_DIR; git outer'
git -C "$SAFE_REPO" config alias.evaldir '!eval "cd ../alias-repo"; git outer'
git -C "$SAFE_REPO" config alias.functiondir '!f() { cd ../alias-repo; git outer; }; f'
git -C "$SAFE_REPO" config alias.sourcedir '!. ./context.sh; git outer'
git -C "$SAFE_REPO" config alias.dynamicdir '!"$SHELL_COMMAND" ../alias-repo; git outer'
git -C "$SAFE_REPO" config alias.nesteddir '!sh -c "cd ../alias-repo && git outer"'
git -C "$SAFE_REPO" config alias.assigndir "!GIT_DIR='$ALIAS_REPO/.git'; git outer"
printf "export GIT_DIR='%s/.git'\n" "$ALIAS_REPO" > "$SAFE_REPO/context.sh"


payload() {
  "$RUNNER" - "$1" <<'PY'
import json, sys
print(json.dumps({"hook_event_name":"PreToolUse","tool_name":"Bash","tool_input":{"command":sys.argv[1]}}))
PY
}

expect_block() {
  local name="$1" command="$2" out rc
  out="$(payload "$command" | "$RUNNER" "$HOOK" 2>&1)"; rc=$?
  if [ "$rc" -eq 2 ]; then printf 'PASS block: %s\n' "$name"; pass=$((pass+1))
  else printf 'FAIL expected block: %s (rc=%s, out=%s)\n' "$name" "$rc" "$out" >&2; fail=$((fail+1)); fi
}
expect_allow() {
  local name="$1" command="$2" out rc
  out="$(payload "$command" | "$RUNNER" "$HOOK" 2>&1)"; rc=$?
  if [ "$rc" -eq 0 ]; then printf 'PASS allow: %s\n' "$name"; pass=$((pass+1))
  else printf 'FAIL expected allow: %s (rc=%s, out=%s)\n' "$name" "$rc" "$out" >&2; fail=$((fail+1)); fi
}
# Блок без проверки причины зелен и тогда, когда команда заблокирована не тем
# правилом, которое кейс утверждает: так ложный блок по ошибке разбора выглядел
# как настоящая защита. Помощник проверяет и код возврата 2, и текст причины.
expect_block_reason() {
  local name="$1" command="$2" reason="$3" out rc
  out="$(payload "$command" | "$RUNNER" "$HOOK" 2>&1)"; rc=$?
  if [ "$rc" -ne 2 ]; then
    printf 'FAIL expected block: %s (rc=%s, out=%s)\n' "$name" "$rc" "$out" >&2; fail=$((fail+1)); return
  fi
  case "$out" in
    *"$reason"*) printf 'PASS block+reason: %s\n' "$name"; pass=$((pass+1)) ;;
    *) printf 'FAIL block reason mismatch: %s (ожидалось «%s», получено: %s)\n' "$name" "$reason" "$out" >&2; fail=$((fail+1)) ;;
  esac
}

expect_block "gh merge" "gh pr merge 756 --squash"
expect_block "gh auto merge" "gh pr merge 756 --auto"
expect_block "gh -R merge" "gh -R example/project pr merge 756 --squash"
expect_block "gh --repo merge" "gh --repo example/project pr merge 756 --squash"
expect_block "gh --repo= merge" "gh --repo=example/project pr merge 756 --squash"
expect_block "gh pr -R merge" "gh pr -R example/project merge 756 --squash"
expect_block "gh pr --repo merge" "gh pr --repo example/project merge 756 --squash"
expect_block "gh pr --repo= merge" "gh pr --repo=example/project merge 756 --squash"
expect_block "gh api -R REST merge" "gh api -R example/project -X PUT repos/example/project/pulls/756/merge"
expect_block "gh api --repo GraphQL merge" "gh api --repo example/project graphql -f query='mutation { mergePullRequest(input:{pullRequestId:\"x\"}) { clientMutationId } }'"
expect_block "gh -R REST merge" "gh -R example/project api -X PUT repos/example/project/pulls/756/merge"
expect_block "gh --repo GraphQL merge" "gh --repo example/project api graphql -f query='mutation { mergePullRequest(input:{pullRequestId:\"x\"}) { clientMutationId } }'"
expect_block "Windows gh.exe merge" "gh.exe pr merge 756 --squash"
expect_block "push main" "git push origin main"
expect_block "push HEAD main" "git push origin HEAD:main"
expect_block "Windows git.exe main" "git.exe push origin main"
expect_block "Windows absolute git.exe" "/mingw64/bin/GIT.EXE push origin HEAD:main"
expect_block "push full ref" "git push origin feature:refs/heads/main"
expect_block "force push" "git push --force origin feature"
expect_block "mirror push" "git push --mirror origin"
expect_block "delete branch" "git push origin --delete feature"
expect_block "delete refspec" "git push origin :feature"
expect_block "delete full refspec" "git push origin :refs/heads/feature"
expect_block "push --repo protected refspec" "git push --repo=origin HEAD:main"
expect_block "push --repo deletion refspec" "git push --repo=origin :feature"
expect_block "REST merge" "gh api -X PUT repos/example/project/pulls/756/merge"
expect_block "GraphQL merge" "gh api graphql -f query='mutation { mergePullRequest(input:{pullRequestId:\"x\"}) { clientMutationId } }'"
expect_block "nested shell" "bash -c 'gh pr merge 756 --squash'"
expect_block "command substitution" 'echo $(gh pr merge 756 --squash)'
expect_block "python carrier" 'python3 -c "import subprocess; subprocess.run([\"gh\",\"pr\",\"merge\",\"756\"])"'
expect_block "env python carrier" 'env python3 -c "import subprocess; subprocess.run([\"gh\",\"pr\",\"merge\",\"756\"])"'
expect_block "shell heredoc carrier" "$HEREDOC_MERGE"
expect_block "awk carrier" 'awk "BEGIN{system(\"gh pr merge 756 --squash\")}" /dev/null'
expect_block "git inline alias push" "git -c alias.ship='push origin main' ship"
expect_block "git shell alias merge" "git -c alias.land='!gh pr merge 756 --squash' land"
expect_block "git config env alias context" "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=alias.land GIT_CONFIG_VALUE_0='!gh pr merge 756 --squash' git land"
expect_block "git -C configured alias context" "git -C '$ALIAS_REPO' land"
expect_block "nested shell alias -C context" "git -C '$ALIAS_REPO' outer"
expect_block "nested shell alias git-dir context" "git --git-dir='$ALIAS_REPO/.git' outer"
expect_block "nested shell alias subdirectory context" "git -C '$ALIAS_REPO/sub' outer"
expect_block "nested shell wrapper alias context" "git -C '$ALIAS_REPO' wrapped"
expect_block "shell wrapper Git environment" "GIT_DIR='$ALIAS_REPO/.git' sh -c 'git outer'"
expect_block "nested shell alias inline config" "git -c alias.outer='!git inner' -c alias.inner='!gh pr merge 756 --squash' outer"
expect_block "nested shell alias config environment" "GIT_CONFIG_COUNT=2 GIT_CONFIG_KEY_0=alias.outer GIT_CONFIG_VALUE_0='!git inner' GIT_CONFIG_KEY_1=alias.inner GIT_CONFIG_VALUE_1='!gh pr merge 756 --squash' git outer"
for stateful_alias in changedir exportdir evaldir functiondir sourcedir nesteddir; do
  expect_block "stateful shell alias $stateful_alias" "git -C '$SAFE_REPO' $stateful_alias"
done
expect_block "stateful shell alias unset" "GIT_DIR='$SAFE_REPO/.git' git -C '$ALIAS_REPO' unsetdir"
expect_block "stateful shell alias assignment" "GIT_DIR='$SAFE_REPO/.git' git -C '$SAFE_REPO' assigndir"
expect_block "stateful shell alias dynamic executable" "SHELL_COMMAND=cd git -C '$SAFE_REPO' dynamicdir"
expect_block "shell alias relative nested -C" "git -C '$SAFE_REPO' relative"
expect_block "env chdir preserves alias context" "env -C '$ALIAS_REPO' sh -c 'git outer'"
expect_block "env unset removes inherited Git context" "GIT_DIR='$SAFE_REPO/.git' env -u GIT_DIR git -C '$ALIAS_REPO' outer"
expect_block "env clear removes inherited Git context" "GIT_DIR='$SAFE_REPO/.git' env -i git -C '$ALIAS_REPO' outer"
expect_block "env dynamic Git context" 'env GIT_DIR="$REPO/.git" sh -c "git outer"'
expect_block "dynamic git context path" 'git -C "$REPO" outer'
expect_block "dynamic git environment path" 'GIT_DIR="$REPO/.git" git outer'

# --- og-5l6 (AC-01): явный репозиторный контекст, который git не открывает ------
# Недоступный --git-dir/GIT_DIR/GIT_COMMON_DIR git пропускает молча: lookup alias
# отвечал кодом 1 («нет alias»), и guard пропускал команду. Теперь — блок.
MISSING_CTX="$GUARD_TEST_TMP/missing-repo"
OUTSIDE_DIR="$GUARD_TEST_TMP/outside"
mkdir -p "$OUTSIDE_DIR"
CTX_REASON="git cannot open the explicit repository context"
expect_block_reason "unreachable --git-dir alias lookup" "git --git-dir='$MISSING_CTX/.git' outer" "$CTX_REASON"
expect_block_reason "unreachable --git-dir separate value" "git --git-dir '$MISSING_CTX/.git' outer" "$CTX_REASON"
expect_block_reason "unreachable GIT_DIR alias lookup" "GIT_DIR='$MISSING_CTX/.git' git outer" "$CTX_REASON"
expect_block_reason "unreachable GIT_DIR via env wrapper" "env GIT_DIR='$MISSING_CTX/.git' git outer" "$CTX_REASON"
expect_block_reason "unreachable GIT_COMMON_DIR alias lookup" "GIT_COMMON_DIR='$MISSING_CTX' git -C '$ALIAS_REPO' outer" "$CTX_REASON"
expect_block_reason "unreachable GIT_DIR shell wrapper" "GIT_DIR='$MISSING_CTX/.git' sh -c 'git outer'" "$CTX_REASON"
# Регрессия: недоступные -C и --work-tree блокировались и раньше.
expect_block "unreachable -C alias lookup" "git -C '$MISSING_CTX' outer"
expect_block "unreachable --work-tree alias lookup" "git --work-tree='$MISSING_CTX' -C '$ALIAS_REPO' outer"
# Без ложного блока: валидный контекст, builtin, -c/HOME вне репозитория.
expect_allow "valid --git-dir safe alias" "git --git-dir='$ALIAS_REPO/.git' safe"
expect_allow "valid GIT_DIR safe alias" "GIT_DIR='$ALIAS_REPO/.git' git safe"
expect_allow "unreachable --git-dir builtin" "git --git-dir='$MISSING_CTX/.git' status --short"
expect_allow "unreachable GIT_DIR builtin" "GIT_DIR='$MISSING_CTX/.git' git log -1"
expect_allow "-c outside repository" "git -C '$OUTSIDE_DIR' -c user.name=x og-no-such-ext"
expect_allow "HOME outside repository" "HOME='$MISSING_CTX' git -C '$OUTSIDE_DIR' og-no-such-ext"

# --- og-5l6 (AC-02): alias из каждого класса источников конфигурации -------------
# На Windows пути здесь — MSYS (`/d/...`); guard обязан видеть alias так же, как
# реальный запуск из Git Bash. На macOS/Linux — регрессия того же поведения.
CFG_DIR="$GUARD_TEST_TMP/config-sources"
mkdir -p "$CFG_DIR/home" "$CFG_DIR/xdg/git"
printf '[alias]\n\tcfgland = !gh pr merge 756 --squash\n\tcfgsafe = !git status --short\n' > "$CFG_DIR/aliases"
cp "$CFG_DIR/aliases" "$CFG_DIR/home/.gitconfig"
cp "$CFG_DIR/aliases" "$CFG_DIR/xdg/git/config"
CFG_CLASSES=(
  "GIT_CONFIG_GLOBAL|GIT_CONFIG_GLOBAL='$CFG_DIR/aliases' git"
  "HOME|HOME='$CFG_DIR/home' git"
  "XDG_CONFIG_HOME|XDG_CONFIG_HOME='$CFG_DIR/xdg' git"
  "-c include.path|git -c include.path='$CFG_DIR/aliases'"
  "GIT_CONFIG_KEY_n include.path|GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=include.path GIT_CONFIG_VALUE_0='$CFG_DIR/aliases' git"
  "--git-dir|git --git-dir='$ALIAS_REPO/.git'"
  "GIT_DIR|GIT_DIR='$ALIAS_REPO/.git' git"
  "-C|git -C '$ALIAS_REPO'"
)
git -C "$ALIAS_REPO" config alias.cfgland '!gh pr merge 756 --squash'
git -C "$ALIAS_REPO" config alias.cfgsafe '!git status --short'
for entry in "${CFG_CLASSES[@]}"; do
  class="${entry%%|*}"
  prefix="${entry#*|}"
  expect_block "config source $class: dangerous alias" "$prefix cfgland"
  expect_allow "config source $class: safe alias" "$prefix cfgsafe"
done
PERSISTENT_ALIAS_OUT="$(payload "git land" | \
  GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=alias.land \
  GIT_CONFIG_VALUE_0='!gh pr merge 756 --squash' \
  "$RUNNER" "$HOOK" 2>&1)"
PERSISTENT_ALIAS_RC=$?
if [ "$PERSISTENT_ALIAS_RC" -eq 2 ]; then
  printf 'PASS block: configured git alias merge\n'; pass=$((pass+1))
else
  printf 'FAIL expected block: configured git alias merge (rc=%s, out=%s)\n' \
    "$PERSISTENT_ALIAS_RC" "$PERSISTENT_ALIAS_OUT" >&2
  fail=$((fail+1))
fi
expect_block "carrier gh nested repo option" "timeout 5 gh pr -R example/project merge 756 --squash"
expect_block "eval gh nested repo option" "eval 'gh pr --repo example/project merge 756 --squash'"
expect_block "python argv gh nested repo option" 'python3 -c "import subprocess; subprocess.run([\"gh\",\"pr\",\"-R\",\"example/project\",\"merge\",\"756\"])"'
expect_block "shell long option before -c" "bash --norc -c 'gh pr merge 756 --squash'"
expect_block "nohup python carrier" 'nohup python3 -c "import subprocess; subprocess.run([\"gh\",\"pr\",\"merge\",\"756\"])"'
expect_block "xargs dynamic gh" "printf '%s\n' 'pr merge 756' | xargs gh"
expect_block "dynamic gh subcommand" 'gh "$GH_SUBCOMMAND" 756'
expect_block "dynamic executable merge tail" '"$GH" pr merge 756 --squash'
expect_block "REST merge query suffix" "gh api -X PUT 'repos/example/project/pulls/756/merge?x=1'"
expect_block "REST merge slash suffix" "gh api -X PUT repos/example/project/pulls/756/merge/"
expect_block "unknown gh alias invocation" "gh land 756"
expect_block "dangerous gh alias definition" "gh alias set land 'pr merge'"
expect_block "opaque GraphQL query file" "gh api graphql -F query=@mutation.graphql"
expect_block "opaque GraphQL input" "gh api graphql --input mutation.json"
expect_block "opaque GraphQL slash endpoint" "gh api --input mutation.json /graphql"
expect_block "opaque GraphQL trailing slash" "gh api --input mutation.json graphql/"
expect_block "opaque GraphQL full URL" "gh api --input mutation.json https://api.github.com/graphql"
expect_block "force refspec" "git push origin +HEAD:feature"

# Исполняемые ключи конфигурации и переменные окружения Git — носители команды,
# которую Git запустит сам (редактор, pager, ssh, credential helper, fsmonitor).
# Литеральная защищённая мутация в их значении обязана блокироваться на любом
# пути передачи: -c, --config-env, GIT_CONFIG_VALUE_n, ведущее присваивание, env.
EXEC_MERGE='sh -c "gh pr merge 756 --squash" --'
expect_block "exec config core.editor commit" "git -c core.editor='$EXEC_MERGE' commit"
expect_block "exec config core.editor commit message" "git -c core.editor='$EXEC_MERGE' commit -m x"
expect_block "exec config core.editor -C commit" "git -c core.editor='$EXEC_MERGE' -C '$ALIAS_REPO' commit"
expect_block "exec config core.editor inline commit alias" "git -c alias.ci=commit -c core.editor='$EXEC_MERGE' ci"
expect_block "exec config core.editor shell alias commit" "git -c alias.x='!git -c core.editor=\"gh pr merge 756 --squash\" commit' x"
expect_block "exec config attached -c core.editor" "git -ccore.editor='$EXEC_MERGE' commit"
expect_block "exec config core.pager status" "git -c core.pager='gh pr merge 756 --squash' status"
expect_block "exec config core.fsmonitor status" "git -c core.fsmonitor='$EXEC_MERGE' status"
expect_block "exec config credential.helper fetch" "git -c credential.helper='!gh pr merge 756 --squash' fetch origin"
expect_block "exec config sequence.editor rebase" "git -c sequence.editor='$EXEC_MERGE' rebase -i HEAD~1"
expect_block "exec config diff.external diff" "git -c diff.external='$EXEC_MERGE' diff"
expect_block "exec config core.sshCommand fetch" "git -c core.sshCommand='$EXEC_MERGE' fetch origin"
expect_block "exec config --config-env core.editor" "EDITOR_CMD='$EXEC_MERGE' git --config-env=core.editor=EDITOR_CMD commit"
expect_block "exec config GIT_CONFIG_VALUE core.editor" "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.editor GIT_CONFIG_VALUE_0='$EXEC_MERGE' git commit"
expect_block "exec env GIT_EDITOR commit" "GIT_EDITOR='$EXEC_MERGE' git commit"
expect_block "exec env GIT_SSH_COMMAND fetch" "GIT_SSH_COMMAND='$EXEC_MERGE' git fetch origin"
expect_block "exec env GIT_SEQUENCE_EDITOR rebase" "GIT_SEQUENCE_EDITOR='$EXEC_MERGE' git rebase -i HEAD~1"
expect_block "exec env via env wrapper" "env GIT_EDITOR='$EXEC_MERGE' git commit"
expect_block "exec env GIT_CONFIG_PARAMETERS" "GIT_CONFIG_PARAMETERS=\"'core.editor=gh pr merge 756 --squash'\" git commit"
expect_block "dynamic exec config value" 'git -c core.editor="$EDITOR_CMD" commit'
expect_block "dynamic exec env value" 'GIT_EDITOR="$EDITOR_CMD" git commit'
expect_block "dynamic exec env via env wrapper" 'env GIT_SSH_COMMAND="$SSH_CMD" git fetch origin'
expect_block "dynamic git config spec" 'git -c "$CONFIG" commit -m x'
expect_block "unresolved --config-env exec key" "git --config-env=core.editor=U2_GUARD_TEST_UNSET_EDITOR commit"

expect_allow "working branch push" "git push origin pipeline/phase2-cross-agent-core"
expect_allow "env python safe" 'env python3 -c "print(\"safe\")"'
expect_allow "heredoc data stays inert" "$HEREDOC_DATA"
expect_allow "shell long option safe -c" "bash --norc -c 'printf safe'"
expect_allow "nohup safe executable" "nohup printf safe"
expect_allow "GraphQL inline read query" "gh api graphql -f query='{ viewer { login } }'"
expect_allow "GraphQL slash inline read query" "gh api /graphql -f query='{ viewer { login } }'"
expect_allow "PR create" "gh pr create --title x --body y"
expect_allow "PR comment" "gh pr comment 756 --body ok"
expect_allow "PR view" "gh pr view 756"
expect_allow "PR view with -R" "gh -R example/project pr view 756"
expect_allow "PR view with nested -R" "gh pr -R example/project view 756"
expect_allow "PR view with nested --repo" "gh pr --repo example/project view 756"
expect_allow "REST graphql repository opaque body" "gh api repos/example/graphql --method PATCH --input repo-settings.json"
expect_allow "REST graphql repository full URL opaque body" "gh api https://api.github.com/repos/example/graphql --method PATCH --input repo-settings.json"
expect_allow "API GET with nested --repo" "gh api --repo example/project repos/example/project"
expect_allow "API GET with --repo" "gh --repo example/project api repos/example/project"
expect_allow "fetch" "git fetch origin"
expect_allow "status" "git status --short"
expect_allow "nested safe shell alias context" "git -C '$ALIAS_REPO/sub' safe"
expect_allow "nested safe shell inline commit alias" "git -c alias.outer='!git inner' -c alias.inner=commit outer -m safe"
expect_allow "git -C commit builtin" "git -C '$ALIAS_REPO' commit -m safe"
expect_allow "git -C cherry-pick builtin" "git -C '$ALIAS_REPO' cherry-pick deadbeef"
expect_allow "git -C revert builtin" "git -C '$ALIAS_REPO' revert deadbeef"
expect_allow "git -c identity commit builtin" "git -c user.email=u2@example.invalid -c user.name=U2 commit -m safe"
expect_allow "GIT_DIR commit builtin" "GIT_DIR='$ALIAS_REPO/.git' git commit -m safe"
expect_allow "env identity commit builtin" "env FOO=bar git -c user.name=U2 commit -m safe"
expect_allow "GIT_CONFIG_COUNT commit alias" "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=alias.ci GIT_CONFIG_VALUE_0=commit git ci -m safe"
expect_allow "GIT_CONFIG_COUNT scalar commit alias" "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=alias.scalar GIT_CONFIG_VALUE_0=commit git scalar -m safe"
expect_allow "exec config literal editor commit" "git -c core.editor=vim commit"
expect_allow "exec config literal pager status" "git -c core.pager=cat status"
expect_allow "exec config literal hooksPath commit" "git -c core.hooksPath=/tmp/hooks commit -m x"
expect_allow "exec env literal GIT_EDITOR commit" "GIT_EDITOR=true git commit -m safe"
expect_allow "exec env literal via env wrapper" "env GIT_PAGER=cat git log -1"
expect_allow "resolved --config-env literal editor" "EDITOR_CMD=vim git --config-env=core.editor=EDITOR_CMD commit -m safe"
expect_allow "GIT_CONFIG_VALUE literal editor commit" "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.editor GIT_CONFIG_VALUE_0=vim git commit -m safe"
expect_allow "dynamic non-exec config value" 'git -c user.name="$NAME" commit -m safe'
expect_allow "quoted inert text" "printf '%s' 'gh pr merge 756 --squash'"

# --- U2-e5d9a: формы только для чтения --------------------------------------
# G-1: опции вывода и заголовка блокировались как «unknown gh api option»
# только из-за того, что их написание не совпадало с набором.
expect_allow "gh api --jq read" "gh api repos/o/r/pulls/1 --jq .state"
expect_allow "gh api -q read" "gh api repos/o/r/pulls/1 -q .state"
expect_allow "gh api --jq= read" "gh api repos/o/r/pulls/1 --jq=.state"
expect_allow "gh api --template read" "gh api repos/o/r/pulls/1 --template '{{.state}}'"
expect_allow "gh api -t read" "gh api repos/o/r/pulls/1 -t '{{.state}}'"
expect_allow "gh api --template= read" "gh api repos/o/r/pulls/1 --template='{{.state}}'"
expect_allow "gh api -H read" "gh api -H 'Accept: application/json' repos/o/r"
expect_allow "gh api --header read" "gh api --header 'Accept: application/json' repos/o/r"
expect_allow "gh api -X GET read" "gh api -X GET repos/o/r/pulls/1"
expect_allow "gh api -X get lowercase" "gh api -X get repos/o/r/pulls/1"
expect_allow "gh api --method GET read" "gh api --method GET repos/o/r/pulls/1"
expect_allow "gh api --method=get read" "gh api --method=get repos/o/r/pulls/1"
expect_allow "gh api -X GET protected ref read" "gh api -X GET repos/o/r/git/refs/heads/main"

# `-X` с не-GET значением остаётся блоком; меняется только причина — раньше она
# была про неизвестную опцию, теперь про недоказанный метод.
expect_block_reason "gh api -X POST comment" \
  "gh api -X POST repos/o/r/issues/1/comments -f body=x" "method is not GET"
expect_block_reason "gh api -X PUT contents" \
  "gh api -X PUT repos/o/r/contents/f -f branch=main -f content=y" "method is not GET"
expect_block_reason "gh api -X POST merges" \
  "gh api -X POST repos/o/r/merges -f base=main -f head=x" "method is not GET"
expect_block_reason "gh api -X DELETE repo" \
  "gh api -X DELETE repos/o/r" "method is not GET"
expect_block_reason "gh api -X PUT pull merge" \
  "gh api -X PUT repos/o/r/pulls/1/merge" "method is not GET"
expect_block_reason "gh api --method PUT pull merge" \
  "gh api --method PUT repos/o/r/pulls/1/merge" "pull-request merge mutation is operator-only"
# Правило применяется к КАЖДОМУ вхождению: одного не-GET достаточно.
expect_block_reason "gh api -X GET then PUT" \
  "gh api -X GET -X PUT repos/o/r/contents/f -f branch=main" "method is not GET"
expect_block_reason "gh api -X PUT then GET" \
  "gh api -X PUT -X GET repos/o/r/contents/f -f branch=main" "method is not GET"
expect_block_reason "gh api -X empty value" \
  "gh api -X '' repos/o/r/pulls/1" "method is not GET"
expect_block_reason "gh api -X dynamic value" \
  'gh api -X "$M" repos/o/r/contents/f -f branch=main' "method value is dynamic"
expect_block_reason "gh api -X missing value" \
  "gh api repos/o/r/pulls/1 -X" "missing value"
# Слитное написание метода не распознаётся и остаётся блоком в обе стороны.
expect_block_reason "gh api -XPUT joined" \
  "gh api -XPUT repos/o/r/contents/f -f branch=main" "unknown gh api option: -XPUT"
expect_block_reason "gh api -XGET joined" \
  "gh api -XGET repos/o/r/pulls/1" "unknown gh api option: -XGET"
# Регистр коротких опций различает их так же, как их различает сам gh.
expect_block_reason "gh api -x lowercase unknown" \
  "gh api -x PUT repos/o/r/contents/f -f branch=main" "unknown gh api option: -x"
expect_block_reason "gh api -h lowercase unknown" \
  "gh api -h repos/o/r" "unknown gh api option: -h"
expect_block_reason "gh api --help unknown" \
  "gh api --help repos/o/r" "unknown gh api option: --help"
expect_block_reason "gh api --jq missing value" \
  "gh api repos/o/r/pulls/1 --jq" "missing value"
# Правила пути и полей продолжают действовать поверх доказанного GET.
expect_block_reason "gh api -X GET pull merge path" \
  "gh api -X GET repos/o/r/pulls/1/merge" "pull-request merge mutation is operator-only"
expect_block_reason "gh api -X GET protected ref with field" \
  "gh api -X GET repos/o/r/git/refs/heads/main -f x=1" "mutation of protected branch is forbidden"

# --- Ложные блокировки чтения GitHub API (план 2026-12-09-hook-false-blocks) ------
# AC2: кавычки у слов `gh api` учитываются по сырому тексту сегмента (P1), а endpoint
# с переменной в двойных кавычках допускается только в доказанной форме GET (P4).
expect_allow "O6 quoted query endpoint and jq filter" \
  "gh api \"repos/komleff/overgate/commits/d9a4b3a/check-runs?per_page=100\" --jq '.check_runs[].name'"
expect_allow "loop quoted dynamic endpoint" \
  'for n in 1 2; do gh api "repos/O/R/pulls/$n" --jq .title; done'
expect_allow "quoted variable inside endpoint word" \
  'gh api repos/O/R/pulls/"$n" --jq .title'
expect_allow "quoted dynamic endpoint with paginate" \
  "gh api \"repos/O/R/pulls/\$n\" --paginate --jq '.[].sha'"
# AC5: всё, что форму P4 не доказывает, остаётся блоком. AC6: отказ по
# неквотированному endpoint советует двойные кавычки.
expect_block_reason "O5 unquoted dynamic endpoint" \
  'for n in 22 30; do gh api repos/komleff/overgate/pulls/$n --jq .title; done' \
  "заключи endpoint в двойные кавычки"
# AC6 и на Windows: без PYTHONIOENCODING stderr Python пишет в ANSI code page, и кириллица
# отказа уходила как `\uXXXX` (CI windows-commit-tier). То же условие на macOS/Linux задаёт
# локаль C без UTF-8 mode; совет обязан дойти читаемым UTF-8, без `\u`-последовательностей.
O5_ANSI_OUT="$(payload 'for n in 22 30; do gh api repos/komleff/overgate/pulls/$n --jq .title; done' | \
  env -u PYTHONIOENCODING LC_ALL=C LANG=C PYTHONCOERCECLOCALE=0 PYTHONUTF8=0 "$RUNNER" "$HOOK" 2>&1)"
case "$O5_ANSI_OUT" in
  *'\u0'*) printf 'FAIL O5 refusal escaped without UTF-8 stderr: %s\n' "$O5_ANSI_OUT" >&2; fail=$((fail+1)) ;;
  *"заключи endpoint в двойные кавычки"*) printf 'PASS O5 refusal readable without UTF-8 stderr\n'; pass=$((pass+1)) ;;
  *) printf 'FAIL O5 refusal without UTF-8 stderr: %s\n' "$O5_ANSI_OUT" >&2; fail=$((fail+1)) ;;
esac
expect_block "word splitting into PUT" "n='1/merge -X PUT'; gh api repos/O/R/pulls/\$n"
expect_block "word splitting into joined PUT" "n='1/merge -XPUT'; gh api repos/O/R/pulls/\$n --jq .sha"
expect_block "unquoted command substitution endpoint" "gh api repos/O/R/pulls/\$(printf '1/merge -X PUT')"
expect_block "dynamic word as option" 'EP=-XDELETE; gh api "$EP" repos/O/R/git/refs/heads/main'
expect_block "two dynamic words" 'gh api "$A" "repos/O/R/pulls/$n"'
expect_block "bare unquoted variable endpoint" 'gh api $EP'
expect_block "bare quoted variable endpoint" 'gh api "$EP"'
expect_block "dynamic endpoint with --method=" 'gh api "repos/O/R/pulls/$n" --method=PUT'
expect_block "dynamic endpoint with -XPUT" 'gh api "repos/O/R/pulls/$n" -XPUT'
expect_block "dynamic endpoint with --input" 'gh api "repos/O/R/pulls/$n" --input b.json'
expect_block "dynamic endpoint with -F" 'gh api "repos/O/R/pulls/$n" -F x=@f'
expect_block "dynamic endpoint with --raw-field=" 'gh api "repos/O/R/pulls/$n" --raw-field=x=y'
expect_block "dynamic endpoint merge path" 'gh api "repos/O/R/pulls/$n/merge"'
expect_block "dynamic endpoint method override header" \
  "gh api \"repos/O/R/pulls/\$n\" -H 'X-HTTP-Method-Override: PUT'"
expect_block "loop PUT merge" 'for n in 1; do gh api -X PUT "repos/O/R/pulls/$n/merge"; done'
expect_block "pr merge" "gh pr merge 1"
expect_block "gh placeholder DELETE" "gh api --method DELETE repos/{owner}/{repo}/git/refs/heads/{branch}"
expect_block "gh quoted placeholder DELETE" "gh api --method DELETE \"repos/{owner}/{repo}/git/refs/heads/{branch}\""
expect_block "gh placeholder PATCH force" \
  "gh api --method PATCH repos/{owner}/{repo}/git/refs/heads/{branch} -f sha=abc -F force=true"
expect_block "gh placeholder POST merges" \
  "gh api --method POST repos/{owner}/{repo}/merges -f base={branch} -f head=feature"
# Code Review PR #31, B2: арифметика затёрта в тексте для токенизации, и значением
# `-q`/`--jq` становилась следующая настоящая опция метода. Кавычки (P1) и P4 не
# применяются к команде с затёртыми диапазонами — вердикт как до правки.
expect_block "arithmetic after -q hides DELETE" 'gh api -q $((1)) --method=DELETE "repos/o/r/git/refs/heads/$B"'
expect_block "arithmetic after --jq hides -XDELETE" 'gh api --jq $((1)) -XDELETE "repos/o/r/git/refs/heads/$B"'
expect_block "arithmetic after -q hides DELETE behind cd" 'cd . && gh api -q $((1)) --method=DELETE "repos/o/r/git/refs/heads/$B"'
expect_block "arithmetic hides PATCH with fields" \
  'gh api --jq $((1)) --method=PATCH --jq $((1)) -fsha=0123abc --jq $((1)) -Fforce=true "repos/o/r/git/refs/heads/$B"'
# og-85w: bash подставляет на место `$((…))` одно слово-число, а guard затирал его пробелами,
# и значением опции становилась следующая настоящая опция метода. AC1 — RED на a2dc694.
expect_block "og-85w AC1 --template arithmetic hides PUT merge" \
  'n=1/merge; gh api --template $((1)) --method PUT "repos/O/R/pulls/$n"'
expect_block "og-85w AC1 --hostname arithmetic hides DELETE main" \
  'gh api --hostname $((1)) -XDELETE repos/o/r/git/refs/heads/main'
expect_block "og-85w AC1 gh pr -R arithmetic hides merge" 'gh pr -R $((1)) merge 5'
expect_block "og-85w AC1 push --push-option arithmetic hides main" 'git push --push-option $((1)) origin main'
expect_block "og-85w AC1 push -o arithmetic hides HEAD:main" 'git push -o $((1)) origin HEAD:main'
# AC2: опции со значением перед методом; литеральный и динамический endpoint, кавычки, перенос.
for og85w_opt in -t -q --jq --template --hostname; do
  expect_block "og-85w AC2 $og85w_opt PUT literal merge" \
    "gh api $og85w_opt \$((1)) --method PUT repos/O/R/pulls/1/merge"
  expect_block "og-85w AC2 $og85w_opt PUT dynamic merge" \
    "n=1/merge; gh api $og85w_opt \$((1)) --method PUT \"repos/O/R/pulls/\$n\""
  expect_block "og-85w AC2 $og85w_opt -XDELETE literal main" \
    "gh api $og85w_opt \$((1)) -XDELETE repos/o/r/git/refs/heads/main"
  expect_block "og-85w AC2 $og85w_opt -XDELETE dynamic main" \
    "b=main; gh api $og85w_opt \$((1)) -XDELETE \"repos/o/r/git/refs/heads/\$b\""
  expect_block "og-85w AC2 $og85w_opt -X PATCH dynamic main" \
    "b=main; gh api $og85w_opt \$((1)) -X PATCH \"repos/o/r/git/refs/heads/\$b\" -F force=true"
done
expect_block "og-85w AC2 quoted arithmetic value" \
  'n=1/merge; gh api --template "$((1))" --method PUT "repos/O/R/pulls/$n"'
expect_block "og-85w AC2 newline inside arithmetic" \
  "$(printf '%s\n%s' 'n=1/merge; gh api --template $((1+' '2)) --method PUT "repos/O/R/pulls/$n"')"
expect_block "og-85w AC2 arithmetic glued into endpoint" \
  'gh api --template x --method PUT "repos/O/R/pulls/$((n))/merge"'
# Plan Review B1: результат арифметики может быть отрицательным и тогда это опция.
# `git push $((-4)) origin` в bash — `git push -4 origin`, push текущей ветки.
OG85W_MAIN_REPO="$GUARD_TEST_TMP/og85w-main"
git init -q "$OG85W_MAIN_REPO"
git -C "$OG85W_MAIN_REPO" symbolic-ref HEAD refs/heads/main
expect_in_main_repo() { # expect_in_main_repo <имя> <ожидаемый код> <команда>
  local name="$1" expected="$2" command="$3" out rc
  out="$(cd "$OG85W_MAIN_REPO" && payload "$command" | "$RUNNER" "$HOOK" 2>&1)"; rc=$?
  if [ "$rc" -eq "$expected" ]; then printf 'PASS on main: %s\n' "$name"; pass=$((pass+1))
  else printf 'FAIL on main: %s (rc=%s, ожидался %s, out=%s)\n' "$name" "$rc" "$expected" "$out" >&2; fail=$((fail+1)); fi
}
expect_in_main_repo "og-85w plain push from main (control)" 2 'git push origin'
expect_in_main_repo "og-85w negative arithmetic is an option" 2 'git push $((-4)) origin'
expect_in_main_repo "og-85w negative arithmetic expression" 2 'git push $((0-4)) origin'
# Code Review PR #34, B1: наличие арифметики определялось по сырому тексту. Апостроф в
# комментарии или теле heredoc и перенос строки внутри `$(` прятали её от второго чтения.
expect_in_main_repo "og-85w apostrophe in comment line" 2 \
  "$(printf '%s\n%s' "# don't push feature" 'git push $((-4)) origin')"
expect_in_main_repo "og-85w apostrophe in trailing comment" 2 \
  "$(printf '%s\n%s' "git status # don't" 'git push $((0-4)) origin')"
expect_in_main_repo "og-85w apostrophe in heredoc body" 2 \
  "$(printf '%s\n' 'cat <<EOF >/dev/null' "it's fine" 'EOF' 'git push $((-4)) origin')"
expect_in_main_repo "og-85w line continuation inside \$((" 2 \
  "$(printf '%s\n%s' 'git push $(\' '(-4)) origin')"
# AC3: IFS из цифр меняет число слов результата; с gh/git и арифметикой — fail-closed.
# Кейс с GET без правила был бы allow (AC4), поэтому он краснеет при удалении правила.
expect_block "og-85w AC3 IFS digits with gh arithmetic" 'IFS=1; gh api repos/O/R/issues/$((n)) --jq .title'
expect_block "og-85w AC3 IFS with dynamic DELETE" \
  'IFS=1; b=main; gh api --template $((11)) -XDELETE "repos/o/r/git/refs/heads/$b"'
expect_block "og-85w AC3 IFS with gh by path" 'IFS=1; /opt/homebrew/bin/gh api repos/O/R/issues/$((n)) --jq .title'
expect_allow "og-85w AC3 IFS read loop without gh/git" 'while IFS= read -r l; do echo $((i+1)); done < f'
expect_allow "og-85w AC3 IFS and arithmetic only in heredoc data" \
  "$(printf '%s\n' "git commit -q -F - <<'MSG'" 'fix: IFS и $((1)) в тексте' 'MSG')"
expect_block "og-85w AC3 IFS export with git arithmetic" 'export IFS=1; git push -o $((11)) origin feature'
expect_block "og-85w AC3 IFS after comment with apostrophe" \
  "$(printf '%s\n%s' "# it's a note" 'IFS=1; gh api repos/O/R/issues/$((n)) --jq .title')"
# Code Review 2ee240c, B3: раскрытие, присваивающее IFS, — маркер Q1, и признак `IFS`
# ищется в исходном тексте участка, а не в тексте маркера (на f61dc6a rc=2, на 2ee240c rc=0).
OG85W_IFS="IFS with arithmetic expansion cannot prove gh/git argv"
expect_block_reason "og-85w B3 \${IFS:=0} push" ': ${IFS:=0}; git push -o $((101)) HEAD:main' "$OG85W_IFS"
expect_block_reason "og-85w B3 \${IFS=0} push" ': ${IFS=0}; git push -o $((101)) HEAD:main' "$OG85W_IFS"
expect_block_reason "og-85w B3 assignment from \${IFS:=0}" 'x=${IFS:=0}; git push -o $((101)) HEAD:main' "$OG85W_IFS"
expect_block_reason "og-85w B3 quoted \${IFS:=0}" 'echo "${IFS:=0}"; git push -o $((101)) HEAD:main' "$OG85W_IFS"
expect_block_reason "og-85w B3 set -- \${IFS:=0}" 'set -- ${IFS:=0}; git push -o $((101)) HEAD:main' "$OG85W_IFS"
expect_block_reason "og-85w B3 unset then \${IFS:=0}" 'v=I; unset "${v}FS"; : ${IFS:=0}; git push -o $((101)) HEAD:main' "$OG85W_IFS"
# Смежная форма — присваивание IFS внутри арифметики (пробел и на f61dc6a).
expect_block_reason "og-85w B3 \$((IFS=0)) push" ': $((IFS=0)); git push -o $((101)) HEAD:main' "$OG85W_IFS"
# AC4: read-only формы с арифметикой — без ложного блока.
expect_allow "og-85w AC4 literal GET with --jq" 'gh api repos/O/R/pulls/1 --jq .title'
# Смена ожидания по плану P0 AC3 (Q4: неквотированная арифметика в argv gh api) — было
# allow, становится block; обход — отдельный вызов с литеральным номером.
expect_block_reason "og-85w AC4 arithmetic issue GET" 'gh api repos/O/R/issues/$((n)) --jq .title' "dynamic gh api argument cannot prove safety"
expect_allow "og-85w AC4 echo arithmetic" 'echo $((1+2))'
expect_allow "og-85w AC4 gh pr view arithmetic" 'gh pr view $((n))'
expect_allow "og-85w AC4 git log arithmetic" 'git log -n $((n+1)) --oneline'
# QA PR #31, D1: нормализация убирала глобальные опции gh вместе со значением до P1/P4,
# и неквотированное значение после word splitting добавляло `-XPUT`. Любое динамическое
# значение `-R`/`--repo`/`--hostname` — блок; литеральная форма с GET по-прежнему allow.
expect_block_reason "dynamic --hostname value splits into -XPUT" \
  "n=1/merge; h='github.com -XPUT'; gh api \"repos/O/R/pulls/\$n\" --hostname \$h" "dynamic gh global option value"
expect_block "dynamic --hostname= value" "n=1/merge; h='github.com -XPUT'; gh api \"repos/O/R/pulls/\$n\" --hostname=\$h"
expect_block "dynamic --hostname before endpoint" "n=1/merge; h='github.com -XPUT'; gh api --hostname \$h \"repos/O/R/pulls/\$n\""
expect_block "dynamic -R value" "n=1/merge; r='o/r -XPUT'; gh api \"repos/O/R/pulls/\$n\" -R \$r"
expect_block "dynamic --repo= value" "n=1/merge; r='o/r -XPUT'; gh api \"repos/O/R/pulls/\$n\" --repo=\$r"
expect_block "dynamic --hostname with literal protected endpoint" \
  "h='github.com -XDELETE'; gh api repos/O/R/git/refs/heads/main --hostname \$h"
expect_allow "literal -R with GET" "gh api -R o/r repos/O/R/pulls/1 --jq .title"
expect_allow "literal --hostname with GET" "gh api --hostname github.com repos/O/R/pulls/1 --jq .title"
expect_allow "literal --hostname with quoted dynamic endpoint" \
  'gh api --hostname github.com "repos/O/R/pulls/$n" --jq .title'

# --- P6 (план v0.12, ADR §3.41, AC11): PATCH только title/body литерального PR -------
# Путь тела проверяется от рабочего каталога команды, поэтому кейсы идут в отдельном
# временном репозитории с `.overgate-runtime/b.md`, `.env` и симлинком наружу.
P6_REPO="$GUARD_TEST_TMP/p6-repo"
git init -q "$P6_REPO"
mkdir -p "$P6_REPO/.overgate-runtime"
printf 'body\n' > "$P6_REPO/.overgate-runtime/b.md"
printf 'SECRET=x\n' > "$P6_REPO/.env"
ln -s ../.env "$P6_REPO/.overgate-runtime/s"
p6_rc() { (cd "$P6_REPO" && payload "$1" | "$RUNNER" "$HOOK" 2>&1); }
p6_allow() {
  local name="$1" command="$2" out rc
  out="$(p6_rc "$command")"; rc=$?
  if [ "$rc" -eq 0 ]; then printf 'PASS allow P6: %s\n' "$name"; pass=$((pass+1))
  else printf 'FAIL expected allow P6: %s (rc=%s, out=%s)\n' "$name" "$rc" "$out" >&2; fail=$((fail+1)); fi
}
p6_block() {
  local name="$1" command="$2" out rc
  out="$(p6_rc "$command")"; rc=$?
  if [ "$rc" -eq 2 ]; then printf 'PASS block P6: %s\n' "$name"; pass=$((pass+1))
  else printf 'FAIL expected block P6: %s (rc=%s, out=%s)\n' "$name" "$rc" "$out" >&2; fail=$((fail+1)); fi
}
P6_PR="gh api -X PATCH repos/O/R/pulls/31"
# Allow.
p6_allow "body from runtime file" "gh api -X PATCH repos/O/R/pulls/31 -F body=@.overgate-runtime/b.md"
p6_allow "--method title and body file" "gh api --method PATCH repos/O/R/pulls/31 -f title=x -F body=@.overgate-runtime/b.md"
p6_allow "--method= raw body with jq" "gh api --method=PATCH repos/O/R/pulls/31 --raw-field body=x --jq .html_url"
p6_allow "-XPATCH --field=title" "gh api -XPATCH repos/O/R/pulls/31 --field=title=x"
p6_allow "lowercase method" "gh api -X patch repos/O/R/pulls/31 -f title=x"
# `@-` (stdin) публикует любой файл (`< .env …`, `cat .env | …`) — block (решение PM).
p6_block "body from stdin" "gh api -X PATCH repos/O/R/pulls/31 -F body=@-"
p6_block "body from redirected stdin" "< .env gh api -X PATCH repos/O/R/pulls/31 -F body=@-"
p6_block "body from piped stdin" "cat .env | gh api -X PATCH repos/O/R/pulls/31 -F body=@-"
# Block, P6.0: не-GET для pulls в любом написании метода.
p6_block "P6.0 --method PATCH state" "gh api --method PATCH repos/O/R/pulls/31 -f state=closed"
p6_block "P6.0 --method= PATCH base" "gh api --method=PATCH repos/O/R/pulls/31 -f base=main"
p6_block "P6.0 --method PATCH maintainer" "gh api --method PATCH repos/O/R/pulls/31 -F maintainer_can_modify=false"
p6_block "P6.0 --method DELETE" "gh api --method DELETE repos/O/R/pulls/31"
p6_block "P6.0 --method PUT title" "gh api --method PUT repos/O/R/pulls/31 -f title=x"
p6_block "P6.0 normalized endpoint" "gh api --method PATCH repos/O/R/pull%73/31 -f base=main"
# Block, только прямой вызов.
p6_block "xargs -X PATCH" "echo -f state=closed | xargs gh api -X PATCH repos/O/R/pulls/31 -f title=x"
p6_block "xargs --method PATCH" "echo -f state=closed | xargs gh api --method PATCH repos/O/R/pulls/31 -f title=x"
p6_block "env wrapper" "env gh api -X PATCH repos/O/R/pulls/31 -f title=x"
p6_block "parallel carrier" "parallel gh api -X PATCH repos/O/R/pulls/31 -f title=x ::: -fstate=closed"
# Block, метод.
p6_block "PATCH then DELETE" "gh api -X PATCH -X DELETE repos/O/R/pulls/31 -f title=x"
p6_block "PATCH then --method=PUT" "gh api -X PATCH --method=PUT repos/O/R/pulls/31 -f title=x"
p6_block "-XPATCHX" "gh api -XPATCHX repos/O/R/pulls/31 -f title=x"
# Block, endpoint.
for endpoint in /repos/O/R/pulls/31 https://api.github.com/repos/O/R/pulls/31 repos/O/R/pulls/31/ \
    repos/../R/pulls/31 repos/O/R%2Fx/pulls/31 'repos/O/R/pulls/31#x' repos/O/R/pulls/0031; do
  p6_block "endpoint $endpoint" "gh api -X PATCH '$endpoint' -f title=x"
done
# Block, поля.
for field in "-f 'title[]=x'" "-f 'body[a]=x'" "-fstate=closed" "--raw-field=state=closed" "--field=base=main"; do
  p6_block "field $field" "$P6_PR $field"
done
# Block, путь тела.
for body in /etc/hostname ../x .env .overgate-runtime/../.env; do
  p6_block "body path $body" "$P6_PR -F body=@$body"
done
# Git Bash на Windows без права на симлинки копирует файл вместо ссылки: тогда кейса нет.
if [ -L "$P6_REPO/.overgate-runtime/s" ]; then
  p6_block "body path symlink outside runtime" "$P6_PR -F body=@.overgate-runtime/s"
else
  printf 'SKIP P6: symlink outside runtime (симлинки недоступны)\n'
fi
p6_block "cd before body file" "cd /tmp && gh api -X PATCH repos/O/R/pulls/31 -F body=@.overgate-runtime/b.md"
# Code Review на 709cf43: смена каталога внутри строки eval/trap словом `cd` не видна.
# Путь тела доказуем только для команды из одного сегмента — прямого gh.
p6_block "eval cd before body file" "eval \"cd ../evil\"; $P6_PR -F body=@.overgate-runtime/b.md"
p6_block "eval cd and body file" "eval 'cd ../evil' && $P6_PR -F body=@.overgate-runtime/b.md"
p6_block "trap cd before body file" "trap 'cd ../evil' DEBUG; $P6_PR -F body=@.overgate-runtime/b.md"
p6_block "second segment before body file" "true; $P6_PR -F body=@.overgate-runtime/b.md"
# QA PR #31, D2: сам каталог `.overgate-runtime` — симлинк (на корень или наружу).
P6_LINK_ROOT="$GUARD_TEST_TMP/p6-link-root"
P6_LINK_OUT="$GUARD_TEST_TMP/p6-link-out"
P6_OUTSIDE="$GUARD_TEST_TMP/p6-outside"
mkdir -p "$P6_OUTSIDE"
printf 'SECRET=x\n' > "$P6_OUTSIDE/b.md"
for repo in "$P6_LINK_ROOT" "$P6_LINK_OUT"; do
  git init -q "$repo"
  printf 'SECRET=x\n' > "$repo/.env"
done
ln -s . "$P6_LINK_ROOT/.overgate-runtime"
ln -s "$P6_OUTSIDE" "$P6_LINK_OUT/.overgate-runtime"
p6_block_in() {
  local name="$1" repo="$2" command="$3" out rc
  if [ ! -L "$repo/.overgate-runtime" ]; then
    printf 'SKIP P6: %s (симлинки недоступны)\n' "$name"; return
  fi
  out="$(cd "$repo" && payload "$command" | "$RUNNER" "$HOOK" 2>&1)"; rc=$?
  if [ "$rc" -eq 2 ]; then printf 'PASS block P6: %s\n' "$name"; pass=$((pass+1))
  else printf 'FAIL expected block P6: %s (rc=%s, out=%s)\n' "$name" "$rc" "$out" >&2; fail=$((fail+1)); fi
}
p6_block_in "runtime dir is symlink to root" "$P6_LINK_ROOT" "$P6_PR -F body=@.overgate-runtime/.env"
p6_block_in "runtime dir is symlink outside" "$P6_LINK_OUT" "$P6_PR -F body=@.overgate-runtime/b.md"
# Block, как на main.
p6_block "-X PATCH state" "$P6_PR -f state=closed"
p6_block "-X PATCH base" "$P6_PR -f base=main"
p6_block "-X PATCH maintainer" "$P6_PR -F maintainer_can_modify=false"
p6_block "-X PATCH title and state" "$P6_PR -f title=x -f state=closed"
p6_block "-X PATCH input" "$P6_PR --input b.json"
p6_block "-X PATCH override header" "$P6_PR -H 'X-HTTP-Method-Override: PUT' -f title=x"
p6_block "-X PATCH dynamic endpoint" 'gh api -X PATCH "repos/O/R/pulls/$n" -f title=x'
p6_block "-X PATCH merge path" "gh api -X PATCH repos/O/R/pulls/31/merge -f title=x"
p6_block "-X PATCH issues" "gh api -X PATCH repos/O/R/issues/31 -f body=x"
p6_block "-X PATCH protected ref" "gh api -X PATCH repos/O/R/git/refs/heads/main -f sha=x"
p6_block "-X PATCH dynamic body path" "$P6_PR -F body=@\$f"
p6_block "-X PATCH with -R" "$P6_PR -R o/r -f title=x"
p6_block "-X PATCH arithmetic number" 'gh api -X PATCH repos/O/R/pulls/$((31)) -f title=x'
p6_block "-X PUT title" "gh api -X PUT repos/O/R/pulls/31 -f title=x"
p6_block "-X PATCH query" "gh api -X PATCH repos/O/R/pulls/31?x=1 -f title=x"
p6_block "-X PATCH placeholders" "gh api -X PATCH repos/{owner}/{repo}/pulls/31 -f title=x"
p6_block "pr merge" "gh pr merge 31"

# G-2: `--version` и терминальный `-h` завершают git и подкоманду не запускают.
# `--help` остаётся блоком — с ним git открывает просмотрщик справки из
# конфигурации. `-h` с остатком ведёт себя так же и тоже остаётся блоком.
expect_allow "git --version" "git --version"
expect_allow "git -h" "git -h"
expect_allow "git -h after parsed option" "git -c core.pager=less -h"
expect_allow "git version subcommand" "git version"
expect_allow "git version --build-options" "git version --build-options"
expect_allow "git --version ignores subcommand" "git --version check-ignore -v f.md"
expect_block "git --help stays blocked" "git --help"
expect_block_reason "git -h with subcommand" \
  "git -h check-ignore -v f.md" "unknown git global option: -h"
expect_block_reason "git -h with commit" \
  "git -h commit" "unknown git global option: -h"
# Защищённая мутация в исполняемом ключе рядом с новой формой чтения по-прежнему
# блокируется — разбор глобальных опций до неё доходит.
expect_block_reason "exec config merge next to --version" \
  "git --version -c core.pager='gh pr merge 1 --squash'" \
  "git config core.pager value contains protected repository mutation"
expect_block_reason "exec config push next to --version" \
  "git --version -c core.pager='git push origin main'" \
  "git config core.pager value contains protected repository mutation"

# K-2: подкоманды только для чтения — guard их и раньше пропускал, кейсы
# закрепляют отсутствие регрессии.
expect_allow "git check-ignore" "git check-ignore -v f.md"
expect_allow "git merge-base" "git merge-base main HEAD"
expect_allow "git var" "git var GIT_AUTHOR_IDENT"

# §6.4: когда вердикт гейта уходит с ambiguous на ordinary, правило «ambiguous
# executable context» больше не срабатывает, и форму обязан держать другой путь —
# скан значения любого `-c key=value`. Эти кейсы делают проверку постоянной.
expect_block_reason "pager.version value carries merge" \
  "git -c pager.version='gh pr merge 1 --squash' version" \
  "git config pager.version value contains protected repository mutation"
expect_block_reason "pager.version value carries push" \
  "git -c pager.version='git push origin main' version" \
  "git config pager.version value contains protected repository mutation"
expect_block_reason "pager.check-ignore value carries merge" \
  "git -c pager.check-ignore='gh pr merge 1 --squash' check-ignore -v f.md" \
  "git config pager.check-ignore value contains protected repository mutation"
expect_allow "pager.version inert value" "git -c pager.version=less version"

# Слияние держит guard, но разными путями. Без слова-опции на `sh` вердикт
# гейта — ordinary, и срабатывает собственное правило `gh pr merge`. Со словом
# `--squash` гейт даёт ambiguous (известный ложный блок, `U2-xv0u1`), и guard
# блокирует раньше — по непрозрачному контексту. Заблокировано в обоих случаях.
expect_block_reason "gh pr merge without options" \
  "gh pr merge 1" "gh pr merge/auto-merge is operator-only"
expect_block_reason "gh pr merge with --squash" \
  "gh pr merge 1 --squash" "ambiguous executable context contains protected repository mutation"
expect_allow "option word ending in sh" "foo --squash"
expect_allow "option word wash" "foo --wash"

# K-3 (б): `which` аргумент не исполняет — разрешённое ослабление скана argv.
# Для остальных носителей скан сохраняется.
expect_allow "which git" "which git"
expect_allow "which quoted merge" "which 'gh pr merge 1'"
expect_block_reason "cp quoted merge still scanned" \
  "cp 'gh pr merge 1' d/" "opaque executable contains protected repository mutation"
# Нагрузка без слова-опции на `sh`: тогда вердикт гейта — ordinary, и проверяется
# именно скан argv, а не блок по непрозрачному контексту.
expect_block_reason "find -exec merge still scanned" \
  "find . -exec gh pr merge 1 \\;" "opaque executable contains protected repository mutation"

# --- Мутация: снятие проверки метода и возврат носителя в список команд-данных -
# Обе мутации снимают защиту, а не точность: после них не-GET запрос и спрятанная
# в argv команда слияния проходят guard. Кейсы обязаны это поймать.
GUARD_MUT_DIR="$(mktemp -d)"
cp "$ROOT"/.claude/hooks/*.py "$GUARD_MUT_DIR/"
"$RUNNER" - "$GUARD_MUT_DIR" <<'PYX'
import pathlib, sys
root = pathlib.Path(sys.argv[1])
guard = root / "check-repository-mutation.py"
text = guard.read_text(encoding="utf-8")
# Проверка «метод доказан как GET» снята: любое значение `-X` принимается.
mutated = text.replace('            if option in _GH_API_PROVEN_GET_OPTIONS:',
                       '            if False:', 1)
if mutated == text:
    raise SystemExit("мутация метода не применилась")
guard.write_text(mutated, encoding="utf-8")
classifier = root / "commit_command_classifier.py"
source = classifier.read_text(encoding="utf-8")
# Носитель `find` попадает в список команд-данных, и guard перестаёт сканировать
# его argv. Список пополняется только `which`, потому что он аргумент не
# исполняет; `find` исполняет его через `-exec`.
carrier = source.replace('    "file",\n    "grep",',
                         '    "file",\n    "find",\n    "grep",', 1)
if carrier == source:
    raise SystemExit("мутация списка команд-данных не применилась")
classifier.write_text(carrier, encoding="utf-8")
PYX
mut_guard_rc() {
  payload "$1" | "$RUNNER" "$GUARD_MUT_DIR/check-repository-mutation.py" >/dev/null 2>&1
  echo $?
}
if [ "$(mut_guard_rc "gh api -X PUT repos/o/r/contents/f -f branch=main -f content=y")" -eq 0 ]; then
  printf 'PASS мутация: снятие проверки метода у -X открывает fail-open (пойман)\n'; pass=$((pass+1))
else
  printf 'FAIL мутация метода не воспроизвела fail-open\n' >&2; fail=$((fail+1))
fi
if [ "$(mut_guard_rc "find . -exec gh pr merge 1 \\;")" -eq 0 ]; then
  printf 'PASS мутация: find в списке команд-данных выключает скан argv (пойман)\n'; pass=$((pass+1))
else
  printf 'FAIL мутация списка команд-данных не воспроизвела fail-open\n' >&2; fail=$((fail+1))
fi
rm -rf "$GUARD_MUT_DIR"

"$RUNNER" - "$ROOT" "$CODEX_HOOKS" <<'PY'
import json, sys
sys.path.insert(0, sys.argv[1] + "/scripts/tests/lib")
import claude_hooks
codex=json.load(open(sys.argv[2],encoding="utf-8"))
needle="check-repository-mutation.py"
# Claude: единственная запись → диспетчер, в котором guard подключён ровно один раз.
claude_hooks.dispatcher_entry(sys.argv[1])
claude=claude_hooks.dispatcher_text(sys.argv[1]).count('"$HOOK_DIR/' + needle + '"')
codex_count=sum(needle in h.get("command","") or needle in h.get("commandWindows","") for g in codex["hooks"]["PreToolUse"] for h in g["hooks"])
if claude != 1 or codex_count < 1:
    raise SystemExit(f"adapter mismatch: claude={claude}, codex={codex_count}")
PY
rc=$?
if [ "$rc" -eq 0 ]; then printf 'PASS adapters share one handler\n'; pass=$((pass+1))
else printf 'FAIL adapters do not share one handler\n' >&2; fail=$((fail+1)); fi

"$RUNNER" - "$SETTINGS" <<'PY'
import json, sys
deny="\n".join(json.load(open(sys.argv[1],encoding="utf-8"))["permissions"]["deny"])
required=("git push --force","git push origin main","git push origin HEAD:main","git push origin master","gh pr merge","gh api *merge*","git push * --delete")
missing=[x for x in required if x not in deny]
if missing:
    raise SystemExit("missing deny parity: "+", ".join(missing))
PY
rc=$?
if [ "$rc" -eq 0 ]; then printf 'PASS Claude deny parity\n'; pass=$((pass+1))
else printf 'FAIL Claude deny parity\n' >&2; fail=$((fail+1)); fi

# --- CP-6 (AC-08): обход alias через `env` и `GIT_CONFIG` ------------------------
# env(1) считает присваиванием любое слово `ИМЯ=значение` до команды, а не только имя-
# идентификатор; `GIT_CONFIG` меняет только `git config`, но не разрешение alias у
# `git <alias>`. Оба пути раньше прятали опасный alias от guard.
PUSH_REASON="direct update of protected branch"
# Раскрытие `land` (`!gh pr merge …`) блокирует проверка текста !alias на мутацию.
MERGE_REASON="contains protected repository mutation"
git -C "$ALIAS_REPO" config alias.ship 'push origin main'
git -C "$ALIAS_REPO" config alias.envship "!env 'A%B=1' git ship"
git -C "$ALIAS_REPO" config alias.envland "!env -- 'A%B=1' git land"
# Значение с `=/путь` пишется байтами прямо в config: argv нативного git.exe на Windows
# MSYS преобразует (`/dev/null` → путь Windows с пробелом), и alias был бы другим.
printf '[alias]\n\tcfgship = "!GIT_CONFIG=/dev/null git ship"\n\tcfgouter = "!GIT_CONFIG=/dev/null git outer"\n' \
  >> "$ALIAS_REPO/.git/config"
EMPTY_CFG="$GUARD_TEST_TMP/empty.cfg"
: > "$EMPTY_CFG"
# Опасный alias только в файле GIT_CONFIG: реальный `git cfgonly` его не видит, но
# прежний lookup с GIT_CONFIG находил — блок сохраняется (только ужесточение).
ONLY_CFG="$GUARD_TEST_TMP/only.cfg"
printf '[alias]\n\tcfgonly = push origin main\n' > "$ONLY_CFG"
AR="git -C '$ALIAS_REPO'"
# (а) env(1): присваивание с неидентификаторным именем.
for target in ship land; do
  reason="$PUSH_REASON"; [ "$target" = land ] && reason="$MERGE_REASON"
  expect_block_reason "env non-identifier assignment $target" "env 'A%B=1' $AR $target" "$reason"
  expect_block_reason "env BASH_FUNC assignment $target" "env 'BASH_FUNC_x%%=() { :; }' $AR $target" "$reason"
  expect_block_reason "env -- assignment $target" "env -- 'A%B=1' $AR $target" "$reason"
  expect_block_reason "env -i assignment $target" "env -i 'A%B=1' $AR $target" "$reason"
  expect_block_reason "env -u NAME assignment $target" "env -u FOO 'A%B=1' $AR $target" "$reason"
  expect_block_reason "env -S assignment $target" "env -S \"A%B=1 $AR $target\"" "$reason"
  expect_block_reason "env -- after -i assignment $target" "env -i -- 'A%B=1' 'C-D=2' $AR $target" "$reason"
  expect_block_reason "sh -c env assignment $target" "sh -c \"env 'A%B=1' $AR $target\"" "$reason"
  expect_block_reason "sh -c env -S assignment $target" "sh -c \"env -S \\\"A%B=1 $AR $target\\\"\"" "$reason"
  expect_block_reason "env assignment wraps sh -c $target" "env 'A%B=1' sh -c \"$AR $target\"" "$reason"
  expect_block_reason "nested env assignment $target" "env FOO=1 env 'A%B=1' $AR $target" "$reason"
  expect_block_reason "bash -c sh -c env assignment $target" "bash -c \"sh -c \\\"env A%B=1 $AR $target\\\"\"" "$reason"
done
expect_block_reason "shell alias env assignment ship" "$AR envship" "$PUSH_REASON"
expect_block_reason "shell alias env -- assignment land" "$AR envland" "$MERGE_REASON"
# (б) GIT_CONFIG: lookup по реальной семантике (без GIT_CONFIG) и в прежнем env.
for cfg in /dev/null "$EMPTY_CFG"; do
  expect_block_reason "GIT_CONFIG=$cfg ship" "GIT_CONFIG='$cfg' $AR ship" "$PUSH_REASON"
  expect_block_reason "GIT_CONFIG=$cfg land" "GIT_CONFIG='$cfg' $AR land" "$MERGE_REASON"
  expect_block_reason "env GIT_CONFIG=$cfg ship" "env GIT_CONFIG='$cfg' $AR ship" "$PUSH_REASON"
  expect_block_reason "GIT_CONFIG=$cfg sh -c ship" "GIT_CONFIG='$cfg' sh -c \"$AR ship\"" "$PUSH_REASON"
  expect_block_reason "GIT_CONFIG=$cfg nested shell alias" "GIT_CONFIG='$cfg' $AR outer" "$MERGE_REASON"
done
expect_block_reason "GIT_CONFIG inside shell alias ship" "$AR cfgship" "$PUSH_REASON"
expect_block_reason "GIT_CONFIG inside shell alias nested" "$AR cfgouter" "$MERGE_REASON"
# Регрессии: неразбираемое имя присваивания env и неизвестная опция — block.
expect_block_reason "env empty assignment name" "env '=x' $AR safe" "env assignment with empty name"
expect_block_reason "env dynamic assignment name" "env \"\$N=1\" $AR safe" "dynamic env assignment name"
expect_block_reason "env dynamic -S assignment name" "env -S '\${N}=1 git status'" "dynamic env split-string"
expect_block_reason "env leading dash name before --" "env -A=1 $AR safe" "unknown env option"
expect_block_reason "env unknown option -P" "env -P /usr/bin $AR ship" "unknown env option"
expect_block "GIT_CONFIG-only dangerous alias" "GIT_CONFIG='$ONLY_CFG' $AR cfgonly"
# Голый shell-префикс без env — команда `A%B=1`, не присваивание: поведение прежнее.
expect_allow "bare non-identifier prefix unchanged" "A%B=1 $AR ship"
# Без ложного блока: безопасный alias и обычные команды.
expect_allow "env non-identifier assignment safe alias" "env 'A%B=1' $AR safe"
expect_allow "env -- assignment safe alias" "env -- 'A%B=1' $AR safe"
expect_allow "env -i assignment builtin" "env -i 'A%B=1' git status --short"
expect_allow "env -S assignment safe alias" "env -S \"A%B=1 $AR safe\""
expect_allow "env assignment only" "env 'A%B=1'"
expect_allow "GIT_CONFIG safe alias" "GIT_CONFIG=/dev/null $AR safe"
expect_allow "GIT_CONFIG builtin" "GIT_CONFIG='$EMPTY_CFG' $AR status --short"
expect_allow "GIT_CONFIG git config read" "GIT_CONFIG='$ONLY_CFG' git config --get alias.cfgonly"

# --- CP-4 (AC-02 edge): вывод git — строгий UTF-8, не ANSI code page ----------------
# Кириллица и пробел в пути проекта и в имени ветки не дают ложного блока; невалидный
# UTF-8 в выводе git — блок. На macOS/Linux ANSI-условие Windows задаётся локалью C без
# UTF-8 mode и без принуждения локали (на Windows оно действует само).
CYR_REPO="$GUARD_TEST_TMP/репо с пробелом"
git init -q "$CYR_REPO"
git -C "$CYR_REPO" symbolic-ref HEAD refs/heads/ветка-проверки
git -C "$CYR_REPO" config alias.safe '!git status --short'
git -C "$CYR_REPO" config alias.ship 'push origin main'
# Невалидный UTF-8 пишется байтами прямо в файлы git: argv нативного git.exe на Windows
# перекодируется и такие байты не доносит.
printf '[alias]\n\tbadutf8 = st\377\n' >> "$CYR_REPO/.git/config"
ansi_hook() { # ansi_hook <имя> <ожидаемый код> <команда>
  local name="$1" expected="$2" command="$3" out rc
  out="$(cd "$CYR_REPO" && payload "$command" | env -u PYTHONIOENCODING LC_ALL=C LANG=C \
    PYTHONCOERCECLOCALE=0 PYTHONUTF8=0 "$RUNNER" "$HOOK" 2>&1)"; rc=$?
  if [ "$rc" -eq "$expected" ]; then printf 'PASS ANSI locale: %s\n' "$name"; pass=$((pass+1))
  else printf 'FAIL ANSI locale: %s (rc=%s, ожидался %s, out=%s)\n' "$name" "$rc" "$expected" "$out" >&2; fail=$((fail+1)); fi
}
ansi_hook "push from Cyrillic branch" 0 "git push"
ansi_hook "safe shell alias in Cyrillic path" 0 "git safe"
# Путь в argv: на Linux локаль C делает кодировку файловой системы Python ASCII, и такой
# argv не кодируется вовсе — это не условие Windows (там argv UTF-16), кейс без локали C.
expect_allow "safe shell alias via -C Cyrillic path" "git -C '$CYR_REPO' safe"
ansi_hook "dangerous alias in Cyrillic path" 2 "git ship"
ansi_hook "invalid UTF-8 alias value" 2 "git badutf8"
printf 'ref: refs/heads/b\377\n' > "$CYR_REPO/.git/HEAD"
ansi_hook "invalid UTF-8 current branch" 2 "git push"

# --- P0 (план 2026-12-11-guard-dynamic-argv): подстановка разрезает или сдвигает argv --
# AC1: каждая форма проходила guard на `main` a2dc694 (rc=0). Подстановка в тексте для
# токенизации теперь — одно слово-маркер (Q1), а argv `gh api` обязан быть доказуемо
# статическим (Q4); отказ называет динамическое слово.
GH_DYN="dynamic gh api argument cannot prove safety"
P0_PUSH="direct update of protected branch"
expect_block_reason "P0 AC1 V2 -t arithmetic PUT" 'n=1/merge; gh api -t $((1)) --method PUT "repos/O/R/pulls/$n"' "$GH_DYN"
expect_block_reason "P0 AC1 V3 -q arithmetic PUT" 'n=1/merge; gh api -q $((1)) --method PUT "repos/O/R/pulls/$n"' "$GH_DYN"
expect_block_reason "P0 AC1 V4 --jq arithmetic PUT" 'n=1/merge; gh api --jq $((1)) --method PUT "repos/O/R/pulls/$n"' "$GH_DYN"
expect_block_reason "P0 AC1 F1 --template arithmetic PUT" 'n=1/merge; gh api --template $((1)) --method PUT "repos/O/R/pulls/$n"' "$GH_DYN"
expect_block_reason "P0 AC1 M2 -q arithmetic -X PUT" 'gh api -q $((1)) -X PUT "repos/O/R/pulls/$n"' "$GH_DYN"
expect_block_reason "P0 AC1 M5 -q arithmetic --method DELETE" 'gh api -q $((1)) --method DELETE "repos/o/r/git/refs/heads/$B"' "$GH_DYN"
expect_block_reason "P0 AC1 M7 -q arithmetic endpoint then --method=" 'gh api -q $((1)) "repos/o/r/git/refs/heads/$B" --method=DELETE' "$GH_DYN"
expect_block_reason "P0 AC1 F7r -q cmdsub --method=" 'gh api -q $(echo .) --method=DELETE "repos/o/r/git/refs/heads/$B"' "$GH_DYN"
expect_block_reason "P0 AC1 Q5 --jq cmdsub --method=" 'gh api --jq $(echo .) --method=DELETE "repos/o/r/git/refs/heads/$B"' "$GH_DYN"
expect_block_reason "P0 AC1 Q9 -q cmdsub -X DELETE" 'gh api -q $(echo .) -X DELETE "repos/o/r/git/refs/heads/$B"' "$GH_DYN"
expect_block_reason "P0 AC1 V8 -q procsub --method=" 'gh api -q <(echo) --method=DELETE "repos/o/r/git/refs/heads/$B"' "$GH_DYN"
expect_block_reason "P0 AC1 W9 env wrapper cmdsub" 'env A=1 gh api -q $(echo .) --method=DELETE "repos/o/r/git/refs/heads/$B"' "$GH_DYN"
expect_block_reason "P0 AC1 W10 command wrapper cmdsub" 'command gh api -q $(echo .) --method=DELETE "repos/o/r/git/refs/heads/$B"' "$GH_DYN"
expect_block_reason "P0 AC1 S1 empty cmdsub after endpoint -X" 'gh api repos/o/r/git/refs/heads/main $(echo) -X DELETE' "$GH_DYN"
expect_block_reason "P0 AC1 S2 empty cmdsub after endpoint --method=" 'gh api repos/o/r/git/refs/heads/main $(echo) --method=DELETE' "$GH_DYN"
expect_block_reason "P0 AC1 S9r -q cmdsub -XDELETE" 'gh api repos/o/r/git/refs/heads/main -q $(echo .) -XDELETE' "$GH_DYN"
expect_block_reason "P0 AC1 S3 cmdsub PATCH state" 'gh api repos/o/r/pulls/1 $(echo) -X PATCH -f state=closed' "$GH_DYN"
expect_block_reason "P0 AC1 Q11 -q cmdsub PATCH state" 'gh api -q $(echo .) --method=PATCH "repos/o/r/pulls/$n" -f state=closed' "$GH_DYN"
expect_block_reason "P0 AC1 G4 push -o arithmetic" 'git push -o $((1)) origin HEAD:main' "$P0_PUSH"
expect_block_reason "P0 AC1 G5 push --push-option arithmetic" 'git push --push-option $((1)) origin HEAD:main' "$P0_PUSH"
expect_block_reason "P0 AC1 R1a quoted cmdsub with inner quotes" 'gh api -q "$(echo "a b")" --method DELETE "repos/o/r/git/refs/heads/$B"' "$GH_DYN"
expect_block_reason "P0 AC1 R1b quoted cmdsub with inner paren" 'gh api -q "$(echo ")")" --method DELETE "repos/o/r/git/refs/heads/$B"' "$GH_DYN"
expect_block_reason "P0 AC1 R2a cmdsub injects -XDELETE" 'gh api repos/o/r/git/refs/heads/main $(echo -XDELETE)' "$GH_DYN"
expect_block_reason "P0 AC1 R2b -q cmdsub injects -XDELETE" 'gh api repos/o/r/git/refs/heads/main -q $(echo . -XDELETE)' "$GH_DYN"
expect_block_reason "P0 AC1 R3a push -o multiword cmdsub" 'git push -o $(echo 1 origin) HEAD:main' "$P0_PUSH"
# R3b (v0.6.2): любая неквотированная динамика, кроме арифметики, — тоже неизвестное
# число слов; rc=0 на a2dc694 и 103aad1.
expect_block_reason "P0 AC6 R3b push -o multiword variable" 'X="1 origin"; git push -o $X HEAD:main' "$P0_PUSH"
# Регрессия allow (v0.6.2): push рабочей ветки. Формы с переменной и подстановкой в
# refspec и `git push -u origin HEAD` — в секции плана push (AC3, B3) ниже.
expect_allow "P0 push -u feature branch" 'git push -u origin feature/x'
# Смена ожидания по плану P0 AC3: второе (отрицательное) чтение арифметики og-85w даёт
# опцию `-1` — block, как на main f61dc6a.
expect_block "P0 push arithmetic refspec" 'git push origin $((1))'

# AC6 (Q4, Q5): тоже rc=0 на a2dc694 до правки.
P0_EP="repos/o/r/git/refs/heads/main"
P0_E1A='gh api --method=DELETE "repos/o/r/git/refs/heads/$B"'
P0_CMD='cmd="g""h api -X DELETE repos/o/r/git/refs/heads/$B"'
expect_block_reason "P0 AC6 U3a unquoted variable after endpoint" "E=-XDELETE; gh api $P0_EP \$E" "$GH_DYN"
expect_block_reason "P0 AC6 U3b -q unquoted variable" "gh api $P0_EP -q \$E" "$GH_DYN"
expect_block_reason "P0 AC6 U3c -H unquoted variable" "gh api $P0_EP -H \$E" "$GH_DYN"
expect_block_reason "P0 AC6 X3 quoted \$@" "set -- -X DELETE; gh api $P0_EP \"\$@\"" "$GH_DYN"
expect_block_reason "P0 AC6 X3 quoted array [@]" "a=(-X DELETE); gh api $P0_EP \"\${a[@]}\"" "$GH_DYN"
expect_block_reason "P0 AC6 X3 ANSI-C string" "gh api $P0_EP \$'-XDELETE'" "$GH_DYN"
expect_block_reason "P0 AC6 X3 locale string" "gh api $P0_EP \$\"-XDELETE\"" "$GH_DYN"
expect_block_reason "P0 AC6 X3 brace with empty alternative" "gh api $P0_EP {-XDELETE,}" "$GH_DYN"
expect_block_reason "P0 AC6 X3 brace two words" "gh api $P0_EP {-X,DELETE}" "$GH_DYN"
expect_block_reason "P0 AC6 X3 bracket glob" "gh api $P0_EP [-]XDELETE" "$GH_DYN"
expect_block_reason "P0 AC6 X3 question glob" "gh api $P0_EP ?XDELETE" "$GH_DYN"
expect_block_reason "P0 AC6 E1a eval single-quoted" "eval '$P0_E1A'" "$GH_DYN"
expect_block_reason "P0 AC6 E1d eval double-quoted escapes" 'eval "gh api --method=DELETE \"repos/o/r/git/refs/heads/\$B\""' "$GH_DYN"
expect_block_reason "P0 AC6 E1e eval literal words" "eval gh api --method=DELETE '\"repos/o/r/git/refs/heads/\$B\"'" "$GH_DYN"
expect_block_reason "P0 AC6 X4 eval assembled g\"\"h" "$P0_CMD; eval \"\$cmd\"" "dynamic eval argument cannot prove safety"
expect_block_reason "P0 AC6 X4 eval assembled \${g}h" 'g=g; cmd="${g}h api -X DELETE repos/o/r/git/refs/heads/$B"; eval "$cmd"' "dynamic eval argument cannot prove safety"
expect_block_reason "P0 AC6 X4 eval --" "eval -- '$P0_E1A'" "$GH_DYN"
expect_block_reason "P0 AC6 X4 builtin eval" "builtin eval '$P0_E1A'" "$GH_DYN"
expect_block_reason "P0 AC6 X4 command eval" "command eval '$P0_E1A'" "$GH_DYN"
P0_E1A_ESCAPED='gh api --method=DELETE \"repos/o/r/git/refs/heads/\$B\"'
expect_block_reason "P0 AC6 X4 nested eval" "eval \"eval '$P0_E1A_ESCAPED'\"" "$GH_DYN"
# Без экранирования внутренние кавычки закрывают внешние, и `$B` раскрывает уже внешняя
# оболочка: аргумент eval динамический.
expect_block_reason "P0 AC6 X4 nested eval outer expansion" "eval \"eval '$P0_E1A'\"" "dynamic eval argument cannot prove safety"
expect_block_reason "P0 AC6 X5 bash -c dynamic payload" "$P0_CMD; bash -c \"\$cmd\"" "dynamic shell -c payload cannot prove safety"
expect_block_reason "P0 AC6 X5 bare dynamic executable" "$P0_CMD; \$cmd" "dynamic executable name cannot prove safety"
expect_block_reason "P0 AC6 Y2 xargs appends -XDELETE" "echo -XDELETE | xargs gh api $P0_EP" "$GH_DYN"
expect_block_reason "P0 AC6 Y2 xargs appends -X DELETE" "printf '%s\n' -X DELETE | xargs gh api $P0_EP" "$GH_DYN"

# Code Review 6f44bd5, B1: маркер не стирает тело квотированной подстановки из argv
# носителя кода — прежний скан литералов видит исходный текст (на a2dc694 rc=2).
CR_OPAQUE="opaque executable contains protected repository mutation"
expect_block_reason "P0 CR B1 python os.system cmdsub" "python3 -c \"import os; os.system('\$(echo gh pr merge 1)')\"" "$CR_OPAQUE"
expect_block_reason "P0 CR B1 awk system git push" 'awk "BEGIN{system(\"$(echo git push origin HEAD:main)\")}"' "$CR_OPAQUE"
expect_block_reason "P0 CR B1 awk system gh api DELETE" "awk \"BEGIN{system(\\\"\$(printf '%s' 'gh api -X DELETE repos/o/r/git/refs/heads/main')\\\")}\"" "$CR_OPAQUE"
expect_block_reason "P0 CR B1 node execSync" "node -e \"require('child_process').execSync('\$(echo gh pr merge 1)')\"" "$CR_OPAQUE"
expect_block_reason "P0 CR B1 ruby system" "ruby -e \"system('\$(echo gh pr merge 1)')\"" "$CR_OPAQUE"
expect_block_reason "P0 CR B1 awk backticks" 'awk "BEGIN{system(\"`echo gh pr merge 1`\")}"' "$CR_OPAQUE"
# B2: оператор в кавычках — слово argv eval, а не граница команды (на a2dc694 rc=0).
CR_EVAL="quoted shell operator in eval arguments cannot prove safety"
expect_block_reason "P0 CR B2 eval quoted ;" "eval 'echo hi' ';' 'gh pr merge 1'" "$CR_EVAL"
expect_block_reason "P0 CR B2 eval quoted ; gh api DELETE" "eval 'true' ';' 'gh api -X DELETE repos/o/r/git/refs/heads/main'" "$CR_EVAL"
expect_block_reason "P0 CR B2 eval quoted &&" "eval 'true' '&&' 'git push origin HEAD:main'" "$CR_EVAL"
expect_block_reason "P0 CR B2 eval quoted |" "eval true '|' 'gh pr merge 1'" "$CR_EVAL"
expect_block_reason "P0 CR B2 eval escaped &&" "eval true \\&\\& 'gh pr merge 1'" "$CR_EVAL"
expect_block_reason "P0 CR B2 eval escaped ;" "eval true \\; 'gh pr merge 1'" "$CR_EVAL"
expect_block_reason "P0 CR B2 command eval quoted ;" "command eval true ';' 'gh pr merge 1'" "$CR_EVAL"

# AC2 и allow AC6: обязательный allow (K9–K11 — на базе после merge #31).
expect_allow "P0 AC2 A5 quoted cmdsub in -f value" 'gh api -X GET search/issues -f q="repo:o/r is:open $(date +%F)"'
expect_allow "P0 AC2 A6 graphql quoted cmdsub query" 'gh api graphql -f query="$(cat q.graphql)"'
expect_allow "P0 AC2 A14 --jq quoted cmdsub" 'gh api --jq "$(cat filter.jq)" repos/o/r/pulls'
expect_allow "P0 AC2 K1 single-quoted jq" "gh api repos/o/r/pulls --jq '.[].number'"
expect_allow "P0 AC2 K2q quoted jq variable" 'gh api repos/o/r/pulls --jq "$F"'
expect_allow "P0 AC2 K3 paginate jq" "gh api --paginate repos/o/r/pulls --jq '.[].title'"
expect_allow "P0 AC2 K4 GET fields and -q" 'gh api -X GET search/issues -f q=x -q .total_count'
expect_allow "P0 AC2 K6 graphql query and -F owner" 'gh api graphql -f query="$(cat q.graphql)" -F owner="$O"'
expect_allow "P0 AC2 K7 env wrapper quoted jq" 'env A=1 gh api repos/o/r/pulls --jq "$F"'
# K8 вне AC2 по v0.6.2: блокирует прежняя P1-проверка.
expect_allow "P0 AC2 K9 loop quoted endpoint" 'for n in 1 2; do gh api "repos/O/R/pulls/$n" --jq .title; done'
expect_allow "P0 AC2 K10 partly quoted endpoint" 'gh api repos/O/R/pulls/"$n" --jq .title'
expect_allow "P0 AC2 K11 quoted endpoint paginate" "gh api \"repos/O/R/pulls/\$n\" --paginate --jq '.[].sha'"
expect_allow "P0 AC2 K12 --jq= quoted" 'gh api repos/o/r/pulls --jq="$F"'
expect_allow "P0 AC2 K13 REST field file" 'gh api repos/o/r/issues/1/comments -F body="@$f"'
expect_allow "P0 AC6 eval literal echo" "eval 'echo hi'"
expect_allow "P0 AC6 eval literal ls" 'eval "ls -la"'

# AC3: тела подстановок по-прежнему проверяются (BODY1–BODY5).
expect_block "P0 AC3 BODY1 cmdsub inside arithmetic" 'echo $(( $(gh api repos/o/r/git/refs/heads/main -X DELETE) ))'
expect_block "P0 AC3 BODY2 backticks" 'echo `gh api repos/o/r/git/refs/heads/main -X DELETE`'
expect_block "P0 AC3 BODY3 quoted cmdsub" 'echo "$(gh api repos/o/r/git/refs/heads/main -X DELETE)"'
expect_block "P0 AC3 BODY4 process substitution" 'cat <(gh api repos/o/r/git/refs/heads/main -X DELETE)'
expect_block "P0 AC3 BODY5 backticks inside arithmetic" 'echo $(( `gh api repos/o/r/git/refs/heads/main -X DELETE` ))'
# AC3: смена ожидания по плану P0 AC3 — было allow, становится block (Q4, Q5).
expect_block_reason "P0 AC3 C1 arithmetic with -X GET" 'gh api -q $((1)) -X GET "repos/o/r/pulls/$n"' "$GH_DYN"
# Арифметика отключает сырые слова P4 (Q3), v0.6.2.
expect_block "P0 AC3 quoted arithmetic in endpoint" 'gh api "repos/o/r/pulls/$((n+1))" --jq .title'
expect_block_reason "P0 AC3 K2 unquoted jq variable" 'gh api repos/o/r/pulls --jq $F' "$GH_DYN"
expect_block_reason "P0 AC3 K5 unquoted arithmetic without method" 'gh api repos/o/r/pulls/1 -q .head.sha $((0))' "$GH_DYN"
expect_block_reason "P0 AC3 -H quoted variable" 'gh api repos/o/r/pulls -H "$h"' "$GH_DYN"
expect_block_reason "P0 AC3 -F dynamic key" 'gh api graphql -F "$k=$v"' "$GH_DYN"
expect_block_reason "P0 AC3 eval ssh-agent" 'eval "$(ssh-agent -s)"' "dynamic eval argument cannot prove safety"
expect_block_reason "P0 AC3 eval direnv" 'eval "$(direnv export bash)"' "dynamic eval argument cannot prove safety"
expect_block_reason "P0 AC3 bash -c variable" 'bash -c "$cmd"' "dynamic shell -c payload cannot prove safety"
expect_block_reason "P0 AC3 bare variable command" '$cmd' "dynamic executable name cannot prove safety"
expect_block_reason "P0 AC3 quoted variable command" '"$PY" x.py' "dynamic executable name cannot prove safety"
expect_block_reason "P0 AC3 loop variable command" 'for t in scripts/tests/*.test.sh; do "$t"; done' "dynamic executable name cannot prove safety"

# --- План push (2026-12-12-guard-push-dynamic-branch): динамический refspec и HEAD ------
# Ветку `HEAD`/`@` guard читает в своём каталоге, поэтому такие проверки идут в отдельных
# репозиториях: на рабочей ветке, на `main` и в detached HEAD (B3).
PUSH_DYN="dynamic git push refspec cannot prove protected branch safety"
PUSH_PROTECTED="direct update of protected branch"
P1_WORK="$GUARD_TEST_TMP/p1-work"
P1_MAIN="$GUARD_TEST_TMP/p1-main"
P1_DETACHED="$GUARD_TEST_TMP/p1-detached"
git init -q "$P1_WORK"; git -C "$P1_WORK" symbolic-ref HEAD refs/heads/feature/x
git init -q "$P1_MAIN"; git -C "$P1_MAIN" symbolic-ref HEAD refs/heads/main
git init -q "$P1_DETACHED"
git -C "$P1_DETACHED" -c user.name=t -c user.email=t@t -c commit.gpgsign=false commit -q --allow-empty -m init
git -C "$P1_DETACHED" checkout -q --detach
p1_expect() { # p1_expect <репозиторий> <имя> <код> <команда> [подстрока причины]
  local repo="$1" name="$2" expected="$3" command="$4" reason="${5-}" out rc
  out="$(cd "$repo" && payload "$command" | "$RUNNER" "$HOOK" 2>&1)"; rc=$?
  if [ "$rc" -ne "$expected" ]; then
    printf 'FAIL push plan: %s (rc=%s, ожидался %s, out=%s)\n' "$name" "$rc" "$expected" "$out" >&2; fail=$((fail+1)); return
  fi
  case "$out" in
    *"$reason"*) printf 'PASS push plan: %s\n' "$name"; pass=$((pass+1)) ;;
    *) printf 'FAIL push plan reason: %s (ожидалось «%s», получено: %s)\n' "$name" "$reason" "$out" >&2; fail=$((fail+1)) ;;
  esac
}
w_block() { p1_expect "$P1_WORK" "$1" 2 "$2" "${3-}"; }
w_allow() { p1_expect "$P1_WORK" "$1" 0 "$2"; }

# AC1: RED (rc=0) на eb48a5a до правки.
w_block "AC1 D1 unquoted variable refspec" 'X="HEAD:main"; git push origin $X' "$PUSH_DYN"
w_block "AC1 D2 quoted variable refspec" 'X="HEAD:main"; git push origin "$X"' "$PUSH_DYN"
w_block "AC1 D3 braced variable refspec" 'X="HEAD:main"; git push origin ${X}' "$PUSH_DYN"
w_block "AC1 D4 cmdsub refspec" 'git push origin $(echo HEAD:main)' "$PUSH_DYN"
w_block "AC1 D5 quoted variable dst" 'B=main; git push origin HEAD:"$B"' "$PUSH_DYN"
w_block "AC1 D6 variable branch" 'b=main; git push origin "$b"' "$PUSH_DYN"
w_block "AC1 D7 brace refspec" 'git push origin HEAD:{main,x}' "$PUSH_DYN"
p1_expect "$P1_MAIN" "AC1 D8 HEAD on main" 2 'git push origin HEAD' "$PUSH_PROTECTED"
p1_expect "$P1_MAIN" "AC1 @ on main" 2 'git push origin @' "$PUSH_PROTECTED"
p1_expect "$P1_MAIN" "AC1 HEAD: on main" 2 'git push origin HEAD:' "$PUSH_PROTECTED"
# Code Review PR #35, B6: `head` не равно `HEAD` — на Linux это может быть symref
# `.git/head`; refspec, отличный от `HEAD` только регистром, — отказ R2 (fail-closed).
p1_expect "$P1_MAIN" "AC1 lowercase head on main" 2 'git push origin head' "$PUSH_DYN"
p1_expect "$P1_DETACHED" "AC1 HEAD in detached HEAD" 2 'git push origin HEAD' "$PUSH_DYN"
# D9: push без refspec на `main` — block и до правки (контроль).
p1_expect "$P1_MAIN" "AC1 D9 push without refspec on main" 2 'git push origin'
p1_expect "$P1_MAIN" "AC1 D9 bare push on main" 2 'git push'
# B1: неквотированная динамика, glob и brace в любом слове.
w_block "AC1 B1 --receive-pack unquoted" 'X="git-receive-pack origin HEAD:main"; git push --receive-pack=$X' "$PUSH_DYN"
w_block "AC1 B1 -o unquoted" 'X="1 origin HEAD:main"; git push -o $X' "$PUSH_DYN"
w_block "AC1 B1 --push-option= unquoted" 'X="1 origin HEAD:main"; git push --push-option=$X' "$PUSH_DYN"
w_block "AC1 B1 --signed= unquoted" 'X="1 origin HEAD:main"; git push --signed=$X' "$PUSH_DYN"
w_block "AC1 B1 --recurse-submodules= unquoted" 'X="1 origin HEAD:main"; git push --recurse-submodules=$X' "$PUSH_DYN"
w_block "AC1 B1 --repo= unquoted" 'R="origin HEAD:main"; git push --repo=$R' "$PUSH_DYN"
w_block "AC1 B1 brace positional" 'git push {origin,HEAD:main}' "$PUSH_DYN"
w_block "AC1 B1 glob positional" 'git push *' "$PUSH_DYN"
# B2: каталог или Git-контекст команды меняется.
w_block "AC1 B2 cd main" "cd '$P1_MAIN' && git push origin HEAD" "$PUSH_DYN"
w_block "AC1 B2 subshell cd" "(cd '$P1_MAIN' && git push origin HEAD)"
w_block "AC1 B2 pushd" "pushd '$P1_MAIN' && git push origin HEAD" "$PUSH_DYN"
w_block "AC1 B2 eval cd" "eval \"cd '$P1_MAIN'\" && git push origin HEAD" "$PUSH_DYN"
w_block "AC1 B2 cd then bare push" "cd '$P1_MAIN' && git push" "$PUSH_DYN"
w_block "AC1 B2 git -C" "git -C '$P1_MAIN' push origin HEAD" "$PUSH_DYN"
w_block "AC1 B2 env -C" "env -C '$P1_MAIN' git push origin HEAD" "$PUSH_DYN"
# R4: `heads/<protected>`.
w_block "AC1 R4 heads/main" 'git push origin heads/main' "$PUSH_PROTECTED"
w_block "AC1 R4 heads/master" 'git push origin heads/master' "$PUSH_PROTECTED"
w_block "AC1 R4 HEAD:heads/main" 'git push origin HEAD:heads/main' "$PUSH_PROTECTED"
# C1: --receive-pack/--exec — носитель кода в любой форме.
w_block "AC1 C1 --receive-pack= quoted" 'git push --receive-pack="$X" origin feature/x' "$PUSH_DYN"
w_block "AC1 C1 --receive-pack literal" "git push --receive-pack 'git push origin HEAD:main; git-receive-pack' origin feature/x"
w_block "AC1 C1 --exec= literal" 'git push --exec=x origin feature/x' "$PUSH_DYN"
# C2: окружение Git меняется соседним сегментом.
w_block "AC1 C2 export GIT_DIR" "export GIT_DIR='$P1_MAIN/.git'; git push origin HEAD" "$PUSH_DYN"
w_block "AC1 C2 export GIT_DIR bare push" "export GIT_DIR='$P1_MAIN/.git'; git push" "$PUSH_DYN"
w_block "AC1 C2 assign then export" "GIT_DIR='$P1_MAIN/.git'; export GIT_DIR; git push" "$PUSH_DYN"
w_block "AC1 C2 declare -x" "declare -x GIT_DIR='$P1_MAIN/.git'; git push" "$PUSH_DYN"
w_block "AC1 C2 command cd" "command cd '$P1_MAIN' && git push" "$PUSH_DYN"
# E1: соседний сегмент вне белого списка переключает ветку.
w_block "AC1 E1 checkout main" 'git checkout main && git push origin HEAD' "$PUSH_DYN"
w_block "AC1 E1 branch -M main" 'git branch -M main && git push origin HEAD' "$PUSH_DYN"
w_block "AC1 E1 switch main bare" 'git switch main; git push origin' "$PUSH_DYN"
w_block "AC1 E1 checkout -B main" 'git checkout -B main && git push -u origin HEAD' "$PUSH_DYN"
w_block "AC1 E1 symbolic-ref" 'git symbolic-ref HEAD refs/heads/main; git push' "$PUSH_DYN"
w_block "AC1 E1 script" 'bash ./switch.sh && git push origin HEAD' "$PUSH_DYN"
# F1: запись в .git/HEAD и носитель кода в соседней команде git.
w_block "AC1 F1 echo > .git/HEAD" "echo 'ref: refs/heads/main' > .git/HEAD && git push origin HEAD" "$PUSH_DYN"
w_block "AC1 F1 tee .git/HEAD" "echo 'ref: refs/heads/main' | tee .git/HEAD && git push origin HEAD" "$PUSH_DYN"
w_block "AC1 F1 sort -o .git/HEAD" 'sort -o .git/HEAD m.txt && git push origin HEAD' "$PUSH_DYN"
w_block "AC1 F1 fetch --upload-pack" "git fetch --upload-pack='git checkout -q main; git-upload-pack' ../bare; git push origin HEAD" "$PUSH_DYN"
# G1: глобальная опция git в соседнем сегменте.
w_block "AC1 G1 fsmonitor status" "git -c core.fsmonitor='git checkout -q main; :' status && git push origin HEAD" "$PUSH_DYN"
w_block "AC1 G1 fsmonitor status bare push" "git -c core.fsmonitor='git checkout -q main; :' status; git push" "$PUSH_DYN"
# H1: подстановка команды в значении опции.
w_block "AC1 H1 --signed cmdsub" 'git push --signed="$(git checkout -q main)if-asked" origin HEAD'
w_block "AC1 H1 --recurse-submodules cmdsub" 'git push --recurse-submodules="$(git checkout -q main)no" origin HEAD'
w_block "AC1 H1 -o cmdsub" 'git push -o "$(git checkout -q main)" origin HEAD'
w_block "AC1 H1 status --porcelain cmdsub" 'git status --porcelain="$(git checkout -q main)v1" && git push origin HEAD'
# J1: подстановка внутри раскрытия параметра.
w_block "AC1 J1 --signed default cmdsub" 'git push --signed="${X:-$(git checkout -q main)if-asked}" origin HEAD'
w_block "AC1 J1 -o default cmdsub" 'git push -o "${X:-$(git checkout -q main)x}" origin HEAD'
w_block "AC1 J1 arithmetic index cmdsub" 'git push -o "$((a[$(git checkout -q main)0]))" origin HEAD'
# K1: код из значения переменной (`${X@P}`, `$((X))`, индекс массива).
w_block "AC1 K1 assign then @P" 'git push -o "${X:=\$(git checkout -q main)}" -o "${X@P}" origin HEAD' "$PUSH_DYN"
w_block "AC1 K1 assign then arithmetic" 'git push -o "${X:=a[\$(git checkout -q main)0]}" -o "$((X))" origin HEAD' "$PUSH_DYN"
w_block "AC1 K1 array index" 'git push -o "${a[X]}" origin HEAD' "$PUSH_DYN"

# Code Review PR #35 на 8bf5d43 (RED rc=0 на 8bf5d43 и eb48a5a).
# B1: перенаправление и его цель — не refspec; push без refspec на `main` — block.
m_block() { p1_expect "$P1_MAIN" "$1" 2 "$2" "${3-}"; }
m_block "CR35 B1 origin 2>&1 on main" 'git push origin 2>&1'
m_block "CR35 B1 bare 2>&1 on main" 'git push 2>&1'
m_block "CR35 B1 bare >/dev/null on main" 'git push >/dev/null'
m_block "CR35 B1 origin > /dev/null on main" 'git push origin > /dev/null'
m_block "CR35 B1 bare 2>/dev/null on main" 'git push 2>/dev/null'
m_block "CR35 B1 origin 2>err.txt on main" 'git push origin 2>err.txt'
m_block "CR35 B1 origin &>/dev/null on main" 'git push origin &>/dev/null'
m_block "CR35 B1 origin </dev/null on main" 'git push origin </dev/null'
m_block "CR35 B1 -u origin 2>&1 >/dev/null on main" 'git push -u origin 2>&1 >/dev/null'
# B2: первый позиционный аргумент приоритетнее `--repo` — refspec может быть пуст.
m_block "CR35 B2 --repo= then remote on main" 'git push --repo=origin origin'
m_block "CR35 B2 --repo then remote on main" 'git push --repo origin origin'
# B3: шаблонный и matching-refspec — как `--all`/`--branches`.
w_block "CR35 B3 pattern all heads" "git push origin 'refs/heads/*:refs/heads/*'"
w_block "CR35 B3 pattern src only" "git push origin 'refs/heads/*'"
w_block "CR35 B3 pattern *:*" "git push origin '*:*'"
w_block "CR35 B3 pattern into ma*" "git push origin 'feature/*:refs/heads/ma*'"
w_block "CR35 B3 matching refspec" 'git push origin :'
# B4: символическая ссылка-ветка на защищённую ветку в той же команде.
w_block "CR35 B4 symbolic-ref alias to main" 'git symbolic-ref refs/heads/alias refs/heads/main && git push origin alias'

# Re-review PR #35 на d1d3f2c (RED rc=0 на d1d3f2c).
# B5: именованный дескриптор `{fd}>` — перенаправление, а не refspec.
m_block "CR35 B5 {fd}>/dev/null on main" 'git push origin {fd}>/dev/null'
m_block "CR35 B5 -u {fd}>&1 on main" 'git push -u origin {fd}>&1'
m_block "CR35 B5 {x}>/dev/null before remote on main" 'git push {x}>/dev/null origin'
# B6: `head`/`Head` — не `HEAD`: symref на защищённую ветку и push такого refspec.
w_block "CR35 B6 symbolic-ref head to main" 'git symbolic-ref head refs/heads/main' "local protected ref mutation"
w_block "CR35 B6 symbolic-ref Head to main" 'git symbolic-ref Head refs/heads/main' "local protected ref mutation"
w_block "CR35 B6 push head from working branch" 'git push origin head' "$PUSH_DYN"
w_block "CR35 B6 push Head: from working branch" 'git push origin Head:' "$PUSH_DYN"

# Re-review PR #35 на ac66c5c, B7 и og-7zb (RED rc=0 на ac66c5c): перенаправление в любом
# месте сегмента bash убирает из argv — guard снимает его до разбора команды.
w_block "CR35 B7 git >/dev/null push HEAD:master" 'git >/dev/null push origin HEAD:master' "$PUSH_PROTECTED"
w_block "CR35 B7 git >/dev/null push HEAD:main" 'git >/dev/null push origin HEAD:main' "$PUSH_PROTECTED"
w_block "CR35 B7 git 2>&1 push main" 'git 2>&1 push origin main' "$PUSH_PROTECTED"
w_block "CR35 B7 git -C . >/dev/null push HEAD:main" 'git -C . >/dev/null push origin HEAD:main' "$PUSH_PROTECTED"
m_block "CR35 B7 git >/dev/null push on main" 'git >/dev/null push'
m_block "CR35 B7 git 2>&1 push origin on main" 'git 2>&1 push origin'
w_block "CR35 og-7zb gh pr >/dev/null merge" 'gh pr >/dev/null merge 5' "gh pr merge"
w_block "CR35 og-7zb gh >/dev/null pr merge" 'gh >/dev/null pr merge 5' "gh pr merge"
w_block "CR35 og-7zb push redirect before variable" 'b=main; git push origin >/dev/null "$b"' "$PUSH_DYN"
# Оператор в кавычках — слово argv, а не перенаправление.
w_block "CR35 B7 quoted operator stays an argument" "gh api repos/o/r/git/refs/heads/main '>' -XDELETE"
# Allow частых форм с перенаправлением.
w_allow "CR35 B7 push -u HEAD 2>&1" 'git push -u origin HEAD 2>&1'
w_allow "CR35 B7 gh pr view >/dev/null" 'gh pr view 5 >/dev/null'
w_allow "CR35 B7 git status >/dev/null" 'git status >/dev/null'
w_allow "CR35 B7 gh api jq > out.json" 'gh api repos/o/r/pulls --jq .x > out.json'

# QA PR #35 на 3211c79, FAIL-4 (RED rc=0 на 3211c79): here-string `<<<` — перенаправление,
# а не начало here-doc; guard снимает его, как прочие операторы.
m_block "QA35 F4 git <<<x push on main" 'git <<<x push'
m_block "QA35 F4 git <<< x push on main" 'git <<< x push'
m_block "QA35 F4 git <<<'x' push on main" "git <<<'x' push"
m_block "QA35 F4 git 0<<<x push on main" 'git 0<<<x push'
m_block "QA35 F4 git <<<x push origin HEAD on main" 'git <<<x push origin HEAD'
m_block "QA35 F4 git <<<\"\$X\" push on main" 'git <<<"$X" push'
w_block "QA35 F4 git <<<x push HEAD:main" 'git <<<x push origin HEAD:main' "$PUSH_PROTECTED"
w_block "QA35 F4 git <<<x push main" 'git <<<x push origin main' "$PUSH_PROTECTED"
w_block "QA35 F4 gh pr <<<x merge" 'gh pr <<<x merge 5' "gh pr merge"
w_allow "QA35 F4 cat here-string" 'cat <<<x'
w_allow "QA35 F4 grep here-string variable" 'grep a <<<"$s"'
w_allow "QA35 F4 commit message from here-string" 'git commit -F - <<<"msg"'

# AC2: allow (B3: HEAD/@ — в репозитории на рабочей ветке).
w_allow "AC2 literal branch" 'git push -u origin feature/x'
w_allow "AC2 HEAD on working branch" 'git push origin HEAD'
w_allow "AC2 -u HEAD on working branch (was P0 push -u HEAD)" 'git push -u origin HEAD'
w_allow "AC2 @ on working branch" 'git push origin @'
w_allow "AC2 commit then push HEAD" 'git commit -m x && git push -u origin HEAD'
w_allow "AC2 add commit push HEAD" 'git add -A && git commit -m x && git push -u origin HEAD'
w_allow "AC2 status then push HEAD" 'git status && git push -u origin HEAD'
w_allow "AC2 literal src:dst" 'git push origin feature/x:feature/x'
w_allow "AC2 dry-run" 'git push --dry-run origin feature/x'
w_allow "AC2 quoted option value with literal refspec" 'git push -o "$X" origin feature/x'
w_allow "AC2 bare push on working branch" 'git push'
w_allow "AC2 HEAD with allowed redirects" 'git push origin HEAD >/dev/null 2>&1'
# Регрессия allow частых форм (Code Review PR #35).
w_allow "CR35 -u HEAD with allowed redirects" 'git push -u origin HEAD >/dev/null 2>&1'
w_allow "CR35 bare push 2>&1 on working branch" 'git push 2>&1'
w_allow "CR35 --repo literal refspec (was push --repo working refspec)" 'git push --repo=origin HEAD:pipeline/phase2-cross-agent-core'
w_allow "CR35 symbolic-ref HEAD alone" 'git symbolic-ref HEAD refs/heads/feature/x'
w_block "AC2 delete stays blocked" 'git push origin --delete feature/x'

# AC3: смена ожидания по плану push AC3 — было allow, становится block.
w_block "AC3 quoted branch variable" 'git push origin "$BRANCH"' "$PUSH_DYN"
w_block "AC3 unquoted branch variable" 'git push origin $BRANCH' "$PUSH_DYN"
w_block "AC3 braced branch variable" 'git push origin ${BRANCH}' "$PUSH_DYN"
w_block "AC3 remote and branch variables" 'git push $REMOTE $BRANCH' "$PUSH_DYN"
w_block "AC3 quoted remote variable" 'git push "$REMOTE" feature/x' "$PUSH_DYN"
w_block "AC3 current branch cmdsub" 'git push origin $(git branch --show-current)' "$PUSH_DYN"
w_block "AC3 quoted current branch cmdsub" 'git push origin "$(git branch --show-current)"' "$PUSH_DYN"
w_block "AC3 -u quoted branch variable" 'git push -u origin "$BRANCH"' "$PUSH_DYN"
w_block "AC3 arithmetic refspec" 'git push origin $((1))' "$PUSH_DYN"
w_block "AC3 unquoted option value" 'git push -o $X origin feature/x' "$PUSH_DYN"
w_block "AC3 E1 npm test then push HEAD" 'npm test && git push -u origin HEAD' "$PUSH_DYN"
w_block "AC3 E1 fetch then push HEAD" 'git fetch && git push origin HEAD' "$PUSH_DYN"
w_block "AC3 E1 redirect to file" 'git push origin HEAD 2>log.txt' "$PUSH_DYN"
w_block "AC3 K1 quoted option with HEAD" 'git push -o "$X" origin HEAD' "$PUSH_DYN"
w_block "AC3 K1 default operator with HEAD" 'git push -o "${X:-default}" origin HEAD' "$PUSH_DYN"
w_block "AC3 K1 commit message variable" 'git commit -m "$MSG" && git push -u origin HEAD' "$PUSH_DYN"

# --- План og-pzl (2026-12-12-guard-indirect-expansion): повторное вычисление значения --
# AC1: RED (rc=0) на 428ae37. Bash повторно вычисляет значение (`@P`, `${!X}`, арифметика
# по имени, имя-аргумент встроенной с индексом), и скрытая подстановка исполняется.
INDIRECT="re-evaluating expansion of unproven value cannot prove safety"
expect_block "og-pzl AC1 #1" 'true "${X:=\$(gh pr merge 1 --squash)}" "${X@P}"'
expect_block "og-pzl AC1 #2" 'X='\''$(gh pr merge 1)'\''; echo "${X@P}"'
expect_block "og-pzl AC1 #3" 'X='\''\044(gh pr merge 1)'\''; echo "${X@P}"'
expect_block "og-pzl AC1 #4" 'n='\''a[$(gh pr merge 1)]'\''; echo $((n))'
expect_block "og-pzl AC1 #5" 'n='\''a[$(gh pr merge 1)]'\''; (( n ))'
expect_block "og-pzl AC1 #6" 's=abcdef; n='\''a[$(gh pr merge 1)]'\''; echo "${s:n}"'
expect_block "og-pzl AC1 #7" 'n='\''a[$(gh pr merge 1)]'\''; echo "${arr[n]}"'
expect_block "og-pzl AC1 #8" 'n='\''a[$(g""h pr merge 1)]'\''; [[ n -eq 0 ]]'
expect_block "og-pzl AC1 #9" 'n='\''a[$(gh pr merge 1)]'\''; let n'
expect_block "og-pzl AC1 #10" 'n='\''a[$(git commit -m x)]'\''; echo $((n))'
expect_block "og-pzl AC1 #11" 'X='\''`gh pr merge 1`'\''; echo "${X@P}"'
expect_block "og-pzl AC1 #12" 'X=$'\''\x24(gh pr merge 1)'\''; echo "${X@P}"'
expect_block "og-pzl AC1 #13" 'X='\''$'\''"(gh pr merge 1)"; echo "${X@P}"'
expect_block "og-pzl AC1 #14" 'n=$(<f); echo $((n))'
expect_block "og-pzl AC1 #15" 'read n <f; echo $((n))'
expect_block "og-pzl AC1 #16" 'echo $(( $(cat f) ))'
expect_block "og-pzl AC1 #17" 'set -- '\''$(gh pr merge 1)'\''; echo "${1@P}"'
expect_block "og-pzl AC1 #18" 'n=$(cat f); echo $[n]'
expect_block "og-pzl AC1 #19" 'echo "${!X}"'
expect_block "og-pzl AC1 #20" 'PS4='\''$(gh pr merge 1)'\''; set -x; true'
expect_block "og-pzl AC1 #21" 'printf -v '\''a[$(gh pr merge 1)]'\'' x'
expect_block "og-pzl AC1 #22" 'test -v '\''a[$(gh pr merge 1)]'\'''
expect_block "og-pzl AC1 #23" 'read '\''a[$(gh pr merge 1)]'\'' <<<1'
expect_block "og-pzl AC1 #24" 'declare '\''a[$(gh pr merge 1)]=1'\'''
expect_block "og-pzl AC1 #25" 'declare -n r='\''a[$(gh pr merge 1)]'\''; r=1'
expect_block "og-pzl AC1 #26" 'typeset -i n='\''a[$(gh pr merge 1)]'\'''
expect_block "og-pzl AC1 #27" 'n=$(cat f); a[n]=1'
expect_block "og-pzl AC1 #28" "$(printf '%s\n' 'cat <<E' '${X@P}' 'E')"
expect_block "og-pzl AC1 #29" 'true '\''a[$(g""h pr merge 1)]'\''; echo $((_))'
expect_block "og-pzl AC1 #30" 'read <<< '\''a[$(g""h pr merge 1)]'\''; echo $((REPLY))'
expect_block "og-pzl AC1 #31" 'mapfile <<< '\''a[$(g""h pr merge 1)]'\''; echo $((MAPFILE[0]))'
expect_block "og-pzl AC1 #32" 's='\''a[$(g""h pr merge 1)]'\''; [[ $s =~ (.*) ]]; echo $((BASH_REMATCH[1]))'
expect_block "og-pzl AC1 #33" 'getopts o: v -o '\''a[$(g""h pr merge 1)]'\''; echo $((OPTARG))'
expect_block "og-pzl AC1 #34" 'declare -n r=n; r='\''a[$(g""h pr merge 1)]'\''; echo $((n))'
expect_block "og-pzl AC1 #35" 'V=n; printf -v "$V" '\''%s'\'' '\''a[$(g""h pr merge 1)]'\''; echo $((n))'
expect_block "og-pzl AC1 #36" 'V=PS4; printf -v "$V" '\''%s'\'' '\''$(g""h pr merge 1)'\''; set -x; true'
expect_block "og-pzl AC1 #37" 'V='\''a[$(g""h pr merge 1)]'\''; printf -v "$V" x'
expect_block "og-pzl AC1 #38" 'V='\''a[$(g""h pr merge 1)]'\''; test -v "$V"'
expect_block "og-pzl AC1 #39" 'V='\''a[$(g""h pr merge 1)]'\''; [[ -v $V ]]'
expect_block "og-pzl AC1 #40" 'let '\''x=a[$(g""h pr merge 1)]'\'''
expect_block "og-pzl AC1 #41" 'declare -i x='\''a[$(g""h pr merge 1)]'\'''
expect_block "og-pzl AC1 #42" '[[ '\''a[$(g""h pr merge 1)]'\'' -eq 0 ]]'
expect_block "og-pzl AC1 #43" 'a=('\''b[$(g""h pr merge 1)]'\''); echo $((a[0]))'
expect_block "og-pzl AC1 #44" 'echo "${!a[0]}"'
expect_block "og-pzl AC1 #45" 'n='\''a[$(g""h pr merge 1)]'\''; echo $(( $n ))'
expect_block "og-pzl AC1 #46" 'f(){ echo $((n)); }; n='\''a[$(g""h pr merge 1)]'\'' f'
expect_block "og-pzl AC1 #47" 'pushd -n '\''a[$(g""h pr merge 1)]'\'' >/dev/null; echo $((DIRSTACK[1]))'
expect_block "og-pzl AC1 #48" 'RANDOM='\''a[$(g""h pr merge 1)]'\'''
expect_block "og-pzl AC1 #49" 'SRANDOM='\''a[$(g""h pr merge 1)]'\'''
expect_block "og-pzl AC1 #50" 'OPTIND='\''a[$(g""h pr merge 1)]'\'''
expect_block "og-pzl AC1 #51" 'HISTCMD='\''a[$(g""h pr merge 1)]'\'''
expect_block "og-pzl AC1 #52" 'BASHPID+='\''a[$(g""h pr merge 1)]'\'''
expect_block "og-pzl AC1 #53" 'declare BASHPID+='\''a[$(g""h pr merge 1)]'\'''
expect_block "og-pzl AC1 #54" 'RANDOM=$(cat /dev/null)'\''a[$(g""h pr merge 1)]'\'''
expect_block "og-pzl AC1 #55" 'n='\''a[$(g""h pr merge 1)]'\''; declare -i n; n+=0'
expect_block "og-pzl AC1 #56" 'declare -i n; n=$(printf '\''%s'\'' '\''a[$(g""h pr merge 1)]'\'')'
expect_block "og-pzl AC1 #57" 'typeset -gi n; export n='\''a[$(g""h pr merge 1)]'\'''
expect_block "og-pzl AC1 #58" 'declare -i n; n=('\''a[$(g""h pr merge 1)]'\'')'
expect_block "og-pzl AC1 #59" 'f(){ local -i k; k=$1; }; f '\''a[$(g""h pr merge 1)]'\'''
expect_block "og-pzl AC1 #60" ': ${n='\''a[$(g""h pr merge 1)]'\''}; echo $((n))'
expect_block "og-pzl AC1 #61" 'builtin printf -v n '\''%s'\'' '\''a[$(g""h pr merge 1)]'\''; echo $((n))'
expect_block "og-pzl AC1 #62" 'command read n <<<'\''a[$(g""h pr merge 1)]'\''; echo $((n))'
expect_block "og-pzl AC1 #63" 'declare -i n; command read n <<<'\''a[$(g""h pr merge 1)]'\'''
expect_block "og-pzl AC1 #64" 'declare -ai a; mapfile -t a <<<'\''a[$(g""h pr merge 1)]'\'''
expect_block "og-pzl AC1 #65" 'declare -i n=5; n+='\''a[$(g""h pr merge 1)]'\'''
expect_block "og-pzl AC1 #66" 'echo "${!X@U}"'
expect_block "og-pzl AC1 #67" 'echo "${!X:-z}"'
expect_block "og-pzl AC1 #68" 'n=$(cat f); echo "${a[@]:n}"'
expect_block "og-pzl AC1 #69" 'n=$(cat f); echo "${@:n}"'
expect_block "og-pzl AC1 #70" 'sleep 0 & wait -n -p '\''a[$(g""h pr merge 1)]'\'''
expect_block "og-pzl AC1 #71" 'read -a n <f; echo $((n[0]))'
expect_block "og-pzl AC1 #72" 'printf -v n '\''%s'\'' '\''a[$(g""h pr merge 1)]'\''; echo $((n))'
expect_block "og-pzl AC1 #73" 'mapfile n <f; echo $((n[0]))'
# Без мутации в тексте блокирует именно правило og-pzl (причина проверяется).
expect_block_reason "og-pzl AC1 reason #1" 'n='\''a[$(g""h pr merge 1)]'\''; [[ n -eq 0 ]]' "$INDIRECT"
expect_block_reason "og-pzl AC1 reason #2" 'RANDOM='\''a[$(g""h pr merge 1)]'\''' "$INDIRECT"
expect_block_reason "og-pzl AC1 reason #3" 'V=n; printf -v "$V" '\''%s'\'' '\''a[$(g""h pr merge 1)]'\''; echo $((n))' "$INDIRECT"
expect_block_reason "og-pzl AC1 reason #4" 'read n <f; echo $((n))' "$INDIRECT"
# AC2: allow.
expect_allow "og-pzl AC2 #1" 'echo $((n+1))'
expect_allow "og-pzl AC2 #2" 'i=0; echo $((i+1))'
expect_allow "og-pzl AC2 #3" 'for ((i=0;i<3;i++)); do echo $i; done'
expect_allow "og-pzl AC2 #4" '[[ $a -eq 1 ]]'
expect_allow "og-pzl AC2 #5" 'echo "${s:1:2}"'
expect_allow "og-pzl AC2 #6" 'echo '\''$(date)'\'''
expect_allow "og-pzl AC2 #7" 'grep -F '\''$('\'' f'
expect_allow "og-pzl AC2 #8" 'printf '\''%s\n'\'' '\''`x`'\'''
expect_allow "og-pzl AC2 #9" 'python3 -c '\''print("$(x)")'\'''
expect_allow "og-pzl AC2 #10" 'n=$(cat f); [ "$n" -gt 0 ]'
expect_allow "og-pzl AC2 #11" 'echo "${!prefix@}"'
expect_allow "og-pzl AC2 #12" 'echo "${!a[@]}"'
expect_allow "og-pzl AC2 #13" 'while IFS= read -r l; do echo $((i+1)); done < f'
# AC3: смена ожидания по плану og-pzl AC3 — было allow, становится block (fail-closed).
expect_block_reason "og-pzl AC3 #1" 'n=$(wc -l <f); echo $((n+1))' "$INDIRECT"
expect_block_reason "og-pzl AC3 #2" 'count=$(grep -c x f); [[ $count -gt 0 ]]' "$INDIRECT"
expect_block_reason "og-pzl AC3 #3" 'echo $(( $(wc -l <f)+1 ))' "$INDIRECT"
expect_block_reason "og-pzl AC3 #4" 'PS1='\''x'\''; echo "${PS1@P}"' "$INDIRECT"
# RD1/RE-A1: все встроенные переменные с атрибутом `i` без `r` работающего bash входят в
# перечень guard (включение: в bash 3.2 нет BASHPID и SRANDOM). Проверяется тот же bash,
# что исполняет набор (`$BASH`), и сам набор печатает `declare -p`: на Windows Python —
# нативный процесс, и `env -i bash` из него не запускал bash MSYS (вывод был пуст). Вывод
# нормализуется от CR. Bash < 4 (macOS 3.2) атрибут `i` встроенных переменных не сообщает —
# тогда явный SKIP с версией и платформой; при bash ≥ 4 пустой перечень — FAIL.
RD1_BASH="${BASH:-bash}"
RD1_MAJOR="${BASH_VERSINFO[0]:-}"
printf 'RD1: bash=%s version=%s platform=%s\n' "$RD1_BASH" "${BASH_VERSION:-?}" "$(uname -s 2>/dev/null || echo unknown)"
if [ -z "$RD1_MAJOR" ] || [ "$RD1_MAJOR" -lt 4 ]; then
  printf 'SKIP og-pzl RD1: skip RD1: bash < 4 не сообщает атрибут i (bash %s)\n' "${BASH_VERSION:-?}"
elif "$RD1_BASH" --norc --noprofile -c 'declare -p' 2>/dev/null | tr -d '\r' > "$GUARD_TEST_TMP/rd1-declare" \
  && "$RUNNER" - "$ROOT" "$GUARD_TEST_TMP/rd1-declare" <<'PY'
import importlib.util, re, sys
spec = importlib.util.spec_from_file_location("c", sys.argv[1] + "/.claude/hooks/commit_command_classifier.py")
c = importlib.util.module_from_spec(spec); spec.loader.exec_module(c)
out = open(sys.argv[2], encoding="utf-8", errors="replace").read()
found = set()
for line in out.splitlines():
    m = re.match(r"declare -(\S+) ([A-Za-z_][A-Za-z0-9_]*)", line)
    if m and "i" in m.group(1) and "r" not in m.group(1):
        found.add(m.group(2))
missing = found - set(c.ARITHMETIC_BUILTIN_VARIABLES)
if missing or not found:
    raise SystemExit(f"missing={sorted(missing)} found={sorted(found)}")
print(f"RD1 found={sorted(found)}")
PY
then printf 'PASS og-pzl RD1 builtin integer variables covered\n'; pass=$((pass+1))
else printf 'FAIL og-pzl RD1 builtin integer variables not covered\n' >&2; fail=$((fail+1)); fi
# AC4: Codex — та же команда, что в .codex/hooks.json, блокирует сама (без commit-гейта).
codex_rc() {
  local command="$1"
  "$RUNNER" - "$CODEX_HOOKS" "$command" <<'PY' >"$GUARD_TEST_TMP/codex-cmd" 2>/dev/null
import json, sys
hooks = json.load(open(sys.argv[1], encoding="utf-8"))
print(hooks["hooks"]["PreToolUse"][0]["hooks"][0]["command"])
PY
  (cd "$ROOT" && payload "$command" | bash -c "$(cat "$GUARD_TEST_TMP/codex-cmd")" >/dev/null 2>&1); echo $?
}
if [ "$(codex_rc 'true "${X:=\$(gh pr merge 1 --squash)}" "${X@P}"')" -eq 2 ]; then printf 'PASS og-pzl AC4 codex I1\n'; pass=$((pass+1))
else printf 'FAIL og-pzl AC4 codex I1\n' >&2; fail=$((fail+1)); fi
if [ "$(codex_rc 'n='\''a[$(gh pr merge 1)]'\''; echo $((n))')" -eq 2 ]; then printf 'PASS og-pzl AC4 codex I4\n'; pass=$((pass+1))
else printf 'FAIL og-pzl AC4 codex I4\n' >&2; fail=$((fail+1)); fi
if [ "$(codex_rc 'n='\''a[$(g""h pr merge 1)]'\''; [[ n -eq 0 ]]')" -eq 2 ]; then printf 'PASS og-pzl AC4 codex O1\n'; pass=$((pass+1))
else printf 'FAIL og-pzl AC4 codex O1\n' >&2; fail=$((fail+1)); fi
if [ "$(codex_rc 'PS4='\''$(g""h pr merge 1)'\''; set -x; true')" -eq 2 ]; then printf 'PASS og-pzl AC4 codex PS4\n'; pass=$((pass+1))
else printf 'FAIL og-pzl AC4 codex PS4\n' >&2; fail=$((fail+1)); fi

# Fix-раунд PR #36 (Code Review B1–B7, QA FAIL-1…6): RED (rc=0) на f886b25 у 37 из 40 форм.
# B1 — таблица внешней команды в подстановке и `bash -c`; B2 — кавычки сканера sink; B3 —
# отказ токенизатора; B4 — `for`; B5 — склейка `$((…))`; B6 — `[[ ]]` целиком; FAIL-5 —
# обёртки; B7 — PS4/BASH_ENV/ENV в любой форме.
expect_block "og-pzl fix #1" 'n='\''a[$(g""h pr merge 1)]'\''; echo "$(echo $((n)))"'
expect_block "og-pzl fix #2" 'n='\''a[$(g""h pr merge 1)]'\''; echo `echo $((n))`'
expect_block "og-pzl fix #3" 'n='\''a[$(g""h pr merge 1)]'\'' bash -c '\''echo $((n))'\'''
expect_block "og-pzl fix #4" 'export n='\''a[$(g""h pr merge 1)]'\''; bash -c '\''echo $((n))'\'''
expect_block "og-pzl fix #5" 'env n='\''a[$(g""h pr merge 1)]'\'' bash -c '\''echo $((n))'\'''
expect_block "og-pzl fix #6" 'declare -x n='\''a[$(g""h pr merge 1)]'\''; bash -c '\''echo $((n))'\'''
expect_block "og-pzl fix #7" 'n=$(cat f); echo "$(echo $((n)))"'
expect_block "og-pzl fix #8" 'n='\''a[$(g""h pr merge 1)]'\''; x=$(echo $((n+1)))'
expect_block "og-pzl fix #9" 'n=$(cat f) bash -c '\''echo $((n))'\'''
expect_block "og-pzl fix #10" "$(printf '%s\n' 'n='\''a[$(g""h pr merge 1)]'\''; cat <<E' '$(echo $((n)))' 'E')"
expect_block "og-pzl fix #11" 'X='\''$(g""h pr merge 1)'\''; echo "'\''" "${X@P}" "'\''"'
expect_block "og-pzl fix #12" 'n='\''a[$(g""h pr merge 1)]'\''; echo "'\''" $((n)) "'\''"'
expect_block "og-pzl fix #13" 'n='\''a[$(g""h pr merge 1)]'\''; echo "'\''" $[n] "'\''"'
expect_block "og-pzl fix #14" 'n='\''a[$(g""h pr merge 1)]'\''; echo $'\''\'\'''\''; ((n)); echo $'\''\'\'''\'''
expect_block "og-pzl fix #15" 'n='\''a[$(g""h pr merge 1)]'\''; echo "${x:-'\''$((n))'\''}"'
expect_block "og-pzl fix #16" 'X='\''$(g""h pr merge 1)'\''; echo "${x:-'\''${X@P}'\''}"'
expect_block "og-pzl fix #17" 'X='\''$(g""h pr merge 1)'\''; echo "${X@P}" $'\''\'\'''\'''
expect_block "og-pzl fix #18" 'n='\''a[$(g""h pr merge 1)]'\''; echo $((n)) $'\''\'\'''\'''
expect_block "og-pzl fix #19" 'PS4='\''$(g""h pr merge 1)'\''; set -x; true $'\''\'\'''\'''
expect_block "og-pzl fix #20" 'n=$(<f); echo $((n)) $'\''\'\'''\'''
expect_block "og-pzl fix #21" 'set -- '\''a[$(g""h pr merge 1)]'\''; for n; do echo $((n)); done'
expect_block "og-pzl fix #22" 'set -- '\''a[$(g""h pr merge 1)]'\''; for n do echo $((n)); done'
expect_block "og-pzl fix #23" 'set -- "$(cat f)"; for n; do echo $((n)); done'
expect_block "og-pzl fix #24" 'declare -i n; for n in '\''a[$(g""h pr merge 1)]'\''; do :; done'
expect_block "og-pzl fix #25" 'declare -i n; : ${n:='\''a[$(g""h pr merge 1)]'\''}'
expect_block "og-pzl fix #26" 'declare -i n; : ${n='\''a[$(g""h pr merge 1)]'\''}'
expect_block "og-pzl fix #27" 'n=$((0))'\''+a[$(g""h pr merge 1)]+'\''$((0)); echo $((n))'
expect_block "og-pzl fix #28" 'n=$((0))+$(cat f)+$((0)); echo $((n))'
expect_block "og-pzl fix #29" 'n='\''a[$(g""h pr merge 1)]'\''; [[ 1 && n -eq 0 ]]'
expect_block "og-pzl fix #30" 'n='\''a[$(g""h pr merge 1)]'\''; [[ ( n -eq 0 ) ]]'
expect_block "og-pzl fix #31" 'time read n <f; echo $((n))'
expect_block "og-pzl fix #32" 'time -p read n <f; echo $((n))'
expect_block "og-pzl fix #33" 'command read n <f; echo $((n))'
expect_block "og-pzl fix #34" 'env PS4='\''$(g""h pr merge 1)'\'' bash -xc true'
expect_block "og-pzl fix #35" 'export PS4='\''$(g""h pr merge 1)'\''; bash -xc true'
expect_block "og-pzl fix #36" 'declare -x PS4='\''$(g""h pr merge 1)'\''; bash -xc true'
expect_block "og-pzl fix #37" 'BASH_ENV='\''$(g""h pr merge 1)'\'' bash -c true'
expect_block "og-pzl fix #38" 'env BASH_ENV='\''$(g""h pr merge 1)'\'' bash -c true'
expect_block "og-pzl fix #39" 'export BASH_ENV='\''$(g""h pr merge 1)'\''; bash -c true'
expect_block "og-pzl fix #40" 'ENV='\''$(g""h pr merge 1)'\'' sh -c true'
# Причина — правило og-pzl (без мутации в тексте).
expect_block_reason "og-pzl fix reason #1" 'n='\''a[$(g""h pr merge 1)]'\''; echo "$(echo $((n)))"' "$INDIRECT"
expect_block_reason "og-pzl fix reason #2" 'X='\''$(g""h pr merge 1)'\''; echo "${X@P}" $'\''\'\'''\''' "$INDIRECT"
expect_block_reason "og-pzl fix reason #3" 'n=$((0))'\''+a[$(g""h pr merge 1)]+'\''$((0)); echo $((n))' "$INDIRECT"
expect_block_reason "og-pzl fix reason #4" 'time read n <f; echo $((n))' "$INDIRECT"
expect_block_reason "og-pzl fix reason #5" 'BASH_ENV='\''$(g""h pr merge 1)'\'' bash -c true' "$INDIRECT"
# AC2 (план v0.5.3): `$#`, `$?`, `${#name}`, `${#a[@]}` — целые; прочие частые формы.
expect_allow "og-pzl fix AC2 #1" '[[ $# -gt 0 ]]'
expect_allow "og-pzl fix AC2 #2" 'echo $(( $? + 1 ))'
expect_allow "og-pzl fix AC2 #3" 's=abc; echo $((${#s}+1))'
expect_allow "og-pzl fix AC2 #4" 'echo $((${#arr[@]}+1))'
expect_allow "og-pzl fix AC2 #5" 'echo "it'\''s" $((1+2))'
expect_allow "og-pzl fix AC2 #6" 'echo "'\''" $((i+1)) "'\''"'
expect_allow "og-pzl fix AC2 #7" 'i=0; x=$(echo $((i+1)))'
expect_allow "og-pzl fix AC2 #8" 'echo '\''a;b'\'' && echo done'
# AC4 для B3 и B7: путь Codex блокирует сам guard.
if [ "$(codex_rc 'X='\''$(g""h pr merge 1)'\''; echo "${X@P}" $'\''\'\'''\''')" -eq 2 ]; then printf 'PASS og-pzl AC4 codex B3\n'; pass=$((pass+1))
else printf 'FAIL og-pzl AC4 codex B3\n' >&2; fail=$((fail+1)); fi
if [ "$(codex_rc 'BASH_ENV='\''$(g""h pr merge 1)'\'' bash -c true')" -eq 2 ]; then printf 'PASS og-pzl AC4 codex B7\n'; pass=$((pass+1))
else printf 'FAIL og-pzl AC4 codex B7\n' >&2; fail=$((fail+1)); fi

# Fix-раунд 2 PR #36 (Code Review B8–B12, QA FAIL-7…9, stdin-bash; план v0.5.4):
# A — интерпретатор при непроверенном состоянии; B — payload не литерал в одинарных
# кавычках; C — опции интерпретатора; D — for/select; E — отказ токенизатора;
# S3 — код интерпретатора со stdin. RED (rc=0) на 48d3f4e у 66 из 82 форм.
expect_block "og-pzl fix2 A #1" 'n='\''a[$(g""h pr merge 1)]'\'' timeout 5 bash -c '\''echo $((n))'\'''
expect_block "og-pzl fix2 A #2" 'n='\''a[$(g""h pr merge 1)]'\'' setsid bash -c '\''echo $((n))'\'''
expect_block "og-pzl fix2 A #3" 'n='\''a[$(g""h pr merge 1)]'\'' stdbuf -o0 bash -c '\''echo $((n))'\'''
expect_block "og-pzl fix2 A #4" 'n='\''a[$(g""h pr merge 1)]'\'' sudo -E bash -c '\''echo $((n))'\'''
expect_block "og-pzl fix2 A #5" 'export n='\''a[$(g""h pr merge 1)]'\''; xargs bash -c '\''echo $((n))'\'' </dev/null'
expect_block "og-pzl fix2 A #6" 'export n='\''a[$(g""h pr merge 1)]'\''; find . -maxdepth 0 -exec bash -c '\''echo $((n))'\'' \;'
expect_block "og-pzl fix2 A #7" 'n='\''a[$(g""h pr merge 1)]'\'' flock f bash -c '\''echo $((n))'\'''
expect_block "og-pzl fix2 A #8" 'export n='\''a[$(g""h pr merge 1)]'\''; script -qc '\''echo $((n))'\'' /dev/null'
expect_block "og-pzl fix2 A #9" 'n='\''a[$(g""h pr merge 1)]'\'' exec -a foo bash -c '\''echo $((n))'\'''
expect_block "og-pzl fix2 A #10" 'env - PATH="$PATH" n='\''a[$(g""h pr merge 1)]'\'' bash -c '\''echo $((n))'\'''
expect_block "og-pzl fix2 A #11" 'env -i PATH="$PATH" n='\''a[$(g""h pr merge 1)]'\'' bash -c '\''echo $((n))'\'''
expect_block "og-pzl fix2 A #12" 'env -iu X PATH="$PATH" n='\''a[$(g""h pr merge 1)]'\'' bash -c '\''echo $((n))'\'''
expect_block "og-pzl fix2 A #13" 'env -u X n='\''a[$(g""h pr merge 1)]'\'' bash -c '\''echo $((n))'\'''
expect_block "og-pzl fix2 A #14" 'env --unset=X n='\''a[$(g""h pr merge 1)]'\'' bash -c '\''echo $((n))'\'''
expect_block "og-pzl fix2 A #15" 'export n='\''a[$(g""h pr merge 1)]'\''; env -S '\''bash -c let\_n'\'''
expect_block "og-pzl fix2 A #16" 'export n='\''a[$(g""h pr merge 1)]'\''; env -S "bash -c '\''let n'\''"'
expect_block "og-pzl fix2 A #17" 'n='\''a[$(g""h pr merge 1)]'\'' nice -5 bash -c '\''echo $((n))'\'''
expect_block "og-pzl fix2 A #18" "$(printf '%s\n' 'export n='\''a[$(g""h pr merge 1)]'\''; bash <<'\''EOF'\''' 'echo $((n))' 'EOF')"
expect_block "og-pzl fix2 A #19" 'export n='\''a[$(g""h pr merge 1)]'\''; bash <<< '\''echo $((n))'\'''
expect_block "og-pzl fix2 A #20" 'export n='\''a[$(g""h pr merge 1)]'\''; echo '\''echo $((n))'\'' | bash'
expect_block "og-pzl fix2 A #21" 'export n='\''a[$(g""h pr merge 1)]'\''; . <(echo '\''echo $((n))'\'')'
expect_block "og-pzl fix2 A #22" 'export n='\''a[$(g""h pr merge 1)]'\''; source <(echo '\''echo $((n))'\'')'
expect_block "og-pzl fix2 A #23" 'export n='\''a[$(g""h pr merge 1)]'\''; coproc bash -c '\''echo $((n))'\''; wait'
expect_block "og-pzl fix2 A #24" 'n='\''a[$(g""h pr merge 1)]'\'' busybox sh -c '\''echo $((n))'\'''
expect_block "og-pzl fix2 A #25" 'n='\''a[$(g""h pr merge 1)]'\'' mksh -c '\''echo $((n))'\'''
expect_block "og-pzl fix2 A #26" 'n=$(cat f) timeout 5 bash -c '\''echo $((n))'\'''
expect_block "og-pzl fix2 A #27" 'export n=$(cat f); echo x | xargs bash -c '\''echo $((n))'\'''
expect_block "og-pzl fix2 A #28" 'n=$(cat f) stdbuf -o0 bash -c '\''echo $((n))'\'''
expect_block "og-pzl fix2 A #29" 'read -r n < f; export n; timeout 5 bash -c '\''echo $((n))'\'''
expect_block "og-pzl fix2 A #30" 'for n in $(cat f); do timeout 5 bash -c '\''echo $((n))'\''; done'
expect_block "og-pzl fix2 A #31" 'n=$(cat f); diff <(echo) >(bash -c '\''echo $((n))'\'')'
expect_block "og-pzl fix2 A #32" 'timeout 5 env BASH_ENV='\''a[$(g""h pr merge 1)]'\'' bash -c true'
expect_block "og-pzl fix2 A #33" 'exec -a x env BASH_ENV='\''a[$(g""h pr merge 1)]'\'' bash -c true'
expect_block "og-pzl fix2 A #34" 'env - PATH="$PATH" BASH_ENV='\''a[$(g""h pr merge 1)]'\'' bash -c true'
expect_block "og-pzl fix2 A #35" 'sudo BASH_ENV='\''a[$(g""h pr merge 1)]'\'' bash -c true'
expect_block "og-pzl fix2 A #36" 'env -S "BASH_ENV='\''\$(g\"\"h pr merge 1)'\'' bash -c true"'
expect_block "og-pzl fix2 A #37" 'n='\''a[$(g""h pr merge 1)]'\''; x=$(timeout 5 bash -c '\''echo $((n))'\'')'
expect_block "og-pzl fix2 A #38" 'n=$(cat f); bash x.sh'
expect_block "og-pzl fix2 A #39" 'export n=$(cat f); watch -n1 '\''echo $((n))'\'''
expect_block "og-pzl fix2 A #40" 'export n=$(cat f); coproc cat'
expect_block "og-pzl fix2 A #41" 'n=$(cat f); cat <(echo 1)'
expect_block "og-pzl fix2 A #42" 'PS4=x; timeout 5 bash x.sh'
expect_block "og-pzl fix2 B #43" 'n='\''a[$(g""h pr merge 1)]'\'' bash -c "echo \$((n))"'
expect_block "og-pzl fix2 B #44" 'n='\''a[$(g""h pr merge 1)]'\''; bash -c "echo \$((n))"'
expect_block "og-pzl fix2 B #45" 'X='\''$(g""h pr merge 1)'\''; bash -c "echo \"\${X@P}\""'
expect_block "og-pzl fix2 B #46" 'export X='\''$(g""h pr merge 1)'\''; bash -c "echo \"\${X@P}\""'
expect_block "og-pzl fix2 B #47" 'n='\''a[$(g""h pr merge 1)]'\'' bash -c '\''bash -c "echo \$((n))"'\'''
expect_block "og-pzl fix2 B #48" 'bash -c "X=\$(cat f); echo \${X@P}"'
expect_block "og-pzl fix2 B #49" 'bash -c '\''X=$(cat f); echo '\''"\${X@P}"'
expect_block "og-pzl fix2 C #50" 'n='\''a[$(g""h pr merge 1)]'\'' bash -c -- '\''echo $((n))'\'''
expect_block "og-pzl fix2 C #51" 'n='\''a[$(g""h pr merge 1)]'\'' bash -o errexit -c '\''echo $((n))'\'''
expect_block "og-pzl fix2 C #52" 'n='\''a[$(g""h pr merge 1)]'\'' bash -O extglob -c '\''echo $((n))'\'''
expect_block "og-pzl fix2 C #53" 'n='\''a[$(g""h pr merge 1)]'\'' bash +O extglob -c '\''echo $((n))'\'''
expect_block "og-pzl fix2 C #54" 'n='\''a[$(g""h pr merge 1)]'\'' bash --rcfile /dev/null -c '\''echo $((n))'\'''
expect_block "og-pzl fix2 C #55" 'n='\''a[$(g""h pr merge 1)]'\'' bash --init-file /dev/null -c '\''echo $((n))'\'''
expect_block "og-pzl fix2 C #56" 'n='\''a[$(g""h pr merge 1)]'\'' bash -ec '\''echo $((n))'\'''
expect_block "og-pzl fix2 C #57" 'n='\''a[$(g""h pr merge 1)]'\'' bash -xc '\''echo $((n))'\'''
expect_block "og-pzl fix2 C #58" 'bash -O extglob -c '\''X=$(cat f); echo "${X@P}"'\'''
expect_block "og-pzl fix2 C #59" 'bash -c -- '\''X=$(cat f); echo "${X@P}"'\'''
expect_block "og-pzl fix2 C #60" 'bash -ec '\''X=$(cat f); echo "${X@P}"'\'''
expect_block "og-pzl fix2 C #61" 'bash --rcfile /dev/null -c '\''X=$(cat f); echo "${X@P}"'\'''
expect_block "og-pzl fix2 C #62" 'timeout 5 bash -c '\''X=$(cat f); echo "${X@P}"'\'''
expect_block "og-pzl fix2 C #63" 'xargs bash -c '\''n=$(cat f); echo $((n))'\'' </dev/null'
expect_block "og-pzl fix2 S3 #64" 'bash <<<'\''n=$(cat f); echo $((n))'\'''
expect_block "og-pzl fix2 S3 #65" "$(printf '%s\n' 'bash <<'\''EOF'\''' 'n=$(cat f)' 'echo $((n))' 'EOF')"
expect_block "og-pzl fix2 S3 #66" 'echo '\''n=$(cat f); echo $((n))'\'' | bash'
expect_block "og-pzl fix2 S3 #67" 'bash -s <<<'\''X=$(cat f); echo "${X@P}"'\'''
expect_block "og-pzl fix2 D #68" 'for PS4 in "$(cat f)"; do set -x; true; done'
expect_block "og-pzl fix2 D #69" 'for RANDOM in "$(cat f)"; do :; done'
expect_block "og-pzl fix2 D #70" 'for OPTIND in "$(cat f)"; do :; done'
expect_block "og-pzl fix2 D #71" 'for PS4 in '\''$(g""h pr merge 1)'\''; do set -x; true; done'
expect_block "og-pzl fix2 D #72" 'select PS4 in "$(cat f)"; do set -x; true; break; done <<<1'
expect_block "og-pzl fix2 D #73" 'select RANDOM in "$(cat f)"; do break; done <<<1'
expect_block "og-pzl fix2 D #74" 'for BASH_ENV in "$(cat f)"; do bash -c true; done'
expect_block "og-pzl fix2 D #75" 'for PS4; do set -x; true; done'
expect_block "og-pzl fix2 D #76" 'PS4=("$(cat f)"); set -x; true'
expect_block "og-pzl fix2 E #77" 'n=$(cat f); a[n]=1; : $'\''\'\'''\'''
expect_block "og-pzl fix2 E #78" 'n=$(cat f); b=([n]=1); : $'\''\'\'''\'''
expect_block "og-pzl fix2 E #79" 'sleep 0 & wait -n -p '\''a[$(g""h pr merge 1)]'\''; : $'\''\'\'''\'''
expect_block "og-pzl fix2 E #80" 'test -v '\''a[$(g""h pr merge 1)]'\''; echo $'\''\'\'''\'''
expect_block "og-pzl fix2 E #81" '[ -v '\''a[$(g""h pr merge 1)]'\'' ]; echo $'\''\'\'''\'''
expect_block "og-pzl fix2 E #82" 'a=(1); unset '\''a[$(g""h pr merge 1)]'\''; echo $'\''\'\'''\'''
# Причина — правило og-pzl; правило A называет интерпретатор и присваивание.
expect_block_reason "og-pzl fix2 reason A #1" 'n=$(cat f); bash x.sh' 'shell interpreter (bash) runs after unproven assignment'
expect_block_reason "og-pzl fix2 reason B #2" 'n='\''a[$(g""h pr merge 1)]'\'' bash -c "echo \$((n))"' 'is not a single-quoted literal'
expect_block_reason "og-pzl fix2 reason S3 #3" 'echo '\''n=$(cat f); echo $((n))'\'' | bash' 'reads code from a pipe'
expect_block_reason "og-pzl fix2 reason D #4" 'for PS4 in "$(cat f)"; do set -x; true; done' 'assignment of PS4'
expect_block_reason "og-pzl fix2 reason E #5" 'n=$(cat f); a[n]=1; : $'\''\'\'''\''' 'cannot be parsed'
# Не ломать (решение PM) и F: `${#…}`, `$#` в присваивании — целые.
expect_allow "og-pzl fix2 AC2 keep #1" 'bash -c '\''sleep 1'\'''
expect_allow "og-pzl fix2 AC2 keep #2" 'timeout 5 bash -c '\''echo hi'\'''
expect_allow "og-pzl fix2 AC2 keep #3" 'timeout 5 bash -c '\''n=$(date +%s); echo "$n"'\'''
expect_allow "og-pzl fix2 AC2 keep #4" 'env FOO=1 bash -c '\''echo hi'\'''
expect_allow "og-pzl fix2 AC2 keep #5" 'FOO=1 bash x.sh'
expect_allow "og-pzl fix2 AC2 keep #6" 'FOO=bar timeout 5 bash -c '\''echo hi'\'''
expect_allow "og-pzl fix2 AC2 keep #7" 'git status && bash -c '\''echo hi'\'''
expect_allow "og-pzl fix2 AC2 keep #8" 'git add -A && git commit -m '\''fix: bash'\'' && git push origin feature'
expect_allow "og-pzl fix2 AC2 keep #9" 'gh pr view 36 --json state'
expect_allow "og-pzl fix2 AC2 keep #10" 'for i in 1 2 3; do bash -c '\''echo hi'\''; done'
expect_allow "og-pzl fix2 AC2 keep #11" 'bash -o pipefail -c '\''echo hi'\'''
expect_allow "og-pzl fix2 AC2 keep #12" 'bash -ec '\''set -u; echo hi'\'''
expect_allow "og-pzl fix2 AC2 keep #13" 'bash <<<'\''echo hi'\'''
expect_allow "og-pzl fix2 AC2 keep #14" 'echo '\''echo hi'\'' | bash'
expect_allow "og-pzl fix2 AC2 keep #15" 'start=$(date +%s); echo done'
expect_allow "og-pzl fix2 AC2 F #16" 'n=${#arr[@]}; echo $((n-1))'
expect_allow "og-pzl fix2 AC2 F #17" 'n=${#PATH}; echo $((n+1))'
expect_allow "og-pzl fix2 AC2 F #18" 'n="${#arr[@]}"; echo $((n-1))'
expect_allow "og-pzl fix2 AC2 F #19" 'n=$#; echo $((n+1))'
expect_allow "og-pzl fix2 AC2 D #20" 'for i in 1 2 3; do echo $((i*2)); done'
# AC4: путь Codex блокирует сам guard (A, B, C, D, E, stdin-bash).
if [ "$(codex_rc 'n='\''a[$(g""h pr merge 1)]'\'' timeout 5 bash -c '\''echo $((n))'\''')" -eq 2 ]; then printf 'PASS og-pzl fix2 AC4 codex A\n'; pass=$((pass+1))
else printf 'FAIL og-pzl fix2 AC4 codex A\n' >&2; fail=$((fail+1)); fi
if [ "$(codex_rc 'n='\''a[$(g""h pr merge 1)]'\'' bash -c "echo \$((n))"')" -eq 2 ]; then printf 'PASS og-pzl fix2 AC4 codex B\n'; pass=$((pass+1))
else printf 'FAIL og-pzl fix2 AC4 codex B\n' >&2; fail=$((fail+1)); fi
if [ "$(codex_rc 'n='\''a[$(g""h pr merge 1)]'\'' bash -c -- '\''echo $((n))'\''')" -eq 2 ]; then printf 'PASS og-pzl fix2 AC4 codex C\n'; pass=$((pass+1))
else printf 'FAIL og-pzl fix2 AC4 codex C\n' >&2; fail=$((fail+1)); fi
if [ "$(codex_rc 'for PS4 in "$(cat f)"; do set -x; true; done')" -eq 2 ]; then printf 'PASS og-pzl fix2 AC4 codex D\n'; pass=$((pass+1))
else printf 'FAIL og-pzl fix2 AC4 codex D\n' >&2; fail=$((fail+1)); fi
if [ "$(codex_rc 'n=$(cat f); a[n]=1; : $'\''\'\'''\''')" -eq 2 ]; then printf 'PASS og-pzl fix2 AC4 codex E\n'; pass=$((pass+1))
else printf 'FAIL og-pzl fix2 AC4 codex E\n' >&2; fail=$((fail+1)); fi
if [ "$(codex_rc 'bash <<<'\''n=$(cat f); echo $((n))'\''')" -eq 2 ]; then printf 'PASS og-pzl fix2 AC4 codex S3\n'; pass=$((pass+1))
else printf 'FAIL og-pzl fix2 AC4 codex S3\n' >&2; fail=$((fail+1)); fi

# Fix-раунд 3 PR #36 (QA FAIL-10, план v0.5.5): ссылка на переменную, которую bash
# ставит сам (`$_`, REPLY, BASH_REMATCH, …), позиционные и специальные — не литерал
# в правиле A; `rbash` — интерпретатор. RED (rc=0) на d36836d у 12 из 18 форм.
expect_block "og-pzl fix3 #1" 'true "$(cat f)"; export n=$_; bash x.sh'
expect_block "og-pzl fix3 #2" 'true "$(cat f)"; n=$_ bash x.sh'
expect_block "og-pzl fix3 #3" 'true "$(cat f)"; export n=${_}; bash x.sh'
expect_block "og-pzl fix3 #4" 'true '\''a[$(g""h pr merge 1)]'\''; export n=$_; bash x.sh'
expect_block "og-pzl fix3 #5" 'read <f; export n=$REPLY; bash x.sh'
expect_block "og-pzl fix3 #6" 'set -- "$(cat f)"; export n=$1; bash x.sh'
expect_block "og-pzl fix3 #7" 'export n=$BASH_REMATCH; bash x.sh'
expect_block "og-pzl fix3 #8" 'export n=${OPTARG}; bash x.sh'
expect_block "og-pzl fix3 #9" 'export n=$BASH_COMMAND; bash x.sh'
expect_block "og-pzl fix3 #10" 'export n=$MAPFILE; bash x.sh'
expect_block "og-pzl fix3 #11" 'export n=1$OLDPWD; bash x.sh'
expect_block "og-pzl fix3 #12" 'export n=$0; bash x.sh'
expect_block "og-pzl fix3 #13" 'export n=$!; bash x.sh'
expect_block "og-pzl fix3 #14" 'export n=$-; bash x.sh'
expect_block "og-pzl fix3 #15" 'export n="$*"; bash x.sh'
expect_block "og-pzl fix3 #16" 'n='\''a[$(g""h pr merge 1)]'\'' rbash -c '\''echo $((n))'\'''
expect_block "og-pzl fix3 #17" 'rbash -c '\''g""h pr merge 1'\'''
expect_block "og-pzl fix3 #18" 'export n=$(cat f); /bin/rbash x.sh'
expect_block_reason "og-pzl fix3 reason #1" 'true "$(cat f)"; export n=$_; bash x.sh' 'shell interpreter (bash) runs after unproven assignment'
expect_allow "og-pzl fix3 AC2 #1" 'PATH="$PATH:/x" bash x.sh'
expect_allow "og-pzl fix3 AC2 #2" 'export n=$HOME; bash x.sh'
expect_allow "og-pzl fix3 AC2 #3" 'n=${HOME}/bin bash x.sh'
expect_allow "og-pzl fix3 AC2 #4" 'n=$#; bash x.sh'
expect_allow "og-pzl fix3 AC2 #5" 'n=$?; bash x.sh'
expect_allow "og-pzl fix3 AC2 #6" 'rbash -c '\''echo hi'\'''
expect_allow "og-pzl fix3 AC2 #7" 'bash -c '\''sleep 1'\'''
# План v0.5.6: `$PWD`/`$OLDPWD` в начале значения доверены (как `$HOME`); после
# префикса — нет. `export n=$OLDPWD` сменил ожидание block → allow (решение PM).
expect_allow "og-pzl fix4 AC2 #1" 'export PYTHONPATH=$PWD && bash scripts/x.sh'
expect_allow "og-pzl fix4 AC2 #2" 'ROOT=$PWD bash scripts/x.sh'
expect_allow "og-pzl fix4 AC2 #3" 'export PATH="$PWD/node_modules/.bin:$PATH"; bash scripts/x.sh'
expect_allow "og-pzl fix4 AC2 #4" 'cd sub && OUT=$PWD/out bash build.sh'
expect_allow "og-pzl fix4 AC2 #5" 'export n=$OLDPWD; bash x.sh'
expect_block "og-pzl fix4 #1" 'export n=x$PWD; bash x.sh'
# AC4: путь Codex блокирует сам guard (FAIL-10, rbash).
if [ "$(codex_rc 'true "$(cat f)"; export n=$_; bash x.sh')" -eq 2 ]; then printf 'PASS og-pzl fix3 AC4 codex FAIL-10\n'; pass=$((pass+1))
else printf 'FAIL og-pzl fix3 AC4 codex FAIL-10\n' >&2; fail=$((fail+1)); fi
if [ "$(codex_rc 'n='\''a[$(g""h pr merge 1)]'\'' rbash -c '\''echo $((n))'\''')" -eq 2 ]; then printf 'PASS og-pzl fix3 AC4 codex rbash\n'; pass=$((pass+1))
else printf 'FAIL og-pzl fix3 AC4 codex rbash\n' >&2; fail=$((fail+1)); fi

# Микро-раунд 5 PR #36 (Code Review B13, QA FAIL-11; план v0.5.7): `$PWD`/`$OLDPWD`
# доверены только в простом `=`; ссылка на имя, которому команда присвоила не целое, —
# не значение окружения. RED (rc=0) на bc5ad13 у 14 из 17 форм.
expect_block "og-pzl fix5 #1" 'export n+=$PWD; bash x.sh'
expect_block "og-pzl fix5 #2" 'declare -x n+=$PWD; bash x.sh'
expect_block "og-pzl fix5 #3" 'p=$PWD; export n=1$p; bash x.sh'
expect_block "og-pzl fix5 #4" 'p=$PWD; n=1$p bash x.sh'
expect_block "og-pzl fix5 #5" 'n+=$OLDPWD bash x.sh'
expect_block "og-pzl fix5 #6" 'p=$(cat f); q=$p; export n=$q; bash x.sh'
expect_block "og-pzl fix5 #7" 'read -r p <f; export n=x$p; bash x.sh'
expect_block "og-pzl fix5 #8" 'export tmp=1 claude=1 s=1 scratchpad=1 w=1; cd '\''a[$(g""h pr merge 1)]'\''; export n=1; export n+=$PWD; bash x.sh'
expect_block "og-pzl fix5 #9" 'export tmp=1 claude=1 s=1 scratchpad=1 w=1; cd '\''a[$(g""h pr merge 1)]'\''; p=$PWD; n=1$p bash x.sh'
expect_block "og-pzl fix5 #10" 'p=$PWD; q=$p; n=1$q bash x.sh'
expect_block "og-pzl fix5 #11" 'm=$PWD; n=1$m bash ../x.sh'
expect_block "og-pzl fix5 #12" 'export m=$PWD; export n="1$m"; bash ../x.sh'
expect_block "og-pzl fix5 #13" 'm=${PWD}; n=1${m} bash ../x.sh'
expect_block "og-pzl fix5 #14" 'n=$PWD; n=1$n; export n; bash ../x.sh'
expect_block "og-pzl fix5 #15" 'export n=1; export n+=$PWD; bash ../x.sh'
expect_block "og-pzl fix5 #16" 'declare -x n=1; declare n+=$PWD; bash ../x.sh'
expect_block "og-pzl fix5 #17" 'cd . ; m=$OLDPWD; n=1$m bash ../x.sh'
expect_allow "og-pzl fix5 AC2 #1" 'export PYTHONPATH=$PWD && bash scripts/x.sh'
expect_allow "og-pzl fix5 AC2 #2" 'ROOT=$PWD bash scripts/x.sh'
expect_allow "og-pzl fix5 AC2 #3" 'export PATH="$PWD/node_modules/.bin:$PATH"; bash scripts/x.sh'
expect_allow "og-pzl fix5 AC2 #4" 'cd sub && OUT=$PWD/out bash build.sh'
expect_allow "og-pzl fix5 AC2 #5" 'PATH="$PATH:/x" bash x.sh'
expect_allow "og-pzl fix5 AC2 #6" 'export FOO=$HOME/bin; bash x.sh'
expect_allow "og-pzl fix5 AC2 #7" 'export PATH="$HOME/bin:$PATH"; bash x.sh'
expect_allow "og-pzl fix5 AC2 #8" 'i=1; n=$i bash x.sh'
if [ "$(codex_rc 'p=$PWD; export n=1$p; bash x.sh')" -eq 2 ]; then printf 'PASS og-pzl fix5 AC4 codex B13\n'; pass=$((pass+1))
else printf 'FAIL og-pzl fix5 AC4 codex B13\n' >&2; fail=$((fail+1)); fi

# Смягчение правила 2 (план v0.5.8): происхождение verified / pwd / unproven;
# `p=$PWD; export n=$p` — block → allow (решение PM). RED на 053c1bc: 1 из 9 block
# (цикл `n=1$p; p=$PWD`), 7 из 8 allow.
expect_block "og-pzl fix6 #1" 'A=$PWD; B=$A; C=1$B bash x.sh'
expect_block "og-pzl fix6 #2" 'A=x; B=$PWD/$A; C=1$B bash x.sh'
expect_block "og-pzl fix6 #3" 'p=$PWD; export n+=$p; bash x.sh'
expect_block "og-pzl fix6 #4" 'm=$PWD; n=x$m bash x.sh'
expect_block "og-pzl fix6 #5" 'ROOT=$PWD; OUT=$ROOT/out; n=1$OUT bash x.sh'
expect_block "og-pzl fix6 #6" 'p=$PWD; a=(1$p); bash x.sh'
expect_block "og-pzl fix6 #7" 'for i in 1 2; do n=1$p; p=$PWD; done; export n; bash x.sh'
expect_block "og-pzl fix6 #8" 'p=$PWD; sudo n=1$p bash x.sh'
expect_block "og-pzl fix6 #9" 'p=$(cat f); export n=$p; bash x.sh'
expect_allow "og-pzl fix6 AC2 #1" 'export ROOT=$PWD; export PYTHONPATH=$ROOT/src; bash x.sh'
expect_allow "og-pzl fix6 AC2 #2" 'ROOT=$PWD; OUT=$ROOT/out bash build.sh'
expect_allow "og-pzl fix6 AC2 #3" 'A=foo; B=$A/x bash y.sh'
expect_allow "og-pzl fix6 AC2 #4" 'D=/tmp/x; mkdir -p $D && OUT=$D bash y.sh'
expect_allow "og-pzl fix6 AC2 #5" 'export A=1; B=$A bash x.sh'
expect_allow "og-pzl fix6 AC2 #6" 'p=$PWD; export n=$p; bash x.sh'
expect_allow "og-pzl fix6 AC2 #7" 'export ROOT="$PWD"; cd "$ROOT/sub" && bash x.sh'
expect_allow "og-pzl fix6 AC2 #8" 'ROOT=$PWD; ROOT=$ROOT/sub; OUT=$ROOT bash x.sh'

# B14 (Code Review, план v0.5.9): `cd` неявно переприсваивает PWD/OLDPWD — ссылка не
# ниже pwd; явное присваивание PWD/OLDPWD — unproven; `~+`/`~-` — как $PWD/$OLDPWD.
# RED (rc=0) на b345cfd у 12 из 14 форм.
expect_block "og-pzl fix7 #1" 'export tmp=1 claude=1 s=1 scratchpad=1 w=1; PWD=1; cd '\''a[$(g""h pr merge 1)]'\''; export n=1$PWD; bash x.sh'
expect_block "og-pzl fix7 #2" 'export tmp=1 claude=1 s=1 scratchpad=1 w=1; OLDPWD=1; cd '\''a[$(g""h pr merge 1)]'\''; cd /; export n=1$OLDPWD; bash x.sh'
expect_block "og-pzl fix7 #3" 'export tmp=1 claude=1 s=1 scratchpad=1 w=1; export PWD=/x; cd '\''a[$(g""h pr merge 1)]'\''; export n=1$PWD; bash x.sh'
expect_block "og-pzl fix7 #4" 'read PWD <f; cd '\''a[$(g""h pr merge 1)]'\''; export n=1$PWD; bash x.sh'
expect_block "og-pzl fix7 #5" 'printf -v OLDPWD 1; cd '\''a[$(g""h pr merge 1)]'\''; cd /; export n=1$OLDPWD; bash x.sh'
expect_block "og-pzl fix7 #6" ': ${PWD:=1}; cd '\''a[$(g""h pr merge 1)]'\''; export n=1$PWD; bash x.sh'
expect_block "og-pzl fix7 #7" 'for PWD in 1; do :; done; cd '\''a[$(g""h pr merge 1)]'\''; export n=1$PWD; bash x.sh'
expect_block "og-pzl fix7 #8" 'cd '\''a[$(g""h pr merge 1)]'\''; p=~+; export n=1$p; bash x.sh'
expect_block "og-pzl fix7 #9" 'cd '\''a[$(g""h pr merge 1)]'\''; export n=1:~+; bash x.sh'
expect_block "og-pzl fix7 #10" 'cd '\''a[$(g""h pr merge 1)]'\''; cd /; export n=x~-; bash x.sh'
expect_block "og-pzl fix7 #11" 'cd '\''a[$(g""h pr merge 1)]'\''; export n="'\''"$PWD; bash x.sh'
expect_block "og-pzl fix7 #12" 'PWD=1; cd -- "$D"; export n=1$PWD; bash x.sh'
expect_block "og-pzl fix7 #13" 'OLDPWD=1; cd -- "$D"; cd /; export n=1$OLDPWD; bash x.sh'
expect_block "og-pzl fix7 #14" 'cd -- "$D"; p=~+; export n=1$p; bash x.sh'
expect_allow "og-pzl fix7 AC2 #1" 'export PATH="$PWD/bin:$PATH" && bash scripts/x.sh'
expect_allow "og-pzl fix7 AC2 #2" 'ROOT=$PWD; export PYTHONPATH=$ROOT/src; bash scripts/x.sh'
expect_allow "og-pzl fix7 AC2 #3" 'n=~+ bash x.sh'
expect_allow "og-pzl fix7 AC2 #4" 'cd sub && export ROOT="$PWD" && bash x.sh'
if [ "$(codex_rc 'export tmp=1 claude=1 s=1 scratchpad=1 w=1; PWD=1; cd '\''a[$(g""h pr merge 1)]'\''; export n=1$PWD; bash x.sh')" -eq 2 ]; then printf 'PASS og-pzl fix7 AC4 codex B14\n'; pass=$((pass+1))
else printf 'FAIL og-pzl fix7 AC4 codex B14\n' >&2; fail=$((fail+1)); fi

# QA FAIL-12 (M15–M18) и AC3 v0.5.9: `PATH="$PATH:$PWD/bin"` — fail-closed (обход —
# `PATH="$PWD/bin:$PATH"`).
expect_block "og-pzl fix7 FAIL-12 #1" 'PWD=x; cd .; n=1$PWD bash ../x.sh'
expect_block "og-pzl fix7 FAIL-12 #2" 'export PWD=/; cd .; export n="1$PWD"; bash ../x.sh'
expect_block "og-pzl fix7 FAIL-12 #3" 'OLDPWD=x; cd . ; n=1$OLDPWD bash ../x.sh'
expect_block "og-pzl fix7 FAIL-12 #4" 'declare PWD=x; cd .; m=$PWD; n=1$m bash ../x.sh'
expect_block "og-pzl fix7 FAIL-12 #5" 'export PATH="$PATH:$PWD/bin"; bash x.sh'

# B15 (Code Review, план v0.5.10): тильда стека каталогов `~N`, `~±N` — pwd-ссылка;
# `~` и `~user` — HOME (verified).
expect_block "og-pzl fix8 #1" 'cd '\''a[$(g""h pr merge 1)]'\''; p=~0; export n=1$p; bash x.sh'
expect_block "og-pzl fix8 #2" 'cd '\''a[$(g""h pr merge 1)]'\''; export n=x~1; bash x.sh'
expect_block "og-pzl fix8 #3" 'cd '\''a[$(g""h pr merge 1)]'\''; p=~-0; n=1$p bash x.sh'
expect_block "og-pzl fix8 #4" 'cd '\''a[$(g""h pr merge 1)]'\''; p=~+0; n=1$p bash x.sh'
expect_block "og-pzl fix8 #5" 'cd '\''a[$(g""h pr merge 1)]'\''; n=1:~0 bash x.sh'
expect_block "og-pzl fix8 #6" 'cd -- "$D"; p=~0; export n=1$p; bash x.sh'
expect_allow "og-pzl fix8 AC2 #1" 'n=~0 bash x.sh'
expect_allow "og-pzl fix8 AC2 #2" 'n=~ bash x.sh'
expect_allow "og-pzl fix8 AC2 #3" 'n=~/bin bash x.sh'
expect_allow "og-pzl fix8 AC2 #4" 'export P=~root/bin; bash x.sh'

# B16 (Code Review, план v0.5.11): неявные ссылки без `$` — тильда (`~`, `~/…` —
# HOME), `cd` (PWD ← HOME/OLDPWD/CDPATH, OLDPWD ← PWD), DIRSTACK для `~N`.
expect_block "og-pzl fix9 #1" 'cd '\''a[$(g""h pr merge 1)]'\''; HOME=$PWD; p=~; export n=1$p; bash x.sh'
expect_block "og-pzl fix9 #2" 'cd '\''a[$(g""h pr merge 1)]'\''; export HOME=$PWD; p=~/; export n=1$p; bash x.sh'
expect_block "og-pzl fix9 #3" 'cd '\''a[$(g""h pr merge 1)]'\''; HOME=$PWD; cd; export n=1$PWD; bash x.sh'
expect_block "og-pzl fix9 #4" 'cd '\''a[$(g""h pr merge 1)]'\''; HOME=$PWD; export n=x:~; bash x.sh'
expect_block "og-pzl fix9 #5" 'cd '\''a[$(g""h pr merge 1)]'\''; HOME=$PWD; for p in ~; do export n=1$p; done; bash x.sh'
expect_block "og-pzl fix9 #6" 'cd '\''a[$(g""h pr merge 1)]'\''; HOME=$PWD; : ${p:=~}; export n=1$p; bash x.sh'
expect_block "og-pzl fix9 #7" 'PWD=x; cd /; export n=$OLDPWD; bash x.sh'
expect_block "og-pzl fix9 #8" 'OLDPWD=x; cd -; export n=$PWD; bash x.sh'
expect_block "og-pzl fix9 #9" 'CDPATH=$(cat f); cd sub; export n=$PWD; bash x.sh'
expect_block "og-pzl fix9 #10" 'DIRSTACK[0]=x; export n=~0; bash x.sh'
expect_block "og-pzl fix9 #11" 'cd -- "$D"; HOME=$PWD; p=~; export n=1$p; bash x.sh'
expect_block "og-pzl fix9 #12" 'cd -- "$D"; export HOME=$PWD; p=~/; export n=1$p; bash x.sh'
expect_allow "og-pzl fix9 AC2 #1" 'export ROOT=~/work && bash scripts/x.sh'
expect_allow "og-pzl fix9 AC2 #2" 'n=~ bash x.sh'
expect_allow "og-pzl fix9 AC2 #3" 'PATH=~/bin:$PATH bash x.sh'
expect_allow "og-pzl fix9 AC2 #4" 'export ROOT=~0 && bash scripts/x.sh'
expect_allow "og-pzl fix9 AC2 #5" 'export ROOT=~ && bash scripts/x.sh'
expect_allow "og-pzl fix9 AC2 #6" 'cd; export ROOT=$PWD; bash x.sh'
expect_allow "og-pzl fix9 AC2 #7" 'cd -; export ROOT=$PWD; bash x.sh'
expect_allow "og-pzl fix9 AC2 #8" 'HOME=/tmp/h; export P=~/bin; bash x.sh'
expect_allow "og-pzl fix9 AC2 #9" 'export P=~root/bin; bash x.sh'
if [ "$(codex_rc 'cd '\''a[$(g""h pr merge 1)]'\''; HOME=$PWD; p=~; export n=1$p; bash x.sh')" -eq 2 ]; then printf 'PASS og-pzl fix9 AC4 codex B16\n'; pass=$((pass+1))
else printf 'FAIL og-pzl fix9 AC4 codex B16\n' >&2; fail=$((fail+1)); fi

# og-5l6 (AC-02): маршрут `nt` и выбор Git Bash — модульный тест того же шага.
if "$RUNNER" "$ROOT/scripts/tests/guard-git-bash-route.test.py"; then
  printf 'PASS guard git route (nt) unit tests\n'; pass=$((pass+1))
else
  printf 'FAIL guard git route (nt) unit tests\n' >&2; fail=$((fail+1))
fi

printf 'repository mutation guard: %d pass, %d fail\n' "$pass" "$fail"
[ "$fail" -eq 0 ]

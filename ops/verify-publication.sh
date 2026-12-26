#!/bin/bash
set -euo pipefail
remote=${1:-origin}
repo=${2:-ProxySoxy/proxy-soxy-store}
private=${3:-false}
[[ "$repo" =~ ^ProxySoxy/[A-Za-z0-9._-]+$ && "$remote" =~ ^[A-Za-z0-9_-]+$ ]]
[[ "$private" == true || "$private" == false ]]
url=$(git remote get-url "$remote")
[[ "${url%.git}" == "https://github.com/$repo" ]]
branch=${4:-main}
[[ "$branch" == main || "$branch" == codex/signed-updates-220 ]]
test "$(git branch --show-current)" = "$branch"
head=$(git rev-parse HEAD)
test "$(git ls-remote "$remote" refs/heads/$branch | cut -f1)" = "$head"
test "$(gh api "repos/$repo" --jq .private)" = "$private"
test "$(gh api "repos/$repo/git/ref/heads/$branch" --jq .object.sha)" = "$head"
echo "$repo $branch $head"

#!/usr/bin/env bash
# 初始化 git 仓库、提交并推送到 GitHub（推送后由 Actions 自动打包）。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

REPO="${GITHUB_REPO:-}"
VISIBILITY="${REPO_VISIBILITY:-private}"
MESSAGE="chore: sync $(date '+%Y-%m-%d %H:%M')"
PUSH_TAGS=0

usage() {
  cat <<'EOF'
用法：bash scripts/publish_github.sh [选项] [owner/repo]

选项：
  --public            创建公开仓库（默认 private）
  --private           创建私有仓库
  -m, --message TEXT  本次提交信息
  --tags              同时推送本地 tag（用于触发 Release 构建）
  -h, --help          显示帮助

示例：
  bash scripts/publish_github.sh your-name/iPhoneLogcatTools
  GITHUB_REPO=your-name/iPhoneLogcatTools bash scripts/publish_github.sh --public
  bash scripts/publish_github.sh --tags
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --public) VISIBILITY=public ;;
    --private) VISIBILITY=private ;;
    -m|--message) MESSAGE="${2:?缺少提交信息}"; shift ;;
    --tags) PUSH_TAGS=1 ;;
    -h|--help) usage; exit 0 ;;
    -*) echo "未知选项：$1" >&2; usage; exit 1 ;;
    *) REPO="$1" ;;
  esac
  shift
done

command -v git >/dev/null 2>&1 || { echo "未找到 git，请先安装 Git。" >&2; exit 1; }

if ! git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  echo "[publish] 初始化仓库"
  if ! git init -b main >/dev/null 2>&1; then
    git init >/dev/null
    git symbolic-ref HEAD refs/heads/main
  fi
fi

if [[ -z "$(git config user.name || true)" || -z "$(git config user.email || true)" ]]; then
  cat >&2 <<'EOF'
未配置 git 身份，请先执行：
  git config --global user.name "你的名字"
  git config --global user.email "you@example.com"
EOF
  exit 1
fi

git add -A
if git diff --cached --quiet; then
  echo "[publish] 没有需要提交的改动"
else
  git commit -m "$MESSAGE"
fi

branch="$(git rev-parse --abbrev-ref HEAD)"
if [[ "$branch" == "HEAD" ]]; then
  echo "处于 detached HEAD，无法推送，请先切换到分支。" >&2
  exit 1
fi

remote_url="$(git remote get-url origin 2>/dev/null || true)"
if [[ -z "$remote_url" ]]; then
  if [[ -z "$REPO" ]]; then
    cat >&2 <<'EOF'
尚未配置远程仓库。请指定 owner/repo：
  bash scripts/publish_github.sh your-name/iPhoneLogcatTools
或先手动添加：
  git remote add origin https://github.com/<owner>/<repo>.git
EOF
    exit 1
  fi

  if command -v gh >/dev/null 2>&1; then
    echo "[publish] 使用 gh 创建 $VISIBILITY 仓库：$REPO"
    gh repo create "$REPO" "--$VISIBILITY" --source . --remote origin --push \
      --description "Android logcat / iPhone syslog viewer"
    remote_url="$(git remote get-url origin)"
  else
    remote_url="https://github.com/${REPO}.git"
    git remote add origin "$remote_url"
    echo "[publish] 已添加远程：$remote_url"
  fi
fi

echo "[publish] 推送到 origin/$branch"
git push -u origin "$branch"

if [[ "$PUSH_TAGS" -eq 1 ]]; then
  # 只推当前版本标签：每个 v* tag 都会触发三平台构建，不能把历史标签重推一遍
  tag="$(git describe --tags --abbrev=0 HEAD 2>/dev/null || true)"
  if [[ -n "$tag" ]]; then
    echo "[publish] 推送 tag：$tag"
    git push origin "$tag"
  else
    echo "[publish] 当前提交没有版本 tag，跳过推送"
  fi
fi

web=""
case "$remote_url" in
  *github.com[:/]*)
    web="$(printf '%s' "$remote_url" \
      | sed -E 's#^(ssh://)?(git@|https://)?[^/]*github\.com[:/]#https://github.com/#; s#\.git$##')"
    ;;
esac

if [[ -n "$web" ]]; then
  cat <<EOF

完成。后续步骤：
  1. 在 Actions 页面查看自动构建：$web/actions
  2. 发布版本：git tag v0.1.0 && git push origin v0.1.0
     Actions 会打包 macOS / Windows / Linux 产物并挂到 Release。
EOF
else
  cat <<'EOF'

完成。后续步骤：
  1. 在 GitHub 仓库的 Actions 页面查看自动构建结果。
  2. 发布版本：git tag v0.1.0 && git push origin v0.1.0
     Actions 会打包 macOS / Windows / Linux 产物并挂到 Release。
EOF
fi

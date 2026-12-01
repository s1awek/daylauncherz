#!/usr/bin/env bash
# Build DayLauncherZ and publish it to the Flatpak repository served by GitHub Pages
# (branch gh-pages, https://s1awek.github.io/daylauncherz/).
#
# Usage: tools/publish-flatpak-repo.sh [--push]
#   without --push: build, sign and update the repository in the gh-pages worktree only
#   with --push:    also commit and push gh-pages
#
# Needs: flatpak-builder, org.gnome.Sdk//51, git, gpg, and the signing key in $GNUPGHOME
# (default ~/.config/daylauncherz/gnupg). The key never leaves this machine.
set -euo pipefail

APP_ID=online.wellmade.DayLauncherZ
BRANCH=stable
SRC=$(cd "$(dirname "$0")/.." && pwd)
PAGES=${PAGES:-$SRC/.workspace/pages}
WORK=${WORK:-$SRC/.workspace/flatpak-build}
export GNUPGHOME=${GNUPGHOME:-$HOME/.config/daylauncherz/gnupg}
KEY=$(gpg --list-secret-keys --with-colons | awk -F: '/^fpr/{print $10; exit}')
[ -n "$KEY" ] || { echo "no signing key in $GNUPGHOME" >&2; exit 1; }

if [ ! -d "$PAGES/.git" ] && [ ! -f "$PAGES/.git" ]; then
    git -C "$SRC" fetch -q origin gh-pages 2>/dev/null || true
    if git -C "$SRC" rev-parse -q --verify origin/gh-pages >/dev/null; then
        git -C "$SRC" worktree add "$PAGES" gh-pages
    else
        git -C "$SRC" worktree add --orphan -b gh-pages "$PAGES"
    fi
fi

mkdir -p "$WORK"
flatpak-builder --force-clean --default-branch="$BRANCH" \
    --state-dir="$WORK/state" --repo="$PAGES/repo" \
    --gpg-sign="$KEY" --gpg-homedir="$GNUPGHOME" \
    "$WORK/build" "$SRC/$APP_ID.yml"

flatpak build-update-repo --title="DayLauncherZ" --default-branch="$BRANCH" \
    --gpg-sign="$KEY" --gpg-homedir="$GNUPGHOME" \
    --generate-static-deltas --prune --prune-depth=5 "$PAGES/repo"

PUBKEY=$(gpg --export "$KEY" | base64 -w0)
cat > "$PAGES/daylauncherz.flatpakrepo" <<EOF
[Flatpak Repo]
Title=DayLauncherZ
Url=https://s1awek.github.io/daylauncherz/repo/
Homepage=https://github.com/s1awek/daylauncherz
Comment=DayLauncherZ, a DayZ server browser for Linux
Icon=https://s1awek.github.io/daylauncherz/icon.png
GPGKey=$PUBKEY
EOF
cat > "$PAGES/$APP_ID.flatpakref" <<EOF
[Flatpak Ref]
Name=$APP_ID
Branch=$BRANCH
Title=DayLauncherZ
Url=https://s1awek.github.io/daylauncherz/repo/
SuggestRemoteName=daylauncherz
Homepage=https://github.com/s1awek/daylauncherz
Icon=https://s1awek.github.io/daylauncherz/icon.png
RuntimeRepo=https://dl.flathub.org/repo/flathub.flatpakrepo
IsRuntime=false
GPGKey=$PUBKEY
EOF
cp "$SRC/data/icons/daylauncherz-128.png" "$PAGES/icon.png"
cp "$SRC/tools/pages-index.html" "$PAGES/index.html"
touch "$PAGES/.nojekyll"

if [ "${1:-}" = "--push" ]; then
    git -C "$PAGES" add -A .
    git -C "$PAGES" commit -q -m "Publish $(git -C "$SRC" describe --tags --always)"
    git -C "$PAGES" push -q origin gh-pages
    echo "pushed"
fi

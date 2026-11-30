#!/bin/sh

# dont run this directly!
# this is supposed to be run at runtime by docker, we git pull here so that
# git commands (including hot restarts) are possible when running
# if you are using docker, deploy the provided Dockerfile
# if not, just start bot.py (or creator.py if clustering)

set -eu

: "${GIT_REPO:?Set GIT_REPO to the repository URL}"
: "${GIT_BRANCH:=main}"
APP_DIR=/data/repo

if [ -e "$APP_DIR" ] && [ ! -d "$APP_DIR/.git" ]; then
    echo "Removing incomplete checkout at $APP_DIR"
    rm -rf -- "$APP_DIR"
fi


if [ ! -d "$APP_DIR/.git" ]; then
    git clone --branch "$GIT_BRANCH" --single-branch "$GIT_REPO" "$APP_DIR"
else
    git -C "$APP_DIR" fetch origin "$GIT_BRANCH"
    git -C "$APP_DIR" pull --ff-only origin "$GIT_BRANCH"
fi

mkdir -p /data
ln -sf /data/cursor.txt "$APP_DIR/cursor.txt"
mkdir -p "$APP_DIR/config"
ln -sf /data/emojis_cache.json "$APP_DIR/config/emojis_cache.json"
ln -sfn /data/stats.py "$APP_DIR/stats.py"

cd "$APP_DIR"

# edit this to "bot.py" if not clustering
exec python creator.py

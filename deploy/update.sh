#!/bin/sh
# Brings the server up to date with main: compose files and Caddyfile from git,
# the app image from GitHub's registry. The deploy workflow runs it over SSH.
#
# Everything is inside main(), so the shell has read the whole script before
# `git pull` can change this file under it.
set -eu

main() {
    cd "$(dirname "$0")"
    git pull --ff-only --quiet
    docker compose pull --quiet app
    docker compose up -d --remove-orphans
    docker image prune -f >/dev/null
    echo "Running $(docker compose images app --format '{{.Repository}}:{{.Tag}}' 2>/dev/null | tail -1)"
}

main "$@"
exit

#!/bin/sh
# Brings the server up to date with main: compose files and Caddyfile from git,
# the app image from GitHub's registry. The deploy workflow runs it over SSH as
# `update.sh --settings` and sends the Supabase settings (GitHub secrets) on
# stdin as KEY=value lines. Run by hand, without --settings, it leaves .env alone.
#
# Everything is inside main(), so the shell has read the whole script before
# `git pull` can change this file under it.
set -eu

# Settings sent on stdin replace the same keys in .env. Only these keys are
# taken, and a missing or empty value leaves the one in .env alone.
apply_settings() {
    incoming=$(cat)
    for key in SUPABASE_URL SUPABASE_KEY; do
        line=$(printf '%s\n' "$incoming" | grep "^$key=." | tail -n 1 || true)
        [ -n "$line" ] || continue
        (
            umask 077
            { grep -v "^$key=" .env 2>/dev/null || true; printf '%s\n' "$line"; } > .env.new
        )
        mv .env.new .env
    done
}

main() {
    cd "$(dirname "$0")"
    if [ "${1:-}" = --settings ]; then
        apply_settings
    fi
    git pull --ff-only --quiet
    # The registry's copy is the one the workflow tested. If it can't be pulled
    # (the package is still private, say), build the same commit here instead.
    docker compose pull --quiet app || docker compose build --quiet app
    docker compose up -d --remove-orphans
    docker image prune -f >/dev/null
}

main "$@"
exit

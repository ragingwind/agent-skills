#!/bin/sh

install_foreman() (
    set -eu
    if [ "$#" -eq 0 ] && [ ! -t 0 ]; then
        if ! ( : </dev/tty ) 2>/dev/null; then
            printf '%s\n' 'install.sh: pass --harness codex, --harness claude, or --harness antigravity when no terminal is available' >&2
            exit 1
        fi
        exec </dev/tty
    fi

    foreman_installer=$(mktemp)
    trap 'rm -f "$foreman_installer"' 0
    curl -fsSL https://raw.githubusercontent.com/ragingwind/agent-skills/main/plugins/agent-foreman/scripts/install.py -o "$foreman_installer"
    python3 "$foreman_installer" "$@"
)

install_foreman "$@"

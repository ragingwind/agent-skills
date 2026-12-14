#!/bin/sh

main() {
    set -eu

    raw_base="${AGENT_SKILLS_RAW_URL:-https://raw.githubusercontent.com/ragingwind/agent-skills/main}"
    agents_dir="$HOME/.agents"
    claude_dir="${CLAUDE_CONFIG_DIR:-$HOME/.claude}"

    if [ "${1:-}" = "-h" ] || [ "${1:-}" = "--help" ]; then
        cat <<'EOF'
Usage: scripts/install.sh

Installs user/AGENTS.md to ~/.agents/AGENTS.md and ~/.claude/CLAUDE.md.
Backs up any existing unmanaged file to <target>.bak.<YYYYMMDD-HHMMSS>.
Can also run remotely via:
  curl -fsSL https://raw.githubusercontent.com/ragingwind/agent-skills/main/scripts/install.sh | sh
EOF
        exit 0
    fi
    if [ "$#" -gt 0 ]; then
        echo "Unknown option: $1" >&2
        exit 2
    fi

    backup_if_needed() {
        target="$1"
        if [ -e "$target" ] || [ -L "$target" ]; then
            timestamp=$(date +%Y%m%d-%H%M%S)
            backup="$target.bak.$timestamp"
            if [ -e "$backup" ] || [ -L "$backup" ] || { [ -d "$target" ] && [ ! -L "$target" ]; }; then
                echo "Cannot safely back up $target" >&2
                exit 1
            fi
            mv "$target" "$backup"
            echo "Backed up $target to $backup"
        fi
    }

    install_link() {
        source_file="$1"
        target="$2"

        test -f "$source_file" || { echo "Missing $source_file" >&2; exit 1; }
        mkdir -p "$(dirname "$target")"

        if [ -L "$target" ]; then
            current=$(readlink "$target")
            if [ "$current" = "$source_file" ]; then
                echo "Already linked $target"
                return
            fi
        fi

        backup_if_needed "$target"
        ln -s "$source_file" "$target"
        echo "Linked $target to $source_file"
    }

    root=""
    if [ -f "$0" ]; then
        candidate=$(CDPATH= cd "$(dirname "$0")/.." 2>/dev/null && pwd -P || true)
        if [ -n "$candidate" ] && [ -f "$candidate/user/AGENTS.md" ]; then
            root="$candidate"
        fi
    fi

    if [ -n "$root" ]; then
        install_link "$root/user/AGENTS.md" "$agents_dir/AGENTS.md"
        install_link "$root/user/CLAUDE.md" "$claude_dir/CLAUDE.md"
        return
    fi

    command -v curl >/dev/null 2>&1 || { echo "curl is required for remote installation" >&2; exit 1; }
    mkdir -p "$agents_dir"
    tmp_file=$(mktemp "$agents_dir/.AGENTS.md.XXXXXX")
    trap 'rm -f "$tmp_file"' 0
    curl -fsSL "$raw_base/user/AGENTS.md" -o "$tmp_file"

    agents_target="$agents_dir/AGENTS.md"
    if [ -f "$agents_target" ] && [ ! -L "$agents_target" ] && cmp -s "$tmp_file" "$agents_target"; then
        rm -f "$tmp_file"
        trap - 0
        echo "Already up to date $agents_target"
    else
        backup_if_needed "$agents_target"
        mv "$tmp_file" "$agents_target"
        trap - 0
        echo "Installed $agents_target"
    fi

    install_link "$agents_target" "$claude_dir/CLAUDE.md"
}

main "$@"

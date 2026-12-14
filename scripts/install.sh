#!/bin/sh

main() {
    set -eu

    raw_base="${AGENT_SKILLS_RAW_URL:-https://raw.githubusercontent.com/ragingwind/agent-skills/main}"
    claude_dir="${CLAUDE_CONFIG_DIR:-$HOME/.claude}"
    codex_dir="${CODEX_HOME:-$HOME/.codex}"
    antigravity_dir="$HOME/.gemini/config"

    usage() {
        cat <<'EOF'
Usage: scripts/install.sh [--harness claude|codex|antigravity]... [--all]

Links user/ instructions into each selected harness directory:
  claude       ${CLAUDE_CONFIG_DIR:-~/.claude}/CLAUDE.md -> user/CLAUDE.md
  codex        ${CODEX_HOME:-~/.codex}/AGENTS.md         -> user/AGENTS.md
  antigravity  ~/.gemini/config/AGENTS.md               -> user/AGENTS.md

With no options, links every harness detected on this machine.
Can also run remotely via:
  curl -fsSL https://raw.githubusercontent.com/ragingwind/agent-skills/main/scripts/install.sh | sh
EOF
    }

    selected=""
    all=0
    while [ "$#" -gt 0 ]; do
        case "$1" in
            -h|--help)
                usage
                exit 0
                ;;
            --all)
                all=1
                shift
                ;;
            --harness)
                [ "$#" -ge 2 ] || { echo "--harness requires a value" >&2; exit 2; }
                selected="$selected $2"
                shift 2
                ;;
            --harness=*)
                selected="$selected ${1#*=}"
                shift
                ;;
            *)
                echo "Unknown option: $1" >&2
                usage >&2
                exit 2
                ;;
        esac
    done

    if [ "$all" -eq 1 ]; then
        selected="claude codex antigravity"
    elif [ -z "$selected" ]; then
        if [ -d "$claude_dir" ] || command -v claude >/dev/null 2>&1; then
            selected="$selected claude"
        fi
        if [ -d "$codex_dir" ] || command -v codex >/dev/null 2>&1; then
            selected="$selected codex"
        fi
        if [ -d "$antigravity_dir" ] || command -v agy >/dev/null 2>&1; then
            selected="$selected antigravity"
        fi
        if [ -z "$selected" ]; then
            echo "No supported harness detected; pass --harness claude|codex|antigravity or --all" >&2
            exit 1
        fi
    fi

    for harness in $selected; do
        case "$harness" in
            claude|codex|antigravity) ;;
            *)
                echo "Unknown harness: $harness (choose claude, codex, or antigravity)" >&2
                exit 2
                ;;
        esac
    done

    root=""
    if [ -f "$0" ]; then
        candidate=$(CDPATH= cd "$(dirname "$0")/.." 2>/dev/null && pwd -P || true)
        if [ -n "$candidate" ] && [ -f "$candidate/user/AGENTS.md" ]; then
            root="$candidate"
        fi
    fi

    if [ -z "$root" ]; then
        command -v curl >/dev/null 2>&1 || { echo "curl is required for remote installation" >&2; exit 1; }
        root="${XDG_DATA_HOME:-$HOME/.local/share}/agent-skills"
        mkdir -p "$root/user"
        tmp_file=$(mktemp "$root/user/.AGENTS.md.XXXXXX")
        trap 'rm -f "$tmp_file"' 0
        curl -fsSL "$raw_base/user/AGENTS.md" -o "$tmp_file"
        mv "$tmp_file" "$root/user/AGENTS.md"
        trap - 0
        ln -sf AGENTS.md "$root/user/CLAUDE.md"
    fi

    install_link() {
        source_name="$1"
        target_dir="$2"
        target_name="$3"
        source_file="$root/user/$source_name"
        target="$target_dir/$target_name"

        test -f "$source_file" || { echo "Missing $source_file" >&2; exit 1; }
        mkdir -p "$target_dir"

        if [ -L "$target" ]; then
            current=$(readlink "$target")
            if [ "$current" = "$source_file" ]; then
                echo "Already linked $target"
                return
            fi
            case "$current" in
                "$root/global/"*)
                    rm "$target"
                    ln -s "$source_file" "$target"
                    echo "Updated $target to $source_file"
                    return
                    ;;
            esac
        fi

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

        ln -s "$source_file" "$target"
        echo "Linked $target to $source_file"
    }

    seen=" "
    for harness in $selected; do
        case "$seen" in
            *" $harness "*) continue ;;
        esac
        seen="$seen$harness "
        case "$harness" in
            claude)      install_link CLAUDE.md "$claude_dir" CLAUDE.md ;;
            codex)       install_link AGENTS.md "$codex_dir" AGENTS.md ;;
            antigravity) install_link AGENTS.md "$antigravity_dir" AGENTS.md ;;
        esac
    done
}

main "$@"

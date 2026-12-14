#!/bin/sh
set -eu

root=$(CDPATH= cd "$(dirname "$0")/.." && pwd -P)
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
EOF
}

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

run_harness() {
    case "$1" in
        claude)      install_link CLAUDE.md "$claude_dir" CLAUDE.md ;;
        codex)       install_link AGENTS.md "$codex_dir" AGENTS.md ;;
        antigravity) install_link AGENTS.md "$antigravity_dir" AGENTS.md ;;
        *)
            echo "Unknown harness: $1 (choose claude, codex, or antigravity)" >&2
            exit 2
            ;;
    esac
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

seen=" "
for harness in $selected; do
    case "$seen" in
        *" $harness "*) continue ;;
    esac
    seen="$seen$harness "
    run_harness "$harness"
done

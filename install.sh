#!/bin/sh
# Makes the rce skill of this checkout available to Claude Code on macOS and Linux.
#
#   sh install.sh
#
# Links <checkout>/rce to ~/.claude/skills/rce (so `git pull` in the checkout updates the skill),
# then runs the environment check, which creates the skill's private virtualenv on first use.
set -e
here=$(cd "$(dirname "$0")" && pwd)
skill="$here/rce"

[ -f "$skill/SKILL.md" ] || { echo "no rce/SKILL.md next to this script" >&2; exit 1; }
mkdir -p "$HOME/.claude/skills"
# two skills: /rce (every day) and /rce-full (the exact picture from the start)
for name in rce rce-full; do
    target="$HOME/.claude/skills/$name"
    if [ -e "$target" ]; then
        echo "A skill named $name is already installed at $target - leaving it as it is."
    else
        ln -s "$here/$name" "$target"
        echo "Linked $target -> $here/$name"
    fi
done

if ! command -v python3 >/dev/null 2>&1; then
    echo "python3 was not found. Install Python 3.11 - 3.13, then run this script again." >&2
    exit 1
fi
python3 "$skill/scripts/rce.py" doctor
echo
echo "Done. Start Claude Code and type /rce   (the first call builds the exact picture of your network; /rce-full repeats that later)"

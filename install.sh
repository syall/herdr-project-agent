#!/bin/sh
# Installs the Project Agent: the Herdr mod, and its runtime (prompts, hooks, commands,
# the personal profile) into ~/.config/herdr-pa. Safe to run again; it only copies files.
#   ./install.sh            install on this machine
#   ./install.sh --check    list installed files that differ from this repo
#   ./install.sh --on NAME  after installing here, copy the runtime to another Herdr machine
set -e
here=$(cd "$(dirname "$0")" && pwd)
APP=${HERDR_APP_HOME:-$HOME/.config/herdr-app}
PA=${HERDR_PA_HOME:-$HOME/.config/herdr-pa}
check=0; [ "$1" = "--check" ] && check=1 && shift
drift=0
# copy <folder in this repo> <destination>: installs every file, deletes nothing.
# With --check it only reports files that differ from what is installed.
# t-201: never what .gitignore names (compiled code a test or a run left, backups, editor files), so a checkout
# where Python ran installs what a clean one does, as pa-sync and the installed.json hash skip them too.
copy() {
  (cd "$here/$1" && find . -name __pycache__ -prune -o -type f ! -name .DS_Store ! -name '*.pyc' ! -name '*.bak-*' \
    ! -name gpui-kit.d.ts ! -name jsconfig.json -print) | while read -r f; do
    src="$here/$1/$f"; dst="$2/${f#./}"
    if cmp -s "$src" "$dst"; then continue; fi
    if [ "$check" = 1 ]; then echo "differs: $dst"; else mkdir -p "$(dirname "$dst")"; cp -p "$src" "$dst"; echo "installed $dst"; fi
  done
}

copy runtime "$PA"
[ -d "$APP/mods" ] && copy mods "$APP/mods"
[ "$check" = 1 ] && exit 0
chmod +x "$PA"/tools/*.py "$PA"/core/hooks/*.sh
mkdir -p "$PA/spaces" "$HOME/.local/bin"
[ -f "$PA/config.json" ] || printf '{\n  "version": 1,\n  "defaultProfile": "personal"\n}\n' > "$PA/config.json"
# t-147: the commands of pa.py, pa_hooks.py, pa_costs.py, pa_places.py and pa_handoff.py go through one launcher
# that runs their code from the compiled-code cache (see pa_launch.py); it lists them itself.
for n in $("$PA/tools/pa_launch.py" --names); do ln -sfn "$PA/tools/pa_launch.py" "$HOME/.local/bin/$n"; done
for n in pa-queue; do ln -sfn "$PA/tools/pa_queue.py" "$HOME/.local/bin/$n"; done
for n in pa-reviews; do ln -sfn "$PA/tools/pa_reviews.py" "$HOME/.local/bin/$n"; done
for n in pa-phone; do ln -sfn "$PA/tools/pa_phone.py" "$HOME/.local/bin/$n"; done
for n in pa-slack-live pa-slack-say; do ln -sfn "$PA/tools/pa_slack_live.py" "$HOME/.local/bin/$n"; done
for n in pa-push-main pa-push-allow; do ln -sfn "$PA/tools/pa_push.py" "$HOME/.local/bin/$n"; done
# Every file the checkout tracks is scanned here, as most are not installed; a copy that is not a checkout checks the core.
if [ -e "$here/.git" ]; then
  "$HOME/.local/bin/pa-core-check" --repo "$here"
else
  "$HOME/.local/bin/pa-core-check"
fi
# Last: installed.json, the hashes of what is installed now, and the commit it came from (t-037).
# A launcher compares what it loaded with it ("older code" in pa-peers and pa-doctor).
if commit=$(git -C "$here" rev-parse HEAD 2>/dev/null); then
  dirty=; [ -n "$(git -C "$here" status --porcelain 2>/dev/null)" ] && dirty=--dirty
  "$HOME/.local/bin/pa-stamp" --commit "$commit" $dirty
else
  "$HOME/.local/bin/pa-stamp"
fi
[ "$1" = "--on" ] && [ -n "$2" ] && "$HOME/.local/bin/pa-sync" --on "$2"
echo "Project Agent installed. Add the mod to a layout (see RECIPE.md, Built from)."

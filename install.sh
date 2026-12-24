#!/bin/sh
# Installs Lead Sheets for this user only, in ~/.lead-sheets. Run it again to repair or update.
# Your songs live in ~/.lead-sheets/data and are never replaced.
set -eu
home="${LEAD_SHEETS_HOME:-$HOME/.lead-sheets}"
archive="${LEAD_SHEETS_ARCHIVE:-https://codeload.github.com/Will-Hoppe/lead-sheets/tar.gz/refs/heads/main}"
case "$(uname -s)" in Darwin|Linux) ;; *) echo "This installer is for Mac and Linux." >&2; exit 1;; esac
[ "$(id -u)" -ne 0 ] || [ -n "${LEAD_SHEETS_ALLOW_ROOT:-}" ] || { echo "Run this without sudo." >&2; exit 1; }

echo "Setting up Lead Sheets. This takes a minute or two."
mkdir -p "$home/bin"
chmod 700 "$home"
scratch="$(mktemp -d)"
trap 'rm -rf "$scratch"' EXIT INT TERM

if [ ! -x "$home/bin/uv" ]; then
  # uv brings its own Python, so nothing else on the computer is needed or changed.
  curl -fsSL https://github.com/astral-sh/uv/releases/latest/download/uv-installer.sh -o "$scratch/uv.sh"
  UV_UNMANAGED_INSTALL="$home/bin" sh "$scratch/uv.sh" --quiet
fi
curl -fsSL "$archive" -o "$scratch/app.tar.gz"
mkdir "$scratch/app"
tar -xzf "$scratch/app.tar.gz" -C "$scratch/app" --strip-components 1

export LEAD_SHEETS_HOME="$home"
PYTHONPATH="$scratch/app/lead-sheets:$scratch/app/music-server" "$home/bin/uv" run --quiet --no-project --python 3.13 python - "$scratch/app" <<'PY'
import sys
from pathlib import Path
from lead_sheets import config, updates
version = updates.prepare(Path(sys.argv[1]))
if (config.DATA / "music.sqlite3").is_file():
    import shutil, time
    copy = config.BACKUPS / ("before-install-" + time.strftime("%Y-%m-%d-%H%M%S"))
    shutil.copytree(config.DATA, copy)
updates.switch(version)
PY
cat > "$home/bin/lead-sheets" <<EOF
#!/bin/sh
export LEAD_SHEETS_HOME="$home"
exec "$home/bin/uv" run --quiet --no-project --python 3.13 python "$home/launcher.py" "\$@"
EOF
chmod 755 "$home/bin/lead-sheets"

# Make the command available in new Terminal windows.
line="export PATH=\"$home/bin:\$PATH\"  # Lead Sheets"
for profile in "$HOME/.zprofile" "$HOME/.bash_profile"; do
  if [ "$profile" = "$HOME/.zprofile" ] || [ -f "$profile" ]; then
    grep -qF "# Lead Sheets" "$profile" 2>/dev/null || printf '\n%s\n' "$line" >> "$profile"
  fi
done

"$home/bin/lead-sheets" finish-install ${LEAD_SHEETS_NO_AUTOSTART:+--no-autostart}
[ -z "${LEAD_SHEETS_NO_AUTOSTART:-}" ] || exit 0

if [ -r /dev/tty ]; then
  printf '\nWhich AI plan do you have? It lets you ask for edits in plain words.\n  1  Claude\n  2  ChatGPT\n  3  Neither, or later\nType 1, 2 or 3: '
  read -r choice < /dev/tty || choice=3
  case "$choice" in
    1) "$home/bin/lead-sheets" connect claude < /dev/tty || true;;
    2) "$home/bin/lead-sheets" connect chatgpt < /dev/tty || true;;
  esac
fi
"$home/bin/lead-sheets" open

#!/bin/sh
# Installs Lead Sheets for this user only, in ~/.lead-sheets. Run it again to repair or update.
# Your songs live in ~/.lead-sheets/data and are never replaced.
set -eu

offline() {
  echo "" >&2
  echo "This computer could not reach $1, so the setup stopped. Nothing is broken and no songs were touched." >&2
  echo "Check the internet connection, turn off any VPN or ad blocker, and run the same command again." >&2
  exit 1
}

# Tries for about half a minute, because a sleepy Wi-Fi or a slow address lookup usually comes back.
download() {  # address, file, the name to show
  for pause in 2 4 8 15 0; do
    code=0
    curl -fsSL --connect-timeout 15 "$1" -o "$2" 2>"$scratch/problem" || code=$?
    case "$code" in
      0) return 0;;
      22) case "$(cat "$scratch/problem")" in *" 5"[0-9][0-9]*|*" 429"*) ;; *) break;; esac;;  # an answer that will not change
      5|6|7|16|18|28|35|52|55|56|92) ;;
      *) break;;
    esac
    [ "$pause" -eq 0 ] || { echo "Could not reach $3. Trying again…"; sleep "$pause"; }
  done
  case "$code" in 5|6|7|16|18|28|35|52|55|56|92) offline "$3";; esac
  echo "The download from $3 did not work: $(cat "$scratch/problem")" >&2
  exit 1
}

# uv retries by itself; this gives it a second and third chance after a longer break.
patiently() {
  for pause in 5 15 0; do
    "$@" 2>"$scratch/problem" && return 0
    [ "$pause" -eq 0 ] || { echo "A download did not finish. Trying again…"; sleep "$pause"; }
  done
  cat "$scratch/problem" >&2
  if grep -qiE "resolve|dns|connect|timed out|sending request|failed to (download|fetch)" "$scratch/problem"; then offline github.com; fi
  echo "The setup stopped here. No songs were touched, and you can run the same command again." >&2
  exit 1
}

# Everything is in one function, so a download of this file that is cut short runs nothing.
main() {
home="${LEAD_SHEETS_HOME:-$HOME/.lead-sheets}"
archive="${LEAD_SHEETS_ARCHIVE:-https://codeload.github.com/Will-Hoppe/lead-sheets/tar.gz/refs/heads/main}"
case "$(uname -s)" in Darwin|Linux) ;; *) echo "This installer is for Mac and Linux." >&2; exit 1;; esac
if [ "$(uname -s)" = Darwin ] && [ "$(sw_vers -productVersion | cut -d. -f1)" -lt 13 ]; then
  echo "Lead Sheets needs macOS 13 (Ventura) or newer. This Mac has $(sw_vers -productVersion)." >&2; exit 1
fi
[ "$(id -u)" -ne 0 ] || [ -n "${LEAD_SHEETS_ALLOW_ROOT:-}" ] || { echo "Run this without sudo." >&2; exit 1; }

echo "Setting up Lead Sheets. This takes a minute or two."
mkdir -p "$home/bin"
chmod 700 "$home"
scratch="$(mktemp -d)"
trap 'rm -rf "$scratch"' EXIT INT TERM

if [ ! -x "$home/bin/uv" ]; then
  # uv brings its own Python, so nothing else on the computer is needed or changed.
  download https://github.com/astral-sh/uv/releases/latest/download/uv-installer.sh "$scratch/uv.sh" github.com
  patiently env UV_UNMANAGED_INSTALL="$home/bin" sh "$scratch/uv.sh" --quiet
fi
download "$archive" "$scratch/app.tar.gz" github.com
mkdir "$scratch/app"
tar -xzf "$scratch/app.tar.gz" -C "$scratch/app" --strip-components 1

export LEAD_SHEETS_HOME="$home"
# Only uv's own Python: looking at Apple's placeholder would make a new Mac offer its developer tools.
export UV_PYTHON_PREFERENCE=only-managed
patiently "$home/bin/uv" run --quiet --no-project --python 3.13 python -c ""
PYTHONPATH="$scratch/app/lead-sheets:$scratch/app/music-server" "$home/bin/uv" run --quiet --no-project --python 3.13 python - "$scratch/app" <<'PY'
import sys
from pathlib import Path
from lead_sheets import config, updates
try:
    version = updates.prepare(Path(sys.argv[1]))
except RuntimeError as error:
    raise SystemExit(f"\n{error}\nNo songs were touched. You can run the same command again.")
if (config.DATA / "music.sqlite3").is_file():
    import shutil, time
    copy = config.BACKUPS / ("before-install-" + time.strftime("%Y-%m-%d-%H%M%S"))
    shutil.copytree(config.DATA, copy)
updates.switch(version)
PY
cat > "$home/bin/lead-sheets" <<EOF
#!/bin/sh
export LEAD_SHEETS_HOME="$home" UV_PYTHON_PREFERENCE=only-managed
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
  printf '\nWhich AI plan do you have? It lets you ask for edits in plain words.\n  1  Claude (a paid plan)\n  2  ChatGPT\n  3  Neither, or later\nType 1, 2 or 3: '
  read -r choice < /dev/tty || choice=3
  case "$choice" in
    1) "$home/bin/lead-sheets" connect claude < /dev/tty || true;;
    2) "$home/bin/lead-sheets" connect chatgpt < /dev/tty || true;;
  esac
fi
"$home/bin/lead-sheets" open
}
main

#!/bin/sh
# Installs Intoxicated Revolution for the current user, in place of Intoxicated. Use "./install.sh remove" to uninstall;
# instances and their logins are kept.
set -eu
cd "$(dirname "$0")"
id=org.intoxicated.Intoxicated
share=${XDG_DATA_HOME:-$HOME/.local/share}
lib=$HOME/.local/lib/intoxicated
bin=$HOME/.local/bin
icons=$share/icons/hicolor
desktop=$share/applications/$id.desktop
files="intoxicated.py intoxicated_gui.py desktop.py side_screen.py macro_bridge.py macro_data.py nightcap.py report.py roblox_data.py sober.py studio.py theme.py tray.py tuck.py"

if [ "${1:-}" = remove ]; then
    # Give Roblox links back to the previous program before our menu entry disappears.
    if [ -f "$lib/intoxicated_gui.py" ]; then
        python3 "$lib/intoxicated_gui.py" --restore-links ||
            echo "Warning: could not restore the Roblox link handler" >&2
    fi
    for f in $files; do rm -f "$lib/$f"; done
    rm -f "$lib/hero.png"
    rm -rf "$lib/__pycache__"
    rmdir "$lib" 2>/dev/null || true
    for s in 48 128 512; do rm -f "$icons/${s}x$s/apps/$id.png"; done
    rm -f "$bin/intoxicated" "$desktop" "$icons/scalable/apps/$id.svg"
    echo "Removed. Instances are still in $share/intoxicated"
    exit
fi

command -v mocktail >/dev/null || echo "Warning: Nightcap is not installed (nightcap-bin)" >&2
for tool in pasta python3; do
    command -v $tool >/dev/null || echo "Warning: $tool is not installed" >&2
done
for tool in sway Xwayland openbox wayvnc vncviewer xrandr xdotool; do
    command -v $tool >/dev/null || echo "Note: separate desktops also need $tool" >&2
done
python3 -c 'import gi; gi.require_version("Adw", "1")' 2>/dev/null ||
    echo "Warning: PyGObject or libadwaita is not installed" >&2

rm -f "$lib/android.py" "$lib/sober_data.py"  # files of earlier versions
for f in $files; do install -Dm755 "$f" "$lib/$f"; done
install -Dm644 data/hero.png "$lib/hero.png"
rm -f "$icons/scalable/apps/$id.svg"  # icon used by earlier versions
for s in 48 128 512; do install -Dm644 "data/$id-$s.png" "$icons/${s}x$s/apps/$id.png"; done
mkdir -p "$bin" "$(dirname "$desktop")"
ln -sf "$lib/intoxicated.py" "$bin/intoxicated"
# No MimeType here: that could make Intoxicated the Roblox link handler without asking.
cat > "$desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Intoxicated Revolution
Comment=Run several Roblox instances side by side, also with Revolution Macro
Exec=python3 "$lib/intoxicated_gui.py" %u
Icon=$id
Terminal=false
Categories=Game;
Keywords=roblox;nightcap;sober;multi;instance;macro;
EOF
echo "Installed. Open Intoxicated Revolution from your app menu, or run: intoxicated list"

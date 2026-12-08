#!/bin/sh
# Install Tailscale GUI for the current user and add it to the app menu.
set -e
APP_ID=io.github.khanjubayer.TailscaleGui
DEST="$HOME/.local/share/tailscale-gui"
APPS="$HOME/.local/share/applications"

mkdir -p "$DEST" "$APPS"
install -m 755 "$(dirname "$0")/tailscale_gui.py" "$DEST/tailscale_gui.py"

cat > "$APPS/$APP_ID.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Tailscale
Comment=Connect to your tailnet and manage Tailscale
Exec=python3 $DEST/tailscale_gui.py
Icon=network-vpn
Terminal=false
Categories=Network;
Keywords=vpn;tailscale;tailnet;
StartupNotify=true
EOF

update-desktop-database "$APPS" 2>/dev/null || true
echo "Installed. Open \"Tailscale\" from your app menu."

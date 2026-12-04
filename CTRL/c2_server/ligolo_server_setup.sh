#!/bin/bash
##############################################################################
# ligolo-ng Server Setup for CTRL Toolkit
##############################################################################
# Sets up and runs ligolo-ng server for CTRL C2 communications.
#
# Usage:
#   ./ligolo_server_setup.sh [SERVER_HOST] [PORT]
#
# Example:
#   ./ligolo_server_setup.sh hui228.ru 7000
##############################################################################

set -e

# ──────────────────────────────────────────────────────────────────
# Configuration
# ──────────────────────────────────────────────────────────────────

SERVER_HOST="${1:-0.0.0.0}"
SERVER_PORT="${2:-7000}"
LIGOLO_BINARY="ligolo-proxy"
LOG_FILE="/tmp/ligolo-server.log"

echo "╔═══════════════════════════════════════════════════════════╗"
echo "║  ligolo-ng Server Setup for CTRL                         ║"
echo "╚═══════════════════════════════════════════════════════════╝"
echo ""
echo "Configuration:"
echo "  Listen Address: $SERVER_HOST:$SERVER_PORT"
echo "  Log File:       $LOG_FILE"
echo ""

# ──────────────────────────────────────────────────────────────────
# Check if ligolo-ng server binary exists
# ──────────────────────────────────────────────────────────────────

if ! command -v $LIGOLO_BINARY &> /dev/null; then
    echo "[!] Error: $LIGOLO_BINARY not found in PATH"
    echo ""
    echo "Download ligolo-ng from:"
    echo "  https://github.com/nicocha30/ligolo-ng/releases"
    echo ""
    echo "Extract and place ligolo-proxy in PATH or current directory"
    echo ""
    exit 1
fi

LIGOLO_VERSION=$($LIGOLO_BINARY -version 2>&1 | head -n1 || echo "unknown")
echo "[+] Found ligolo-proxy: $LIGOLO_VERSION"
echo ""

# ──────────────────────────────────────────────────────────────────
# Setup interface (Linux only)
# ──────────────────────────────────────────────────────────────────

if [ "$(uname)" == "Linux" ]; then
    echo "[*] Setting up ligolo interface..."
    
    # Check if ligolo interface exists
    if ! ip link show ligolo &> /dev/null; then
        echo "  → Creating ligolo interface"
        sudo ip tuntap add user $(whoami) mode tun ligolo
        sudo ip link set ligolo up
    else
        echo "  ✓ ligolo interface already exists"
    fi
    
    # Add route for internal networks (example: 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16)
    echo "  → Adding routes for private networks"
    sudo ip route add 10.0.0.0/8 dev ligolo 2>/dev/null || true
    sudo ip route add 172.16.0.0/12 dev ligolo 2>/dev/null || true
    sudo ip route add 192.168.0.0/16 dev ligolo 2>/dev/null || true
    
    echo "  ✓ Interface configured"
    echo ""
fi

# ──────────────────────────────────────────────────────────────────
# Start ligolo-ng server
# ──────────────────────────────────────────────────────────────────

echo "[*] Starting ligolo-ng server..."
echo "    Listen: $SERVER_HOST:$SERVER_PORT"
echo "    Log:    $LOG_FILE"
echo ""
echo "Press Ctrl+C to stop"
echo "════════════════════════════════════════════════════════════"
echo ""

# Run server with self-signed cert and logging
$LIGOLO_BINARY \
    -selfcert \
    -laddr "$SERVER_HOST:$SERVER_PORT" \
    2>&1 | tee "$LOG_FILE"

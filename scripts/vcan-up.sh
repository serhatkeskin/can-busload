#!/usr/bin/env bash
# Create a virtual CAN FD interface (Linux). Usage: scripts/vcan-up.sh [vcan0]
set -euo pipefail
name="${1:-vcan0}"
if ip link show "$name" >/dev/null 2>&1; then
    exit 0
fi
sudo modprobe vcan
sudo ip link add dev "$name" type vcan
sudo ip link set "$name" mtu 72 # CANFD_MTU: without it the interface only carries Classical CAN
sudo ip link set up "$name"
ip -details link show "$name"

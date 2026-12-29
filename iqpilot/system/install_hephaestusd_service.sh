#!/usr/bin/bash
set -e

SERVICE_NAME="hephaestusd.service"
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
exec bash "$SCRIPT_DIR/install_iqpilot_service.sh" "$SERVICE_NAME" --device-service

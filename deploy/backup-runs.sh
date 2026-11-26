#!/usr/bin/env bash
set -euo pipefail

BACKUP_DIR=${1:-/var/backups/yinglei}
mkdir -p "$BACKUP_DIR"
tar -czf "$BACKUP_DIR/runs-$(date +%Y%m%d-%H%M%S).tar.gz" -C /opt/yinglei runs
find "$BACKUP_DIR" -type f -name 'runs-*.tar.gz' -mtime +14 -delete

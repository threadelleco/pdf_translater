#!/usr/bin/env bash
# After copying a newer app folder to ~/crochet-app: install new packages and restart.
set -euo pipefail
cd "$HOME/crochet-app"
venv/bin/pip install -q -r requirements.txt
sudo systemctl restart crochet
echo "Updated and restarted."

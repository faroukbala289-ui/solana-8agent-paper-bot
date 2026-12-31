#!/usr/bin/env bash
set -euo pipefail

REPO_URL="${1:-https://github.com/faroukbala289-ui/solana-8agent-paper-bot.git}"
INSTALL_DIR="/opt/solana-8agent-paper-bot"

echo "==> Mise à jour des paquets système..."
sudo apt-get update -y
sudo apt-get install -y git python3 python3-venv python3-pip

if [ -d "$INSTALL_DIR/.git" ]; then
  echo "==> Dépôt existant trouvé, mise à jour..."
  sudo git -C "$INSTALL_DIR" pull --ff-only
else
  echo "==> Clonage du dépôt dans $INSTALL_DIR..."
  sudo git clone "$REPO_URL" "$INSTALL_DIR"
  sudo chown -R "$USER:$USER" "$INSTALL_DIR"
fi

cd "$INSTALL_DIR"
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -e .

mkdir -p data docs/data

echo "==> Installation du service systemd..."
sudo cp deploy/solana-paper-bot.service /etc/systemd/system/solana-paper-bot.service
sudo sed -i "s|/opt/solana-8agent-paper-bot|$INSTALL_DIR|g" /etc/systemd/system/solana-paper-bot.service
sudo systemctl daemon-reload
sudo systemctl enable --now solana-paper-bot

echo ""
echo "Installation terminée !"
echo "Statut du service : sudo systemctl status solana-paper-bot"
echo "Logs en direct    : sudo journalctl -u solana-paper-bot -f"
echo "Dashboard web     : http://$(hostname -I | awk '{print $1}'):8080"

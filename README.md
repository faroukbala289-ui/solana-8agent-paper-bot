# Solana 8-Agent Paper Trading Bot

Simulateur de **paper trading (argent fictif)** sur des **données de marché Solana réelles** en temps réel (DexScreener + RugCheck), structuré autour de **8 agents 100 % déterministes** (zéro coût d'API LLM, zéro clé privée requise).

> **Avertissement :** Ce projet est un outil éducatif et expérimental de paper trading. Il ne manipule **aucun wallet réel**, n'exécute **aucune transaction on-chain** et ne constitue en aucun cas un conseil financier.

---

## Architecture des 8 agents

| # | Agent | Rôle |
|---|-------|------|
| 1 | `ScannerAgent` | Découvre les nouvelles paires Solana via DexScreener (`token-profiles/latest/v1` & `token-boosts/latest/v1`), vérifie l'âge, la FDV et la liquidité. |
| 2 | `VolumeMomentumAgent` | Détecte les accélérations de volume sur 5 min (`spike_ratio`), le nombre minimal d'achats et le ratio achats/ventes. |
| 3 | `RugCheckAgent` | Interroge `api.rugcheck.xyz` et bloque les tokens à risque (`danger`/`high`), scores élevés ou honeypots (0 vente). |
| 4 | `SizerAgent` | Applique une gestion stricte du capital : **20 % maximum** de l'équité totale par position, max positions simultanées. |
| 5 | `ExecutorAgent` | Simule les entrées/sorties avec **friction réaliste** (frais DEX, priority fee Solana, slippage proportionnel à la liquidité). |
| 6 | `RiskGuardianAgent` | Surveille les positions ouvertes en continu : **Stop-Loss à -25 %**, Take-Profit (+20 %), Trailing Stop (+15 % / -8 %) et timeout de stagnation. |
| 7 | `LedgerAgent` | Persiste positions, trades clôturés, événements et courbe d'équité dans SQLite (`data/trading.db`) + snapshot JSON (`docs/data/state.json`). |
| 8 | `SupervisorAgent` | Orchestre le pipeline complet à chaque cycle et gère le coupe-circuit global (`max_daily_drawdown_pct`). |

---

## Sources de données réelles utilisées (gratuites, sans clé API)

* **DexScreener API** : découverte des tokens Solana récents, prix USD live, volumes (`m5`, `h1`, `h24`), transactions achats/ventes et liquidité.
* **RugCheck.xyz API** : score de risque, pourcentage de LP bloquée et alertes on-chain.

---

## Installation sur votre VPS Linux (Icosnet / Ubuntu / Debian)

### Option 1 : Installation directe (systemd, recommandée)

```bash
git clone https://github.com/faroukbala289-ui/solana-8agent-paper-bot.git
cd solana-8agent-paper-bot
bash scripts/install_vps.sh
```

Le bot démarre automatiquement en arrière-plan et expose le dashboard temps réel sur **`http://<IP_DE_VOTRE_VPS>:8080`**.

Commandes utiles sur le VPS :
```bash
sudo systemctl status solana-paper-bot     # État du service
sudo journalctl -u solana-paper-bot -f     # Logs en direct
sudo systemctl restart solana-paper-bot    # Redémarrer après modification de config.yaml
```

*(Si le pare-feu UFW est actif sur votre VPS : `sudo ufw allow 8080/tcp`.)*

### Option 2 : Docker Compose

```bash
git clone https://github.com/faroukbala289-ui/solana-8agent-paper-bot.git
cd solana-8agent-paper-bot
docker compose up -d --build
```

---

## Utilisation en ligne de commande (CLI)

```bash
# Exécuter un seul cycle réel (test rapide)
solana-bot once

# Lancer le bot en continu + dashboard sur le port 8080
solana-bot run

# Afficher le résumé du portefeuille fictif
solana-bot status

# Réinitialiser le capital fictif à $200.00
solana-bot reset
```

---

## Configuration (`config.yaml`)

Tous les paramètres des 8 agents sont modifiables dans [`config.yaml`](config.yaml) :
* `portfolio.initial_capital_usd` : capital fictif de départ (`200.0`).
* `portfolio.max_position_pct` : taille max d'une position (`0.20` = 20 %).
* `risk_guardian.stop_loss_pct` : stop automatique (`-0.25` = -25 %).
* `risk_guardian.take_profit_pct` : prise de profit (`0.20` = +20 %).
* `risk_guardian.trailing_activation_pct` / `trailing_callback_pct` : trailing stop (`0.15` = +15 %, repli `0.08` = 8 %).
* `execution.realistic_friction` : active (`true`) ou désactive (`false`) la simulation réaliste du slippage, des frais DEX et du priority fee.

---

## Tests

```bash
pip install -e ".[dev]"
pytest -v
```

"""Interface en ligne de commande pour piloter le bot 8 agents."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from bot.agents.supervisor import SupervisorAgent
from bot.config import load_config
from bot.server import create_dashboard_server, start_dashboard_in_background


def _configure_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)-5s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def _resolve_docs_dir(state_json_path: str) -> Path:
    state_path = Path(state_json_path)
    # docs/data/state.json -> docs/
    if state_path.parent.name == "data":
        return state_path.parent.parent
    return Path("docs")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="solana-bot",
        description="Bot de paper trading Solana à 8 agents déterministes sur données réelles.",
    )
    parser.add_argument("--config", default=None, help="Chemin vers config.yaml")
    parser.add_argument("--verbose", action="store_true", help="Logs détaillés")

    sub = parser.add_subparsers(dest="command", required=True)

    run_p = sub.add_parser("run", help="Lance le bot en continu + dashboard web")
    run_p.add_argument("--no-dashboard", action="store_true", help="Désactive le serveur web intégré")

    sub.add_parser("once", help="Exécute un cycle réel unique puis quitte")
    sub.add_parser("status", help="Affiche l'état actuel du portefeuille fictif")
    sub.add_parser("reset", help="Réinitialise le portefeuille fictif au capital initial")
    sub.add_parser("dashboard", help="Lance uniquement le serveur web du dashboard")

    args = parser.parse_args(argv)
    _configure_logging(args.verbose)

    config = load_config(args.config)
    supervisor = SupervisorAgent(config)
    docs_dir = _resolve_docs_dir(config.runtime.state_json_path)

    if args.command == "once":
        report = supervisor.run_cycle()
        print(
            f"Cycle OK | Paires scannées: {report.scanned} | Retenues: {report.candidates_passed_scanner} | "
            f"Entrées: {report.entries_opened} | Sorties: {report.exits_closed} | "
            f"Rugs bloqués: {report.rugs_blocked} | Équité: ${report.equity_usd:.2f}"
        )
        return 0

    if args.command == "status":
        snap = supervisor.ledger.export_snapshot()
        s = snap["summary"]
        print(
            f"Capital initial: ${s['initial_capital_usd']:.2f} | Équité: ${s['equity_usd']:.2f} "
            f"({s['multiplier']:.2f}x) | PnL: ${s['net_pnl_usd']:+.2f} | "
            f"Cash: ${s['cash_usd']:.2f} | Ouvertes: {s['open_count']} | "
            f"Clôturées: {s['closed_count']} (Win rate {s['win_rate_pct']:.1f}%) | "
            f"Rugs bloqués: {s['rugs_blocked']}"
        )
        return 0

    if args.command == "reset":
        supervisor.ledger.reset_portfolio()
        print(f"Portefeuille réinitialisé à ${config.portfolio.initial_capital_usd:.2f}.")
        return 0

    if args.command == "dashboard":
        server = create_dashboard_server(
            config.runtime.dashboard_host,
            config.runtime.dashboard_port,
            docs_dir,
            supervisor.ledger,
            supervisor=supervisor,
        )
        logging.info(
            "Dashboard disponible sur http://%s:%d",
            config.runtime.dashboard_host,
            config.runtime.dashboard_port,
        )
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            server.shutdown()
        return 0

    if args.command == "run":
        server = None
        if not args.no_dashboard:
            server, _ = start_dashboard_in_background(
                config.runtime.dashboard_host,
                config.runtime.dashboard_port,
                docs_dir,
                supervisor.ledger,
                supervisor=supervisor,
            )
            logging.info(
                "Dashboard temps réel actif sur http://%s:%d",
                config.runtime.dashboard_host,
                config.runtime.dashboard_port,
            )
        try:
            supervisor.run_forever()
        except KeyboardInterrupt:
            logging.info("Arrêt demandé par l'utilisateur.")
        finally:
            if server is not None:
                server.shutdown()
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())

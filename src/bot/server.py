"""Serveur web léger pour exposer le dashboard et l'état JSON temps réel."""

from __future__ import annotations

import json
import threading
from functools import partial
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from bot.agents.ledger import LedgerAgent


class DashboardHandler(SimpleHTTPRequestHandler):
    """Sert les fichiers statiques du dashboard et les endpoints JSON /api/*."""

    def __init__(self, *args, directory: str, ledger: LedgerAgent, **kwargs) -> None:
        self._ledger = ledger
        super().__init__(*args, directory=directory, **kwargs)

    def do_GET(self) -> None:  # noqa: N802
        if self.path.split("?", 1)[0] == "/api/state":
            payload = json.dumps(self._ledger.build_snapshot(), ensure_ascii=False).encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return

        if self.path.split("?", 1)[0] == "/api/health":
            payload = b'{"status":"ok"}'
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return

        super().do_GET()

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return


def create_dashboard_server(
    host: str,
    port: int,
    docs_dir: str | Path,
    ledger: LedgerAgent,
) -> ThreadingHTTPServer:
    handler = partial(DashboardHandler, directory=str(docs_dir), ledger=ledger)
    return ThreadingHTTPServer((host, port), handler)


def start_dashboard_in_background(
    host: str,
    port: int,
    docs_dir: str | Path,
    ledger: LedgerAgent,
) -> tuple[ThreadingHTTPServer, threading.Thread]:
    server = create_dashboard_server(host, port, docs_dir, ledger)
    thread = threading.Thread(target=server.serve_forever, daemon=True, name="dashboard-http")
    thread.start()
    return server, thread

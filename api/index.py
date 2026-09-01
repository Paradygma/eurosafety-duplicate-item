import json
import os
import sys
from http.server import BaseHTTPRequestHandler

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from lib.avvia_progetto import avvia_progetto
from lib.duplica_prestazioni import duplica_prestazioni
from lib.logging_utils import get_logger
from lib.webhook_utils import dispatch

logger = get_logger(__name__)

# Questo runtime Python di Vercel espone un solo entrypoint per l'intero
# progetto (vedi [tool.vercel] in pyproject.toml): tutte le richieste, a
# qualunque URL /api/..., arrivano a questo stesso handler. Lo smistamento
# alla logica giusta avviene qui in base a self.path.
ROUTES = {
    "/api/duplica_prestazioni": duplica_prestazioni,
    "/api/avvia_progetto": avvia_progetto,
}


class handler(BaseHTTPRequestHandler):
    def do_POST(self):
        route = self.path.split("?", 1)[0].rstrip("/")
        logger.info("richiesta ricevuta per %s", route)
        func = ROUTES.get(route)
        if func is None:
            logger.warning("nessuna route per '%s'", route)
            self._respond(404, {"ok": False, "error": f"nessuna route per '{route}'"})
            return

        length = int(self.headers.get("Content-Length", 0))
        raw_body = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw_body or b"{}")
        except json.JSONDecodeError:
            logger.warning("body non è JSON valido per %s: %r", route, raw_body[:500])
            self._respond(
                400,
                {
                    "ok": False,
                    "error": "body non è JSON valido",
                    "raw_body": raw_body.decode("utf-8", "replace"),
                },
            )
            return

        try:
            status, body = dispatch(func, payload, self.headers)
        except Exception as exc:  # noqa: BLE001 - report unexpected errors to caller/logs
            logger.exception("errore non gestito in %s", route)
            status, body = 500, {"ok": False, "error": str(exc)}
        logger.info("risposta %s per %s", status, route)
        self._respond(status, body)

    def _respond(self, status, body):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(body).encode("utf-8"))

"""7/24 ücretsiz bulut konteynerleri (Hugging Face Spaces, Render, Koyeb) için /health sunucusu.

Gizlilik ilkesi: Bu uç nokta kesinlikle hiçbir kişisel bilgi, e-posta veya sınav notu döndürmez.
Yalnızca konteynerin ayakta olduğunu ve son kontrol zamanını (UTC) bildirir.
"""

from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

logger = logging.getLogger("notbot.health")


@dataclass
class HealthStatus:
    """Çalışma zamanı sağlık metrikleri (hassas veri içermez)."""

    started_at_utc: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    last_check_utc: str | None = None
    checks_completed: int = 0
    consecutive_errors: int = 0

    def to_json_bytes(self) -> bytes:
        payload = {
            "service": "izu-notbot",
            "status": "degraded" if self.consecutive_errors >= 3 else "healthy",
            "started_at_utc": self.started_at_utc,
            "last_check_utc": self.last_check_utc,
            "checks_completed": self.checks_completed,
            "consecutive_errors": self.consecutive_errors,
        }
        return json.dumps(payload).encode("utf-8")


def start_health_server(port: int, status: HealthStatus) -> HTTPServer:
    """Arka planda (daemon thread) hafif HTTP sağlık sunucusunu başlatır."""

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if self.path in {"/", "/health", "/healthz"}:
                body = status.to_json_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, fmt: str, *args: object) -> None:
            # Konsol kirliliğini önlemek için rutin HTTP ping loglarını sustur
            return

    server = HTTPServer(("0.0.0.0", port), _Handler)
    thread = threading.Thread(target=server.serve_forever, name="health-server", daemon=True)
    thread.start()
    logger.info("🌐 7/24 Bulut sağlık uç noktası aktif: http://0.0.0.0:%d/health", port)
    return server

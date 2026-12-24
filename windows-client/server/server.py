from __future__ import annotations

import argparse
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from server.license_core import LicenseService, ServiceError, iso, utc_now


class LicenseHTTPServer(ThreadingHTTPServer):
    service: LicenseService
    daemon_threads = True

    def handle_error(self, request, client_address) -> None:
        error = sys.exc_info()[1]
        if isinstance(error, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError)):
            return
        super().handle_error(request, client_address)


def make_handler() -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "ClaudeEnvLicense/0.1"

        def _send(self, status: int, value: dict[str, Any]) -> None:
            body = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path == "/v1/health":
                self._send(200, {"ok": True, "serverTime": iso(utc_now())})
            else:
                self._send(404, {"ok": False, "error": "Not found"})

        def do_POST(self) -> None:
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0 or length > 65536:
                    raise ServiceError(400, "请求大小无效。")
                request = json.loads(self.rfile.read(length).decode("utf-8"))
                if not isinstance(request, dict):
                    raise ServiceError(400, "请求必须是 JSON 对象。")
                if self.path == "/v1/activate":
                    result = self.server.service.activate(request)
                elif self.path == "/v1/refresh":
                    result = self.server.service.refresh(request)
                elif self.path == "/v1/deactivate":
                    result = self.server.service.deactivate(request)
                else:
                    raise ServiceError(404, "Not found")
                self._send(200, result)
            except ServiceError as exc:
                self._send(exc.status, {"ok": False, "error": exc.message})
            except (json.JSONDecodeError, UnicodeDecodeError):
                self._send(400, {"ok": False, "error": "JSON 格式无效。"})
            except Exception:
                self._send(500, {"ok": False, "error": "服务器内部错误。"})

        def log_message(self, fmt: str, *args: Any) -> None:
            print(f"{self.log_date_time_string()} {self.client_address[0]} {fmt % args}")

    return Handler


def create_server(host: str, port: int, db_path: Path, private_key: Path) -> LicenseHTTPServer:
    service = LicenseService(db_path, private_key)
    httpd = LicenseHTTPServer((host, port), make_handler())
    httpd.service = service
    return httpd


def main() -> int:
    base = Path(__file__).resolve().parent.parent / "server_data"
    parser = argparse.ArgumentParser(prog="claude-env-license-server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18765)
    parser.add_argument("--db", type=Path, default=base / "licenses.db")
    parser.add_argument("--private-key", type=Path, default=base / "license_private_key.pem")
    args = parser.parse_args()
    httpd = create_server(args.host, args.port, args.db, args.private_key)
    print(f"License server listening on http://{args.host}:{args.port}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

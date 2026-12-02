#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本地地理定位提供者：把位置固定成 IP 归属地（英国伯明翰）。

用途：Firefox 的 geo.provider.network.url 指向这里，浏览器拿到的坐标就固定、
可预测，不再依赖 Google/Mozilla 的定位服务。
"""
import json
from http.server import BaseHTTPRequestHandler, HTTPServer

LAT = 52.4814
LON = -1.8998
ACC = 60.0


class Handler(BaseHTTPRequestHandler):
    def _send(self):
        body = json.dumps({
            "location": {"lat": LAT, "lng": LON},
            "accuracy": ACC,
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._send()

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0) or 0)
        if length:
            try:
                self.rfile.read(length)
            except Exception:
                pass
        self._send()

    def log_message(self, fmt, *args):
        pass


if __name__ == "__main__":
    srv = HTTPServer(("127.0.0.1", 8899), Handler)
    print("geo provider on 127.0.0.1:8899 -> %.4f,%.4f" % (LAT, LON), flush=True)
    srv.serve_forever()

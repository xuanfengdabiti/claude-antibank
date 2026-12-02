#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本地 DNS 过滤器：丢弃 SVCB(64) / HTTPS(65) 查询，其余转发给 mihomo。

监听 127.0.0.1:53（UDP + TCP），上游 127.0.0.1:1053（mihomo 的 dns.listen）。
被丢弃的查询返回 NOERROR / 无应答记录（NODATA），避免客户端反复重试。

只用标准库，常驻内存极小。
"""
import socket
import struct
import sys
import threading
import time

LISTEN_ADDR = ("127.0.0.1", 53)
UPSTREAM = ("127.0.0.1", 1053)
DROP_TYPES = {64, 65}          # SVCB, HTTPS
LOG_DROPS = True

_drop_lock = threading.Lock()
_drop_count = 0


def parse_qtype(pkt: bytes):
    """返回 (qtype, qclass)；解析失败返回 (None, None)。只处理单问题查询。"""
    try:
        if len(pkt) < 12:
            return None, None
        qdcount = struct.unpack("!H", pkt[4:6])[0]
        if qdcount < 1:
            return None, None
        i = 12
        while i < len(pkt) and pkt[i] != 0:
            i += pkt[i] + 1
        i += 1
        if i + 4 > len(pkt):
            return None, None
        qtype, qclass = struct.unpack("!HH", pkt[i:i + 4])
        return qtype, qclass
    except Exception:
        return None, None


def nodata_response(pkt: bytes) -> bytes:
    """构造 NOERROR + 0 answers 的响应（保留原 question）。"""
    try:
        qdcount = struct.unpack("!H", pkt[4:6])[0]
        i = 12
        for _ in range(qdcount):
            while i < len(pkt) and pkt[i] != 0:
                i += pkt[i] + 1
            i += 1
            i += 4
        question = pkt[12:i]
        flags = 0x8180                     # QR=1, RD=1, RA=1, RCODE=0
        header = pkt[0:2] + struct.pack("!H", flags) + struct.pack("!HHHH", qdcount, 0, 0, 0)
        return header + question
    except Exception:
        return pkt[:2] + b"\x81\x80" + b"\x00\x01\x00\x00\x00\x00\x00\x00"


def forward(pkt: bytes) -> bytes:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(2.5)
    try:
        s.sendto(pkt, UPSTREAM)
        data, _ = s.recvfrom(4096)
        return data
    except Exception:
        return b""
    finally:
        s.close()


def handle_udp(data: bytes, addr, sock: socket.socket):
    global _drop_count
    qtype, _ = parse_qtype(data)
    if qtype in DROP_TYPES:
        with _drop_lock:
            _drop_count += 1
            n = _drop_count
        if LOG_DROPS and n % 50 == 1:
            print("dropped type=%d (total %d)" % (qtype, n), flush=True)
        sock.sendto(nodata_response(data), addr)
        return
    resp = forward(data)
    if resp:
        sock.sendto(resp, addr)


def udp_server():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(LISTEN_ADDR)
    print("UDP listening on %s:%d -> %s:%d" % (LISTEN_ADDR + UPSTREAM), flush=True)
    while True:
        try:
            data, addr = sock.recvfrom(4096)
        except Exception:
            continue
        threading.Thread(target=handle_udp, args=(data, addr, sock), daemon=True).start()


def handle_tcp(conn: socket.socket):
    try:
        conn.settimeout(5)
        hdr = conn.recv(2)
        if len(hdr) < 2:
            return
        ln = struct.unpack("!H", hdr)[0]
        body = b""
        while len(body) < ln:
            chunk = conn.recv(ln - len(body))
            if not chunk:
                break
            body += chunk
        qtype, _ = parse_qtype(body)
        if qtype in DROP_TYPES:
            resp = nodata_response(body)
        else:
            # TCP 上游：mihomo 的 dns.listen 同时支持 tcp
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(2.5)
            try:
                s.connect(UPSTREAM)
                s.sendall(struct.pack("!H", len(body)) + body)
                rlen = struct.unpack("!H", s.recv(2))[0]
                resp = b""
                while len(resp) < rlen:
                    chunk = s.recv(rlen - len(resp))
                    if not chunk:
                        break
                    resp += chunk
            finally:
                s.close()
        conn.sendall(struct.pack("!H", len(resp)) + resp)
    except Exception:
        pass
    finally:
        try:
            conn.close()
        except Exception:
            pass


def tcp_server():
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(LISTEN_ADDR)
    srv.listen(64)
    while True:
        try:
            conn, _ = srv.accept()
        except Exception:
            continue
        threading.Thread(target=handle_tcp, args=(conn,), daemon=True).start()


if __name__ == "__main__":
    print("dns-drop-rr starting; drop types:", sorted(DROP_TYPES), flush=True)
    t = threading.Thread(target=tcp_server, daemon=True)
    t.start()
    while True:
        try:
            udp_server()
        except Exception as e:
            print("udp server crashed:", e, flush=True)
            time.sleep(2)

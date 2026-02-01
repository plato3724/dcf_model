import json
import os
import re
import math
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

import akshare as ak

from akshare_fetch_financials import fetch_financials


def detect_exchange(code: str) -> str:
    if not code or len(code) != 6:
        return ""
    if code.startswith("6") or code.startswith("9"):
        return "sh"
    if code.startswith("0") or code.startswith("2") or code.startswith("3"):
        return "sz"
    return ""


def normalize_code(code: str) -> str:
    digits = re.sub(r"\D", "", code or "")
    if not digits:
        return ""
    return digits.zfill(6)[-6:]


def find_code_by_name(name: str) -> str:
    if not name:
        return ""
    df = ak.stock_info_a_code_name()
    # Try common columns
    cols = [c.lower() for c in df.columns]
    name_col = None
    code_col = None
    for c in df.columns:
        lc = str(c).lower()
        if name_col is None and ("name" in lc or "名称" in lc):
            name_col = c
        if code_col is None and ("code" in lc or "代码" in lc):
            code_col = c
    if name_col is None or code_col is None:
        return ""

    # Exact match first
    exact = df[df[name_col].astype(str) == name]
    if not exact.empty:
        return str(exact.iloc[0][code_col])

    # Substring match
    contains = df[df[name_col].astype(str).str.contains(name, na=False)]
    if not contains.empty:
        return str(contains.iloc[0][code_col])

    return ""


class Handler(SimpleHTTPRequestHandler):
    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/api/finance":
            qs = parse_qs(parsed.query)
            code = normalize_code(qs.get("code", [""])[0])
            name = qs.get("name", [""])[0].strip()
            ex = qs.get("ex", [""])[0].strip().lower()

            if not code and name:
                code = normalize_code(find_code_by_name(name))

            if not ex:
                ex = detect_exchange(code)
            else:
                detected = detect_exchange(code)
                if detected and detected != ex:
                    ex = detected

            if not code or len(code) != 6:
                self.send_response(400)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "error": "invalid_code",
                    "message": "缺少或无法识别 6 位股票代码"
                }, ensure_ascii=False).encode("utf-8"))
                return

            try:
                result = fetch_financials(code, ex)
            except Exception as exc:
                self.send_response(500)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "error": "fetch_failed",
                    "message": str(exc)
                }, ensure_ascii=False).encode("utf-8"))
                return

            def sanitize(obj):
                if obj is None:
                    return None
                if isinstance(obj, dict):
                    return {k: sanitize(v) for k, v in obj.items()}
                if isinstance(obj, list):
                    return [sanitize(v) for v in obj]
                if isinstance(obj, str):
                    return None if obj.strip().lower() in {"nan", "none", ""} else obj
                try:
                    f = float(obj)
                    if not math.isfinite(f):
                        return None
                except Exception:
                    pass
                return obj

            payload = {
                "companyName": name or "",
                "code": code,
                "exchange": ex,
                "asOf": result.get("report_date"),
                "source": "AkShare (Sina/EM)",
                "unit": "CNY",
                "fields": {
                    "shares": result.get("shares"),
                    "netProfit": result.get("net_profit"),
                    "ocf": result.get("ocf"),
                    "capex": result.get("capex"),
                    "cash": result.get("cash"),
                    "std": result.get("std"),
                    "ltd": result.get("ltd"),
                    "bonds": result.get("bonds"),
                },
            }
            payload = sanitize(payload)

            data_dir = os.path.join(os.getcwd(), "data")
            os.makedirs(data_dir, exist_ok=True)
            out_path = os.path.join(data_dir, f"{code}.json")
            try:
                with open(out_path, "w", encoding="utf-8") as f:
                    json.dump(payload, f, ensure_ascii=False, indent=2, allow_nan=False)
            except Exception:
                try:
                    with open(out_path, "w", encoding="utf-8") as f:
                        json.dump(sanitize(payload), f, ensure_ascii=False, indent=2, allow_nan=False)
                except Exception:
                    pass

            try:
                body = json.dumps(payload, ensure_ascii=False, allow_nan=False)
            except ValueError:
                payload = sanitize(payload)
                body = json.dumps(payload, ensure_ascii=False, allow_nan=False)

            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(body.encode("utf-8"))
            return

        super().do_GET()


if __name__ == "__main__":
    server = ThreadingHTTPServer(("", 8000), Handler)
    print("Serving at http://localhost:8000")
    server.serve_forever()

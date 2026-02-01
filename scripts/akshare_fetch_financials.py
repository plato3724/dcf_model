import argparse
import json
import re
import math
from datetime import datetime

import akshare as ak
import pandas as pd


def is_date_col(val: str) -> bool:
    return bool(re.match(r"^\d{4}-\d{2}-\d{2}$", val))


def to_number(val):
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip()
    if not s or s in {"--", "nan", "NaN"}:
        return None
    s = s.replace(",", "")
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    if not m:
        return None
    return float(m.group())


def to_yi(val):
    n = to_number(val)
    if n is None:
        return None
    s = str(val)
    if "亿" in s:
        return n
    if "万" in s:
        return n / 1e4
    if "元" in s:
        return n / 1e8
    # Heuristic: very large numbers likely in 元
    if n > 1e6:
        return n / 1e8
    return n


def to_shares(val):
    n = to_number(val)
    if n is None:
        return None
    s = str(val)
    if "亿" in s:
        return n * 1e8
    if "万" in s:
        return n * 1e4
    return n


def df_to_mapping(df: pd.DataFrame):
    mapping = {}
    cols = [str(c) for c in df.columns]
    date_cols = [c for c in cols if is_date_col(c)]
    if date_cols:
        item_col = cols[0]
        for _, row in df.iterrows():
            item = str(row[item_col])
            if item not in mapping:
                mapping[item] = {}
            for d in date_cols:
                mapping[item][d] = row[d]
        return mapping

    # Case: row-based reports (报告日 column)
    date_col = next((c for c in cols if "报告日" in c), None)
    if date_col:
        item_cols = [c for c in cols if c != date_col]
        for _, row in df.iterrows():
            d = str(row[date_col])
            for item in item_cols:
                if item not in mapping:
                    mapping[item] = {}
                mapping[item][d] = row[item]
        return mapping

    date_col = next((c for c in cols if "日期" in c or "报告期" in c or "截止" in c), None)
    item_col = next((c for c in cols if "项目" in c or "科目" in c), None)
    if date_col and item_col:
        value_cols = [c for c in cols if c not in {date_col, item_col}]
        value_col = value_cols[0] if value_cols else None
        for _, row in df.iterrows():
            item = str(row[item_col])
            if item not in mapping:
                mapping[item] = {}
            d = str(row[date_col])
            if value_col:
                mapping[item][d] = row[value_col]
        return mapping

    return mapping


def pick_date(dates):
    if not dates:
        return None
    pairs = []
    for d in dates:
        digits = re.sub(r"\D", "", str(d))
        if len(digits) >= 8:
            pairs.append((digits[:8], str(d)))
    if not pairs:
        return None
    annual = [p for p in pairs if p[0].endswith("1231")]
    target = max(annual) if annual else max(pairs)
    return target[1]


def extract_value(mapping, keywords, date):
    for kw in keywords:
        for item in mapping.keys():
            if kw in item:
                return mapping[item].get(date)
    return None


def fetch_financials(code: str, exchange: str):
    # Total shares
    shares = None
    try:
        info = ak.stock_individual_info_em(symbol=code)
        # attempt to detect columns
        if set(info.columns) >= {"item", "value"}:
            rows = info.loc[info["item"].str.contains("总股本")]
            if not rows.empty:
                shares = to_shares(rows.iloc[0]["value"])
        else:
            # fallback: first col as item, second as value
            item_col = info.columns[0]
            val_col = info.columns[1] if len(info.columns) > 1 else info.columns[0]
            rows = info.loc[info[item_col].astype(str).str.contains("总股本")]
            if not rows.empty:
                shares = to_shares(rows.iloc[0][val_col])
    except Exception:
        shares = None

    # Statements from Sina
    symbol = f"{exchange}{code}" if exchange else code
    profit = ak.stock_financial_report_sina(stock=symbol, symbol="利润表")
    cashflow = ak.stock_financial_report_sina(stock=symbol, symbol="现金流量表")
    balance = ak.stock_financial_report_sina(stock=symbol, symbol="资产负债表")

    profit_map = df_to_mapping(profit)
    cash_map = df_to_mapping(cashflow)
    bal_map = df_to_mapping(balance)

    all_dates = set()
    for m in (profit_map, cash_map, bal_map):
        for d in m.values():
            all_dates.update(d.keys())
    report_date = pick_date(sorted(all_dates))

    net_profit_raw = extract_value(profit_map, ["归属于母公司股东的净利润", "归母净利润", "净利润"], report_date)
    ocf_raw = extract_value(cash_map, ["经营活动产生的现金流量净额", "经营活动产生的现金流量"], report_date)
    capex_raw = extract_value(cash_map, ["购建固定资产", "购建固定资产、无形资产和其他长期资产支付的现金"], report_date)
    cash_raw = extract_value(bal_map, ["货币资金"], report_date)
    std_raw = extract_value(bal_map, ["短期借款"], report_date)
    ltd_raw = extract_value(bal_map, ["长期借款"], report_date)
    bonds_raw = extract_value(bal_map, ["应付债券"], report_date)

    return {
        "report_date": report_date,
        "shares": shares,
        "net_profit": to_yi(net_profit_raw),
        "ocf": to_yi(ocf_raw),
        "capex": to_yi(capex_raw),
        "cash": to_yi(cash_raw),
        "std": to_yi(std_raw),
        "ltd": to_yi(ltd_raw),
        "bonds": to_yi(bonds_raw),
    }


def main():
    parser = argparse.ArgumentParser(description="Fetch financials via AkShare and output JSON for valuation page.")
    parser.add_argument("--code", required=True, help="6-digit A-share code, e.g. 300346")
    parser.add_argument("--exchange", default="sz", help="sz or sh")
    parser.add_argument("--name", default="", help="Company name for display")
    parser.add_argument("--out", required=True, help="Output JSON path")
    args = parser.parse_args()

    result = fetch_financials(args.code, args.exchange)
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
        "companyName": args.name or "",
        "code": args.code,
        "exchange": args.exchange,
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
        "generatedAt": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    payload = sanitize(payload)

    try:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2, allow_nan=False)
    except ValueError:
        payload = sanitize(payload)
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2, allow_nan=False)

    print("Saved:", args.out)
    print("Report date:", result.get("report_date"))
    print("Fields:")
    for k, v in payload["fields"].items():
        print(" -", k, v)


if __name__ == "__main__":
    main()

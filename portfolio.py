import json
import os
import yfinance as yf
from datetime import date, datetime, timedelta
from net_timeout import call_with_timeout

# 快取 — 避免每天對 11 檔持股（含多檔 ETF）重新即時查 yfinance .info，
# ETF 常對「無財務資料」的 module 回 404，yfinance 內部重試/共用鎖有時會
# 拖很久（見 net_timeout.py 註解），快取後同一檔一段時間內不用重查。
_DIV_CACHE_FILE = os.path.join(os.path.dirname(__file__), "dividend_cache.json")
_DIV_CACHE_TTL_DAYS = 3


def _load_div_cache() -> dict:
    if not os.path.exists(_DIV_CACHE_FILE):
        return {}
    try:
        with open(_DIV_CACHE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_div_cache(data: dict):
    try:
        with open(_DIV_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def _div_is_fresh(fetched_date: str) -> bool:
    try:
        delta = (datetime.now() - datetime.strptime(fetched_date, "%Y-%m-%d")).days
        return delta < _DIV_CACHE_TTL_DAYS
    except Exception:
        return False

# 個人持股設定（股數 + 成交均價 + 停損停利）
# 2026-10-23 依 10/21–10/22 收盤重設，混合兩種規則：
#   長線（ETF、金融、台積電）：200 日均線停損、不設停利（長抱領息，避免正常波動誤觸警報）
#   短線（台泥、南茂、振發、昆盈）：現價 −2×ATR(14) 停損、+3×ATR 停利（風險報酬比 1:1.5）
#   昆盈已在 200 日線下，停損只當最後防線，去留另行判斷
# 價格會變動，建議每月或大波動後重算一次
HOLDINGS = {
    # ── 長線：200 日線停損 ──
    "復華台灣科技優息":  {"shares": 15000, "cost": 20.12,   "stop_loss": 23.8,   "take_profit": None},
    "元大高股息":        {"shares": 910,   "cost": 38.66,   "stop_loss": 44.1,   "take_profit": None},
    "國泰永續高股息":    {"shares": 1163,  "cost": 22.47,   "stop_loss": 27.6,   "take_profit": None},
    "台灣50":           {"shares": 400,   "cost": 70.13,   "stop_loss": 92.5,   "take_profit": None},
    "台積電":           {"shares": 25,    "cost": 1621.8,  "stop_loss": 2157.0, "take_profit": None},
    "第一金":           {"shares": 3000,  "cost": 26.89,   "stop_loss": 31.2,   "take_profit": None},
    "華南金":           {"shares": 40,    "cost": None,    "stop_loss": 36.4,   "take_profit": None},
    # ── 短線：ATR 停損停利 ──
    "台泥":             {"shares": 5250,  "cost": None,    "stop_loss": 26.5,   "take_profit": 30.2},
    "南茂":             {"shares": 2000,  "cost": 39.82,   "stop_loss": 81.4,   "take_profit": 117.7},
    "振發":             {"shares": 2000,  "cost": 38.01,   "stop_loss": 27.7,   "take_profit": 34.2},
    "昆盈":             {"shares": 5000,  "cost": 57.66,   "stop_loss": 25.3,   "take_profit": 28.7},
}


def build_dividend_alert_message(watchlist: dict, days_ahead: int = 7) -> str | None:
    """偵測持股中 N 天內即將除息的標的，回傳提醒訊息"""
    today    = date.today()
    deadline = today + timedelta(days=days_ahead)
    alerts   = []
    cache    = _load_div_cache()
    today_str = today.strftime("%Y-%m-%d")
    cache_dirty = False

    for name in HOLDINGS:
        ticker = watchlist.get(name)
        if not ticker:
            continue

        cached = cache.get(ticker, {})
        if cached and _div_is_fresh(cached.get("fetched_date", "")):
            ex_div_ts = cached.get("ex_div_ts")
            div_amt   = cached.get("div_amt")
        else:
            ex_div_ts = None
            div_amt   = None
            try:
                info = call_with_timeout(lambda: yf.Ticker(ticker).info, timeout=45, default=None)
                if info:
                    ex_div_ts = info.get("exDividendDate")
                    div_amt   = info.get("dividendRate") or info.get("lastDividendValue") or 0
            except Exception:
                pass
            cache[ticker] = {"fetched_date": today_str, "ex_div_ts": ex_div_ts, "div_amt": div_amt}
            cache_dirty = True

        if not ex_div_ts:
            continue
        ex_date = date.fromtimestamp(int(ex_div_ts))
        if today <= ex_date <= deadline:
            days_left = (ex_date - today).days
            line = f"• {name}｜除息日 {ex_date.strftime('%m/%d')}（{days_left}天後）"
            if div_amt:
                line += f"｜股利 ${div_amt:.2f}"
            alerts.append(line)

    if cache_dirty:
        _save_div_cache(cache)
    if not alerts:
        return None
    return "📅 【除息提醒】以下持股即將除息，請確認是否繼續持有\n" + "\n".join(alerts)


def calc_summary(all_data: dict, holdings: dict = None) -> dict:
    if holdings is None:
        holdings = HOLDINGS
    result = {}
    total_value = 0.0
    total_cost_value = 0.0
    total_day_change = 0.0

    for name, holding in holdings.items():
        shares = holding["shares"]
        cost   = holding["cost"]
        df = all_data.get(name)
        if df is None or len(df) < 2:
            continue
        price      = float(df.iloc[-1]["Close"])
        prev_price = float(df.iloc[-2]["Close"])
        change_pct = (price - prev_price) / prev_price * 100
        day_change = (price - prev_price) * shares
        value      = price * shares
        total_value     += value
        total_day_change += day_change

        pnl = pnl_pct = None
        if cost is not None:
            pnl     = (price - cost) * shares
            pnl_pct = (price - cost) / cost * 100
            total_cost_value += cost * shares

        stop_loss   = holding.get("stop_loss")
        take_profit = holding.get("take_profit")
        stop_alert  = stop_loss   is not None and price <= stop_loss
        take_alert  = take_profit is not None and price >= take_profit

        result[name] = {
            "shares": shares, "price": price, "cost": cost,
            "change_pct": change_pct, "day_change": day_change,
            "value": value, "pnl": pnl, "pnl_pct": pnl_pct,
            "stop_loss": stop_loss, "take_profit": take_profit,
            "stop_alert": stop_alert, "take_alert": take_alert,
        }

    total_pnl = total_value - total_cost_value if total_cost_value > 0 else None
    result["__total__"] = {
        "total_value": total_value,
        "total_day_change": total_day_change,
        "total_pnl": total_pnl,
    }
    return result


def build_alert_message(summary: dict) -> str | None:
    """停損/停利觸發時回傳獨立緊急訊息，無觸發則回傳 None"""
    stop_lines = []
    take_lines = []
    for name, d in summary.items():
        if name == "__total__":
            continue
        if d.get("stop_alert"):
            pnl_str = f"  損益：▼${abs(d['pnl']):,.0f}（{d['pnl_pct']:.1f}%）" if d.get("pnl") is not None else ""
            stop_lines.append(
                f"• {name}｜現價 ${d['price']:.2f} / 停損 ${d['stop_loss']:.2f}"
                + (f"\n{pnl_str}" if pnl_str else "")
            )
        if d.get("take_alert"):
            pnl_str = f"  損益：▲${abs(d['pnl']):,.0f}（+{d['pnl_pct']:.1f}%）" if d.get("pnl") is not None else ""
            take_lines.append(
                f"• {name}｜現價 ${d['price']:.2f} / 停利 ${d['take_profit']:.2f}"
                + (f"\n{pnl_str}" if pnl_str else "")
            )
    if not stop_lines and not take_lines:
        return None
    parts = []
    if stop_lines:
        parts.append("🔴 【停損警報】請立即評估是否出場\n" + "\n".join(stop_lines))
    if take_lines:
        parts.append("🎯 【停利提醒】建議考慮分批出場\n" + "\n".join(take_lines))
    return "\n\n".join(parts)


def build_portfolio_message(summary: dict) -> str:
    total = summary.pop("__total__", {})
    total_value      = total.get("total_value", 0)
    total_day_change = total.get("total_day_change", 0)
    total_pnl        = total.get("total_pnl")

    day_arrow = "▲" if total_day_change >= 0 else "▼"
    lines = [
        "【我的持股日報】",
        f"總市值：${total_value:,.0f}",
        f"今日損益：{day_arrow}${abs(total_day_change):,.0f}",
    ]
    if total_pnl is not None:
        pnl_arrow = "▲" if total_pnl >= 0 else "▼"
        lines.append(f"未實現損益：{pnl_arrow}${abs(total_pnl):,.0f}")
    lines.append("─────────────")

    for name, d in summary.items():
        weight = f"{d['value'] / total_value * 100:.1f}%" if total_value > 0 else "-"
        arrow = "▲" if d["change_pct"] >= 0 else "▼"
        line  = f"{name} {d['shares']:,}股｜${d['price']:.2f} {arrow}{abs(d['change_pct']):.1f}%｜佔比 {weight}"
        if d["pnl"] is not None:
            pa = "▲" if d["pnl"] >= 0 else "▼"
            line += f"\n  成本${d['cost']:.2f}｜損益{pa}${abs(d['pnl']):,.0f}({pa}{abs(d['pnl_pct']):.1f}%)"
        if d.get("stop_alert"):
            line += f"\n  ⚠️ 已觸及停損價 ${d['stop_loss']:.2f}"
        if d.get("take_alert"):
            line += f"\n  🎯 已達停利價 ${d['take_profit']:.2f}"
        lines.append(line)

    return "\n".join(lines)


def build_rebalance_alert(summary: dict, threshold: float = 0.25) -> str | None:
    """任一持股超過總資產 threshold 比例時推播警報"""
    total = sum(d["value"] for k, d in summary.items() if k != "__total__")
    if total <= 0:
        return None
    alerts = []
    for name, d in summary.items():
        if name == "__total__":
            continue
        weight = d["value"] / total
        if weight >= threshold:
            alerts.append(f"• {name}｜佔比 {weight*100:.1f}%（建議 < {threshold*100:.0f}%）")
    if not alerts:
        return None
    return f"⚖️ 【集中警報】以下持股比重過高，建議評估再平衡\n" + "\n".join(alerts)


def build_correlation_alert(all_data: dict, threshold: float = 0.85) -> str | None:
    """
    計算持股間的價格相關性，相關係數 > threshold 的配對視為高度重複風險
    all_data：fetch_all 的回傳值
    """
    import pandas as pd
    names  = [n for n in HOLDINGS if n in all_data]
    if len(names) < 2:
        return None

    closes = pd.DataFrame({n: all_data[n]["Close"] for n in names}).dropna()
    if len(closes) < 20:
        return None

    corr   = closes.pct_change().dropna().corr()
    alerts = []
    seen   = set()
    for i, a in enumerate(names):
        for b in names[i+1:]:
            pair = tuple(sorted([a, b]))
            if pair in seen:
                continue
            seen.add(pair)
            try:
                val = float(corr.loc[a, b])
            except Exception:
                continue
            if val >= threshold:
                alerts.append(f"• {a} ↔ {b}：相關係數 {val:.2f}（高度重複，等同押同一注）")

    if not alerts:
        return None
    return "🔗 【持股相關性警報】以下配對高度相關，建議檢視是否分散不足\n" + "\n".join(alerts)


def build_stress_test(holdings: dict, price_data: dict, market_df, drop: float = -20.0) -> str:
    """壓力測試：大盤跌 drop% 時，用各持股近 60 日 β 估算損失（不含現金，只算持股）。
    holdings：portfolio_manager.load() 的 {ticker: {name, shares}}；price_data：{ticker: 日K}。
    shortcut: β 是線性歷史估計，崩盤時相關性會上升、實際跌幅通常更深；之後若要更準可改用 2020/3、2022 實際回檔重播。"""
    from analyzer import calc_beta_rs
    rows = []
    for ticker, h in holdings.items():
        df = price_data.get(ticker)
        if df is None or df.empty or not h.get("shares"):
            continue
        value = float(df["Close"].iloc[-1]) * h["shares"]
        beta = calc_beta_rs(df, market_df)["beta"]
        loss = max(-value, value * beta * drop / 100)   # 最多賠光市值
        rows.append((h.get("name", ticker), value, beta, loss))
    total = sum(r[1] for r in rows)
    if total <= 0:
        return ""
    loss = sum(r[3] for r in rows)
    lines = [f"🧯 【壓力測試】假設大盤 {drop:.0f}%（依近 60 日 β 推估）",
             f"  持股市值 ${total:,.0f} → 估計損失 ${abs(loss):,.0f}（{loss / total * 100:.1f}%）",
             "  損失最大："]
    for name, value, beta, l in sorted(rows, key=lambda r: r[3])[:3]:
        lines.append(f"  • {name} β{beta:.2f}｜約 ${abs(l):,.0f}（佔總損失 {l / loss * 100:.0f}%）" if loss else f"  • {name}")
    lines.append("  ⚠️ β 為歷史估計，急跌時個股常同步下跌，實際可能更深")
    return "\n".join(lines)


if __name__ == "__main__":
    # 自我檢查：β=2 的持股在大盤 -20% 時應估損約 40%
    import pandas as pd
    m = pd.Series([100 * (1.01 if i % 2 else 0.99) ** i for i in range(80)], dtype=float)
    s = 50 * (1 + 2 * m.pct_change().fillna(0)).cumprod()
    out = build_stress_test({"X": {"name": "測試", "shares": 1000}}, {"X": pd.DataFrame({"Close": s})},
                            pd.DataFrame({"Close": m}))
    assert "(-40.0%)" in out.replace("（", "(").replace("）", ")"), out
    print("portfolio 壓力測試自我檢查 OK")

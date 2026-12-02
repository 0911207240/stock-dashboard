"""報告入口 — 早盤委派 scanner.py，盤後 / 週報由本模組處理，結果存入 push_reports.json 供儀表板顯示"""
import json
import sys
from datetime import datetime
from pathlib import Path

from tw_calendar import is_trading_day
from data_fetcher import fetch_all, WATCHLIST, SECTORS
from sector_rotation import (
    calc_sector_momentum, build_sector_weekly_report,
    calc_holding_correlation, build_correlation_warning,
)

_REPORTS_FILE = Path("push_reports.json")


def _save_report(key: str, text: str):
    try:
        data = json.loads(_REPORTS_FILE.read_text(encoding="utf-8")) if _REPORTS_FILE.exists() else {}
    except Exception:
        data = {}
    data[key] = text
    data[f"{key}_time"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    _REPORTS_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2))


def build_weekly_message(weekly: list[dict], date_str: str,
                         sector_report: str = "", corr_warning: str = "") -> str:
    """週報：漲跌排行 + 強勢/弱勢股彙整"""
    sorted_w = sorted(weekly, key=lambda x: x["chg_w"], reverse=True)
    gainers  = [x for x in sorted_w if x["chg_w"] > 0][:5]
    losers   = [x for x in reversed(sorted_w) if x["chg_w"] < 0][:5]

    strong = [x for x in sorted_w
              if x["chg_w"] > 1 and x["trend"] == "多" and x["macd_bull"]][:5]
    weak = [x for x in sorted_w
            if x["chg_w"] < -1 and x["trend"] == "空"][:5]

    lines = [f"📊 【週報 {date_str}】監測 {len(weekly)} 檔", ""]

    if gainers:
        lines.append("🔥 本週漲幅 Top5")
        for i, x in enumerate(gainers, 1):
            lines.append(f"  {i}. {x['name']} ${x['close']:.1f}  +{x['chg_w']:.1f}%")
        lines.append("")

    if losers:
        lines.append("📉 本週跌幅 Top5")
        for i, x in enumerate(losers, 1):
            lines.append(f"  {i}. {x['name']} ${x['close']:.1f}  {x['chg_w']:.1f}%")
        lines.append("")

    if strong:
        lines.append("✅ 強勢股（漲＋多頭＋MACD多）")
        for x in strong:
            lines.append(f"  {x['name']}  RSI {x['rsi']:.0f}  週漲 +{x['chg_w']:.1f}%")
        lines.append("")

    if weak:
        lines.append("⚠️ 弱勢股（跌＋空頭排列）")
        for x in weak:
            lines.append(f"  {x['name']}  RSI {x['rsi']:.0f}  週跌 {x['chg_w']:.1f}%")
        lines.append("")

    if sector_report:
        lines.append(sector_report)
    if corr_warning:
        lines.append(corr_warning)
    lines.append("")
    lines.append("⚠️ 資料 T+1，僅供參考")
    return "\n".join(lines)


def run_push(push_type: str = "morning") -> str:
    """執行推播，回傳結果摘要字串"""
    if push_type == "afternoon":
        return _run_afternoon_push()
    if push_type == "aftermarket":
        return _run_aftermarket_push()
    if push_type == "weekly":
        return _run_weekly_push()
    if push_type == "portfolio":
        return _run_portfolio_push()
    # morning / all → 委派給 scanner（功能完整版）
    from scanner import run_scan
    found = run_scan()
    return f"早盤掃描完成，{len(found) if found else 0} 檔有訊號"


def _run_weekly_push() -> str:
    """週報：本週漲跌排行 + 強勢 / 弱勢股 + 板塊輪動 + 持倉相關性"""
    from analyzer import add_indicators

    date_str = datetime.now().strftime("%m/%d")

    try:
        all_data = fetch_all(period="1mo")
    except Exception as e:
        return f"週報資料抓取失敗：{e}"

    weekly = []
    for name, df in all_data.items():
        if df is None or df.empty or len(df) < 6:
            continue
        try:
            df = add_indicators(df)
            latest   = df.iloc[-1]
            week_ago = df.iloc[-6]
            close    = float(latest["Close"])
            ref      = float(week_ago["Close"])
            chg_w    = (close - ref) / ref * 100

            ma5  = float(latest.get("MA5",  close) or close)
            ma20 = float(latest.get("MA20", close) or close)
            ma60 = float(latest.get("MA60", close) or close)
            rsi  = float(latest.get("RSI",  50)    or 50)
            macd_v   = float(latest.get("MACD",        0) or 0)
            macd_sig = float(latest.get("MACD_signal", 0) or 0)

            trend     = "多" if ma5 > ma20 > ma60 else ("空" if ma5 < ma20 < ma60 else "中")
            macd_bull = macd_v > macd_sig

            weekly.append({
                "name":      name,
                "ticker":    WATCHLIST.get(name, ""),
                "close":     close,
                "chg_w":     chg_w,
                "trend":     trend,
                "macd_bull": macd_bull,
                "rsi":       rsi,
            })
        except Exception:
            continue

    if not weekly:
        return "週報：無資料"

    sector_report = ""
    try:
        sector_list   = calc_sector_momentum(all_data, SECTORS)
        sector_report = build_sector_weekly_report(sector_list)
    except Exception:
        pass

    corr_warning = ""
    holdings = {}
    try:
        from portfolio_manager import load as load_holdings
        holdings      = load_holdings()
        holding_names = [v["name"] for v in holdings.values()]
        alerts        = calc_holding_correlation(all_data, holding_names)
        corr_warning  = build_correlation_warning(alerts)
    except Exception as e:
        print(f"  [週報] 相關性檢查失敗：{e}")

    stress = ""
    try:
        from data_fetcher import fetch, fetch_taiex
        from portfolio import build_stress_test
        stress = build_stress_test(holdings, {t: fetch(t, "6mo") for t in holdings}, fetch_taiex("6mo"))
    except Exception as e:
        print(f"  [週報] 壓力測試失敗：{e}")

    msg = build_weekly_message(weekly, date_str,
                               sector_report=sector_report,
                               corr_warning=corr_warning + ("\n\n" + stress if stress else ""))
    _save_report("weekly", msg)
    return f"週報已存入 push_reports.json，共 {len(weekly)} 檔"


def _run_aftermarket_push() -> str:
    """盤後推播（13:30）：當日強勢 / 弱勢 / 爆量彙整"""
    if not is_trading_day():
        return "非交易日，跳過"

    date_str = datetime.now().strftime("%m/%d")

    try:
        all_data = fetch_all(period="5d")
    except Exception as e:
        return f"盤後資料抓取失敗：{e}"

    gainers, losers, surge = [], [], []

    for name, df in all_data.items():
        if df is None or df.empty or len(df) < 2:
            continue
        try:
            latest    = df.iloc[-1]
            prev      = df.iloc[-2]
            close     = float(latest["Close"])
            prev_c    = float(prev["Close"])
            chg_pct   = (close - prev_c) / prev_c * 100
            vol_today = float(latest.get("Volume", 0))
            vol_prev  = float(prev.get("Volume", 1))
            vol_ratio = vol_today / vol_prev if vol_prev > 0 else 1.0

            item = {"name": name, "close": close,
                    "chg_pct": chg_pct, "vol_ratio": vol_ratio}

            if chg_pct >= 3.0:
                gainers.append(item)
            elif chg_pct <= -3.0:
                losers.append(item)

            if vol_ratio >= 2.5 and abs(chg_pct) >= 1.5:
                surge.append(item)
        except Exception:
            continue

    gainers.sort(key=lambda x: -x["chg_pct"])
    losers.sort(key=lambda x: x["chg_pct"])
    surge.sort(key=lambda x: -x["vol_ratio"])

    if not gainers and not losers and not surge:
        return "盤後無顯著異動"

    lines = [f"📊 盤後異動彙整（{date_str}）", ""]

    if gainers:
        lines.append("🔴 強勢股（+3%↑）")
        for d in gainers[:5]:
            lines.append(f"  {d['name']} +{d['chg_pct']:.1f}%  ${d['close']:.1f}")
        lines.append("")

    if losers:
        lines.append("🟢 弱勢股（-3%↓）")
        for d in losers[:5]:
            lines.append(f"  {d['name']} {d['chg_pct']:.1f}%  ${d['close']:.1f}")
        lines.append("")

    if surge:
        lines.append("🔥 爆量異動（量比≥2.5x）")
        for d in surge[:5]:
            arrow = "▲" if d["chg_pct"] >= 0 else "▼"
            lines.append(
                f"  {d['name']} {arrow}{abs(d['chg_pct']):.1f}%  量比 {d['vol_ratio']:.1f}x"
            )

    lines.append("\n⚠️ 資料 T+1，僅供參考")
    _save_report("aftermarket", "\n".join(lines))
    return f"盤後彙整已存入 push_reports.json：強勢 {len(gainers)} 檔 / 弱勢 {len(losers)} 檔 / 爆量 {len(surge)} 檔"


def _run_portfolio_push() -> str:
    """盤後持倉快照（14:00）：市值＋損益＋停損/停利＋再平衡＋除息提醒"""
    if not is_trading_day():
        return "非交易日，跳過"

    from data_fetcher import fetch_all, WATCHLIST
    from portfolio import (
        HOLDINGS, calc_summary,
        build_portfolio_message, build_alert_message,
        build_rebalance_alert, build_dividend_alert_message,
    )

    try:
        all_data = fetch_all(period="5d")
    except Exception as e:
        return f"持倉資料抓取失敗：{e}"

    summary = calc_summary(all_data)

    parts = []

    alert_msg = build_alert_message(dict(summary))
    if alert_msg:
        parts.append(alert_msg)

    portfolio_msg = build_portfolio_message(dict(summary))
    parts.append(portfolio_msg)

    rebalance_msg = build_rebalance_alert(dict(summary))
    if rebalance_msg:
        parts.append(rebalance_msg)

    div_msg = build_dividend_alert_message(WATCHLIST)
    if div_msg:
        parts.append(div_msg)

    if parts:
        _save_report("portfolio", "\n\n".join(parts))

    date_str = datetime.now().strftime("%m/%d")
    return f"持倉快照已存入 push_reports.json（{date_str}）"


def _run_afternoon_push() -> str:
    """下午報告（13:30）：盤後異動彙整 + 持倉快照，合成一則推播"""
    if not is_trading_day():
        return "非交易日，跳過"

    date_str = datetime.now().strftime("%m/%d")

    try:
        all_data = fetch_all(period="5d")
    except Exception as e:
        return f"下午資料抓取失敗：{e}"

    # ── 盤後異動 ──────────────────────────────────
    gainers, losers, surge = [], [], []
    for name, df in all_data.items():
        if df is None or df.empty or len(df) < 2:
            continue
        try:
            latest    = df.iloc[-1]
            prev      = df.iloc[-2]
            close     = float(latest["Close"])
            prev_c    = float(prev["Close"])
            chg_pct   = (close - prev_c) / prev_c * 100
            vol_today = float(latest.get("Volume", 0))
            vol_prev  = float(prev.get("Volume", 1))
            vol_ratio = vol_today / vol_prev if vol_prev > 0 else 1.0
            item = {"name": name, "close": close, "chg_pct": chg_pct, "vol_ratio": vol_ratio}
            if chg_pct >= 3.0:
                gainers.append(item)
            elif chg_pct <= -3.0:
                losers.append(item)
            if vol_ratio >= 2.5 and abs(chg_pct) >= 1.5:
                surge.append(item)
        except Exception:
            continue

    gainers.sort(key=lambda x: -x["chg_pct"])
    losers.sort(key=lambda x: x["chg_pct"])
    surge.sort(key=lambda x: -x["vol_ratio"])

    lines = [f"📊 下午快報（{date_str}）", ""]

    if gainers:
        lines.append("🔴 強勢股（+3%↑）")
        for d in gainers[:5]:
            lines.append(f"  {d['name']} +{d['chg_pct']:.1f}%  ${d['close']:.1f}")
        lines.append("")
    if losers:
        lines.append("🟢 弱勢股（-3%↓）")
        for d in losers[:5]:
            lines.append(f"  {d['name']} {d['chg_pct']:.1f}%  ${d['close']:.1f}")
        lines.append("")
    if surge:
        lines.append("🔥 爆量異動（量比≥2.5x）")
        for d in surge[:5]:
            arrow = "▲" if d["chg_pct"] >= 0 else "▼"
            lines.append(f"  {d['name']} {arrow}{abs(d['chg_pct']):.1f}%  量比 {d['vol_ratio']:.1f}x")
        lines.append("")

    if not gainers and not losers and not surge:
        lines.append("今日無顯著異動")
        lines.append("")

    # ── 持倉快照 ──────────────────────────────────
    try:
        from portfolio import (
            HOLDINGS, calc_summary,
            build_portfolio_message, build_alert_message,
            build_rebalance_alert,
        )
        summary = calc_summary(all_data)
        alert_msg = build_alert_message(dict(summary))
        if alert_msg:
            lines.append(alert_msg)
            lines.append("")
        portfolio_msg = build_portfolio_message(dict(summary))
        lines.append(portfolio_msg)
        rebalance_msg = build_rebalance_alert(dict(summary))
        if rebalance_msg:
            lines.append("")
            lines.append(rebalance_msg)
    except Exception as e:
        lines.append(f"（持倉資料抓取失敗：{e}）")

    lines.append("\n⚠️ 資料 T+1，僅供參考")
    _save_report("afternoon", "\n".join(lines))
    return f"下午報告已存入 push_reports.json：強勢 {len(gainers)} 檔 / 弱勢 {len(losers)} 檔 / 爆量 {len(surge)} 檔"


if __name__ == "__main__":
    push_type = sys.argv[1] if len(sys.argv) > 1 else "morning"
    print(run_push(push_type))

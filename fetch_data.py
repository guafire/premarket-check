#!/usr/bin/env python3
"""台股盤前檢查：抓四項資料，整理後寫入 data.json。
只使用 Python 內建功能，不需要安裝任何套件。

用法：
  python3 fetch_data.py            # 正常執行（週末、休市日自動略過）
  python3 fetch_data.py --force    # 強制執行（測試用，休市日也會更新）
"""
import datetime as dt
import html
import http.cookiejar
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

TW = dt.timezone(dt.timedelta(hours=8))
UA = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
}
OUT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data.json")

# 試撮樣本：大型權值股 50 檔（不是全市場，想增減直接改這個清單）
BASKET = [
    "2330", "2317", "2454", "2308", "2382", "2412", "2881", "2882", "2891", "2886",
    "2884", "1301", "1303", "2002", "2303", "3711", "2357", "2603", "2885", "2892",
    "5880", "2880", "2883", "2890", "1216", "2912", "3008", "3034", "3037", "4938",
    "6505", "2379", "2327", "2395", "3045", "1101", "1326", "2301", "2345", "2353",
    "2356", "2408", "2409", "2474", "2609", "2615", "3231", "3481", "3661", "6669",
]
MIN_PREOPEN_STOCKS = 30  # 取得試撮價的股票少於這個數字，就當作資料不足


# ---------------------------------------------------------------- 基本工具
def fetch(url, data=None, headers=None, opener=None, retries=3, timeout=25):
    """下載網址內容（暫時性錯誤會自動重試；錯誤訊息會帶上網址，方便除錯）。"""
    h = dict(UA)
    h.update(headers or {})
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, data=body, headers=h)
            opener_open = opener.open if opener else urllib.request.urlopen
            with opener_open(req, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            try:
                snippet = e.read()[:120].decode("utf-8", errors="replace")
            except Exception:  # noqa: BLE001
                snippet = ""
            last = RuntimeError(f"HTTP {e.code} {e.reason or ''} 網址={url[:100]} 回應={snippet!r}")
            if e.code in (400, 401, 403, 404):  # 重試也不會好，直接回報
                raise last
            time.sleep(2 * (i + 1))
        except Exception as e:  # noqa: BLE001
            last = RuntimeError(f"{type(e).__name__}: {e} 網址={url[:100]}")
            time.sleep(2 * (i + 1))
    raise last


def safe(name, fn):
    """單一項目失敗不影響其他項目。"""
    try:
        return fn()
    except Exception as e:  # noqa: BLE001
        print(f"[{name}] 失敗：{e!r}", file=sys.stderr)
        return {"status": "missing", "reason": str(e)[:150]}


def fmt_pct(p):
    arrow = "▲" if p > 0 else "▼" if p < 0 else ""
    return f"{arrow}{abs(p):.2f}%"


def html_to_text(s):
    s = re.sub(r"(?is)<(script|style).*?</\1>", " ", s)
    s = re.sub(r"(?s)<[^>]+>", " ", s)
    s = html.unescape(s)
    return re.sub(r"\s+", " ", s)


# ---------------------------------------------------------------- 美股 / VIX
def yahoo_daily(symbol):
    """取得最近一個交易日收盤價與前一日比較。"""
    last_err = None
    for host in ("query1", "query2"):
        url = (
            f"https://{host}.finance.yahoo.com/v8/finance/chart/"
            f"{urllib.parse.quote(symbol)}?range=10d&interval=1d"
        )
        try:
            j = json.loads(fetch(url))
            r = j["chart"]["result"][0]
            off = r["meta"].get("gmtoffset", 0)
            closes = r["indicators"]["quote"][0]["close"]
            rows = [(t, c) for t, c in zip(r["timestamp"], closes) if c is not None]
            if len(rows) < 2:
                raise ValueError("收盤資料不足兩筆")
            (_, prev), (t, last) = rows[-2], rows[-1]
            day = dt.datetime.fromtimestamp(t + off, dt.timezone.utc).strftime("%Y-%m-%d")
            return {
                "close": round(last, 2),
                "chg": round(last - prev, 2),
                "pct": round((last - prev) / prev * 100, 2),
                "date": day,
            }
        except Exception as e:  # noqa: BLE001
            last_err = e
    raise last_err


def get_us():
    nas = yahoo_daily("^IXIC")
    dow = yahoo_daily("^DJI")
    if nas["pct"] > 0 and dow["pct"] > 0:
        signal, label = "bull", "偏多"
    elif nas["pct"] < 0 and dow["pct"] < 0:
        signal, label = "bear", "偏空"
    else:
        signal, label = "neutral", "中性"
    return {
        "status": "ok",
        "signal": signal,
        "label": label,
        "headline": f"那斯達克 {fmt_pct(nas['pct'])}　道瓊 {fmt_pct(dow['pct'])}",
        "detail": f"那斯達克 {nas['close']:,.2f}／道瓊 {dow['close']:,.2f}",
        "asof": nas["date"],
    }


def get_vix():
    v = yahoo_daily("^VIX")
    big = v["close"] > 20
    return {
        "status": "ok",
        "signal": "volatile" if big else "calm",
        "label": "波動較大" if big else "波動較小",
        "headline": f"VIX {v['close']:.2f}",
        "detail": "高於 20 代表今天波動可能較大" if big else "低於 20，盤勢相對穩定",
        "asof": v["date"],
    }


# ---------------------------------------------------------------- 台指期夜盤
TAIFEX_URL = "https://www.taifex.com.tw/cht/3/futDailyMarketReport"


def parse_chg(tok):
    """'▼-744' -> -744；'▲126' -> 126；'0' -> 0；'-' -> None"""
    tok = tok.strip()
    if tok in ("", "-"):
        return None
    sign = -1 if "▼" in tok else 1 if "▲" in tok else None
    v = float(re.sub(r"[▲▼+%,\s]", "", tok))
    return v if sign is None else abs(v) * sign


def get_night(today):
    form = {
        "queryType": "2",
        "marketCode": "1",  # 1 = 盤後（夜盤）
        "dateaddcnt": "",
        "commodity_id": "TX",
        "commodity_id2": "",
        "queryDate": today.strftime("%Y/%m/%d"),
        "MarketCode": "1",
        "commodity_idt": "TX",
    }
    raw = fetch(TAIFEX_URL, data=form, headers={"Referer": TAIFEX_URL})
    text = html_to_text(raw.decode("utf-8", errors="replace"))

    idx = text.find("盤後交易時段行情表")
    if idx < 0:
        if "查無" in text or "無資料" in text:
            return {"status": "closed", "reason": "期交所查無今日資料（可能休市）"}
        raise ValueError("期交所頁面格式與預期不同，找不到盤後行情表")

    m_date = re.search(r"日期:\s*(\d{4}/\d{2}/\d{2})", text)
    if m_date and m_date.group(1) != today.strftime("%Y/%m/%d"):
        raise ValueError(f"期交所回傳的日期是 {m_date.group(1)}，不是今天")

    pat = re.compile(r"\bTX\s+(\d{6})\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)")
    for m in pat.finditer(text, idx):
        month, _o, _h, _l, last, chg_tok, pct_tok, _vol = m.groups()
        chg = parse_chg(chg_tok)
        if chg is None or last == "-":
            continue
        pct = parse_chg(pct_tok) or 0.0
        last_v = float(last.replace(",", ""))
        if chg > 0:
            signal, label, word = "bull", "偏多", "收紅"
        elif chg < 0:
            signal, label, word = "bear", "偏空", "收黑"
        else:
            signal, label, word = "neutral", "中性", "平盤"
        sign = "▲" if chg > 0 else "▼" if chg < 0 else ""
        return {
            "status": "ok",
            "signal": signal,
            "label": label,
            "headline": f"夜盤{word}　{sign}{abs(chg):,.0f} 點（{fmt_pct(pct)}）",
            "detail": f"臺股期貨 {month} 契約，最後成交 {last_v:,.0f}",
            "asof": today.strftime("%Y-%m-%d"),
        }
    raise ValueError("盤後行情表裡找不到有成交的 TX 契約")


# ---------------------------------------------------------------- 試撮
def num(x):
    try:
        v = float(str(x).replace(",", ""))
        return v if v > 0 else None
    except (TypeError, ValueError):
        return None


def get_preopen(now, force=False):
    test_mode = now.hour >= 9
    if test_mode and not force:
        return {"status": "missing", "reason": "已過 09:00，試撮已結束，這項不適用"}

    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    try:
        fetch("https://mis.twse.com.tw/stock/index.jsp", opener=opener)  # 先拿 cookie
    except Exception as e:  # noqa: BLE001
        print(f"[試撮] 取得 cookie 失敗（仍繼續嘗試）：{e}", file=sys.stderr)

    ex = "|".join(f"tse_{c}.tw" for c in BASKET)
    query = (
        "/stock/api/getStockInfo.jsp?ex_ch="
        + urllib.parse.quote(ex, safe="|_.")
        + f"&json=1&delay=0&_={int(time.time() * 1000)}"
    )
    j, errors = None, []
    for scheme in ("https", "http"):
        try:
            raw = fetch(
                f"{scheme}://mis.twse.com.tw" + query,
                opener=opener,
                headers={"Referer": "https://mis.twse.com.tw/stock/fibest.jsp"},
            )
            j = json.loads(raw)
            break
        except Exception as e:  # noqa: BLE001
            errors.append(str(e))
            print(f"[試撮] {scheme} 失敗：{e}", file=sys.stderr)
    if j is None:
        raise ValueError(" ／ ".join(errors)[:300])
    arr = j.get("msgArray") or []
    if arr:  # 留一筆原始資料在紀錄裡，方便日後檢查欄位
        print("[試撮] 範例原始資料：", json.dumps(arr[0], ensure_ascii=False)[:600])

    up = down = flat = 0
    for m in arr:
        y = num(m.get("y"))  # 昨收
        p = num(m.get("z")) or num(m.get("pz"))  # 試撮價（開盤前 z 通常是 "-"）
        if y is None or p is None:
            continue
        if p > y:
            up += 1
        elif p < y:
            down += 1
        else:
            flat += 1
    used = up + down + flat
    if used < MIN_PREOPEN_STOCKS:
        raise ValueError(f"只取得 {used} 檔的試撮價（至少需要 {MIN_PREOPEN_STOCKS} 檔）")

    if up > down:
        signal, label = "bull", "偏多"
    elif down > up:
        signal, label = "bear", "偏空"
    else:
        signal, label = "neutral", "中性"
    return {
        "status": "ok",
        "signal": signal,
        "label": label,
        "headline": f"上漲 {up} 家　下跌 {down} 家",
        "detail": f"大型權值股 {used} 檔樣本（非全市場），持平 {flat} 家" + ("　【測試模式：已開盤，非試撮】" if test_mode else ""),
        "live": not test_mode,
        "asof": now.strftime("%Y-%m-%d %H:%M"),
    }


# ---------------------------------------------------------------- 綜合結論
def conclude(items):
    sigs = [items[k]["signal"] for k in ("us", "preopen", "night") if items[k].get("status") == "ok"]
    bull, bear, neu = sigs.count("bull"), sigs.count("bear"), sigs.count("neutral")
    n = len(sigs)
    if n == 0:
        label, tone = "資料不足", "none"
    elif bull > bear:
        label, tone = "偏多", "bull"
    elif bear > bull:
        label, tone = "偏空", "bear"
    else:
        label, tone = "中性", "neutral"
    summary = f"{n} 項方向判斷中：{bull} 項偏多、{bear} 項偏空" + (f"、{neu} 項中性" if neu else "")
    if n < 3:
        summary += f"（有 {3 - n} 項資料暫缺）"
    return {"label": label, "tone": tone, "bull": bull, "bear": bear, "neutral": neu, "available": n, "summary": summary}


def load_existing():
    try:
        with open(OUT_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------- 主程式
def main():
    force = "--force" in sys.argv or os.environ.get("FORCE") == "1"
    now = dt.datetime.now(TW)
    today = now.date()
    print(f"台灣時間 {now:%Y-%m-%d %H:%M:%S}，force={force}")

    if today.weekday() >= 5 and not force:
        print("週末，不更新。")
        return 0

    night = safe("夜盤", lambda: get_night(today))
    if night.get("status") == "closed" and not force:
        print("期交所今日查無資料，視為休市日，不更新。")
        return 0

    items = {
        "us": safe("美股", get_us),
        "vix": safe("VIX", get_vix),
        "preopen": safe("試撮", lambda: get_preopen(now, force)),
        "night": night,
    }
    for k, v in items.items():
        print(f"  {k}: {v.get('status')} {v.get('headline', v.get('reason', ''))}")

    if not any(v.get("status") == "ok" for v in items.values()):
        print("四項資料都抓不到，不覆蓋舊資料。", file=sys.stderr)
        return 1

    vix = items["vix"]
    # 「完整的盤前資料」：美股、試撮、夜盤三項都成功，而且試撮是開盤前抓的
    complete = (
        all(items[k].get("status") == "ok" for k in ("us", "preopen", "night"))
        and items["preopen"].get("live") is True
    )
    out = {
        "updated_at": now.isoformat(timespec="seconds"),
        "trading_date": today.strftime("%Y-%m-%d"),
        "complete": complete,
        "conclusion": conclude(items),
        "volatility": {"label": vix.get("label", "資料暫缺"), "signal": vix.get("signal", "none")},
        "items": items,
    }
    old = load_existing()
    if (
        not force
        and not complete
        and old
        and old.get("trading_date") == out["trading_date"]
        and old.get("complete")
    ):
        print("今天已經有完整的盤前資料，這次抓到的比較不完整（可能是排程太晚），保留舊資料，不覆蓋。")
        return 0

    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print("已寫入 data.json，結論：", out["conclusion"]["label"])
    return 0


if __name__ == "__main__":
    sys.exit(main())

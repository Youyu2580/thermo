# -*- coding: utf-8 -*-
"""资金温度计：量价口径的行情/风格判定，输出单文件 HTML（无外部依赖）。"""
import json
import os
import time
import urllib.request
from datetime import datetime, timezone, timedelta

import chart_svg

try:
    import daily_block
except Exception:  # noqa
    daily_block = None

try:
    import basis_block
except Exception:  # noqa
    basis_block = None

try:
    import nine_block
except Exception:  # noqa
    nine_block = None

try:
    import layer_block
except Exception:  # noqa
    layer_block = None

# 新浪当日快照：只用来拿「最近交易日」和「当日成交额」，
# 给中证官网的日线补最后一根（中证官网要等当晚才出当日数据）。
SNAP = {"000300": "sh000300", "000922": "sh000922", "000985": "sh000985"}
LIVE_JSON = "https://youyu2580.github.io/thermo/data.json"

HDR = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0 Safari/537.36",
    "Referer": "https://quote.eastmoney.com/",
}
TZ = timezone(timedelta(hours=8))

# 主基准（上证）+ 风格/全指
IDX = {
    "sh": ("000001", "上证"),
    "hs300": ("000300", "沪深300"),
    "div": ("000922", "中证红利"),
    "all": ("000985", "中证全指"),
}
# 板块代理统一用中证/国证指数（官方成交额 + PE，口径稳定）
SECTORS = [
    ("000935", "信息技术"), ("H30184", "半导体"), ("000688", "科创50"),
    ("399967", "军工"), ("000933", "医药"), ("000932", "主要消费"),
    ("000928", "能源"), ("000930", "工业"), ("000934", "金融"),
    ("000922", "中证红利"), ("000300", "沪深300"),
]
TENCENT = {"000001": "sh000001", "000300": "sh000300", "000922": "sh000922",
           "000985": "sh000985", "399006": "sz399006",
           "000688": "sh000688", "399967": "sz399967", "000935": "sh000935",
           "000932": "sh000932", "000928": "sh000928", "000930": "sh000930",
           "000934": "sh000934", "000933": "sh000933",
           "H30184": "shH30184"}


_LAST = [0.0]


def _cs_get(url):
    """中证官网限速：请求间隔 0.6s，失败退避重试 3 次。"""
    for i in range(3):
        gap = time.time() - _LAST[0]
        if gap < 0.6:
            time.sleep(0.6 - gap)
        _LAST[0] = time.time()
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": HDR["User-Agent"],
                "Referer": "https://www.csindex.com.cn/"})
            with urllib.request.urlopen(req, timeout=25) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception:
            time.sleep(1.2 * (i + 1))
    raise RuntimeError("csindex 请求失败: " + url[:80])


def _fetch_cs(code, days=1500):
    start = (datetime.now(TZ) - timedelta(days=days)).strftime("%Y%m%d")
    end = datetime.now(TZ).strftime("%Y%m%d")
    url = ("https://www.csindex.com.cn/csindex-home/perf/index-perf"
           f"?indexCode={code}&startDate={start}&endDate={end}")
    rows = _cs_get(url).get("data") or []
    out = []
    for x in rows:
        try:
            amt = float(x.get("tradingValue") or 0)
            dt = str(x["tradeDate"])
            if len(dt) == 8:
                dt = f"{dt[:4]}-{dt[4:6]}-{dt[6:8]}"
            out.append({"d": dt, "close": float(x["close"]),
                        "vol": amt, "amt": amt})
        except Exception:
            continue
    return out


def _fetch_tencent(code, lmt):
    """腾讯日线：收盘后即可拿到当日数据，但只有成交量、没有成交额（amt 置 None，
    绝不能拿成交量当成交额去算占比，两者差 5~6 个数量级）。

    web.ifzq 偶发 501，ifzq 主域更稳，两个都试（nine_block 早已这么干）。
    """
    sym = TENCENT.get(code)
    if not sym:
        return []
    last_err = None
    for host in ("https://ifzq.gtimg.cn", "https://web.ifzq.gtimg.cn"):
        try:
            url = (f"{host}/appstock/app/fqkline/get?"
                   f"param={sym},day,,,{min(lmt, 800)},qfq")
            req = urllib.request.Request(url, headers=HDR)
            with urllib.request.urlopen(req, timeout=15) as r:
                obj = json.loads(r.read().decode("utf-8"))
            node = (obj.get("data") or {}).get(sym) or {}
            ks = node.get("day") or node.get("qfqday") or []
            out = []
            for x in ks[-lmt:]:
                d = str(x[0])[:10]
                if len(d) == 8:
                    d = f"{d[:4]}-{d[4:6]}-{d[6:8]}"
                v = float(x[5]) if len(x) > 5 and x[5] not in ("", "-") else 0.0
                out.append({"d": d, "close": float(x[2]), "vol": v, "amt": None})
            if out:
                return out
        except Exception as e:  # noqa
            last_err = e
    if last_err:
        raise last_err
    return []


def _cs_amt_map(code):
    """中证官网日线 -> {日期: 成交额(亿元)}。官网当晚才更新当日数据，只当成交额底稿。"""
    return {x["d"]: x["amt"] for x in _fetch_cs(code) if x.get("amt")}


def sina_snaps(syms):
    """新浪当日快照，一次取多个：{sym: {"date","close","amt"}}（amt 单位亿元）。"""
    url = "https://hq.sinajs.cn/list=" + ",".join(syms)
    req = urllib.request.Request(url, headers={
        "User-Agent": HDR["User-Agent"], "Referer": "https://finance.sina.com.cn/"})
    with urllib.request.urlopen(req, timeout=12) as r:
        txt = r.read().decode("gbk", "replace")
    out = {}
    for line in txt.splitlines():
        if "=" not in line or '"' not in line:
            continue
        sym = line.split("hq_str_")[-1].split("=")[0].strip()
        f = line.split('"')[1].split(",")
        if len(f) < 31 or not f[30]:
            continue
        try:
            out[sym] = {"date": f[30], "close": float(f[3]),
                        "amt": round(float(f[9]) / 1e8, 2) if f[9] else None}
        except Exception:
            continue
    return out


def em_snaps(codes=("000300", "000922", "000985")):
    """东财当日快照：{code: {"close","amt"}}（成交额单位亿元）。新浪快照失败时用它补当日成交额。"""
    secids = ",".join("1." + c for c in codes)
    url = ("https://push2.eastmoney.com/api/qt/ulist.np/get?fltt=2&secids=" + secids
           + "&fields=f2,f3,f6,f12")
    req = urllib.request.Request(url, headers={
        "User-Agent": HDR["User-Agent"], "Referer": "https://quote.eastmoney.com/"})
    with urllib.request.urlopen(req, timeout=12) as r:
        obj = json.loads(r.read().decode("utf-8"))
    out = {}
    for x in ((obj.get("data") or {}).get("diff") or []):
        try:
            out[str(x.get("f12"))] = {"close": float(x["f2"]),
                                      "amt": round(float(x["f6"]) / 1e8, 2)}
        except Exception:
            continue
    return out


def after_close(mdate):
    """当日快照只在收盘后（15:05 起）才当完整成交额用，盘中拿到的是半天量。"""
    now = datetime.now(TZ)
    d, hm = now.strftime("%Y-%m-%d"), now.strftime("%H%M")
    return not (d == mdate and hm < "1505")


def market_date():
    """最近一个已收盘交易日：取新浪快照的日期字段（盘中/盘后都指向最后一个成交日）。"""
    try:
        s = sina_snaps(["sh000001"]).get("sh000001") or {}
        if s.get("date"):
            return s["date"]
    except Exception:
        pass
    try:
        url = "https://qt.gtimg.cn/q=sh000001"
        req = urllib.request.Request(url, headers={"User-Agent": HDR["User-Agent"]})
        with urllib.request.urlopen(req, timeout=10) as r:
            f = r.read().decode("gbk", "replace").split('"')[1].split("~")
        t = f[30][:8]
        return f"{t[:4]}-{t[4:6]}-{t[6:8]}"
    except Exception:
        return None


def fetch_index_perf(code, start="20170101"):
    """返回 [(YYYY-MM-DD, 市盈率), ...]（中证官网字段 peg 实为 PE）。"""
    end = datetime.now(TZ).strftime("%Y%m%d")
    url = ("https://www.csindex.com.cn/csindex-home/perf/index-perf"
           f"?indexCode={code}&startDate={start}&endDate={end}")
    rows = _cs_get(url).get("data") or []
    out = []
    for x in rows:
        pe = x.get("peg")
        d = str(x.get("tradeDate") or "")
        if pe and len(d) == 8:
            out.append((f"{d[:4]}-{d[4:6]}-{d[6:8]}", float(pe)))
    return out


EM_IDX = {"000001": "1.000001", "399006": "0.399006",
          "000300": "1.000300", "000922": "1.000922", "000985": "1.000985"}


def _fetch_em(code, lmt):
    """东财日线（带成交额）：腾讯被限流 501 时的第二选择，只在三条宽基/风格指数上用。"""
    secid = EM_IDX.get(code)
    if not secid:
        return []
    url = ("https://push2his.eastmoney.com/api/qt/stock/kline/get"
           f"?secid={secid}&fields1=f1,f2,f3&fields2=f51,f52,f53,f54,f55,f56,f57"
           f"&klt=101&fqt=0&end=20500101&lmt={min(lmt, 1000)}")
    req = urllib.request.Request(url, headers=HDR)
    with urllib.request.urlopen(req, timeout=15) as r:
        obj = json.loads(r.read().decode("utf-8"))
    out = []
    for k in ((obj.get("data") or {}).get("klines") or []):
        p = str(k).split(",")
        if len(p) < 7:
            continue
        try:
            out.append({"d": p[0], "close": float(p[2]), "vol": float(p[5] or 0),
                        "amt": round(float(p[6]) / 1e8, 2) if p[6] else None})
        except Exception:
            continue
    return out


SRC_LOG = {}


def fetch_kline(code, lmt=520, want=None):
    """价格序列，三源串联：腾讯 → 东财 → 中证官网。

    拿到的最后一根如果已经是 want（最近交易日）就立刻收工；否则继续问下一个源，
    最后取「日期最新」的那一条。腾讯只有收盘价没有成交额，成交额走另一条链。

    ⚠ 顺序不能反。2026-11-20 的教训：先打中证官网时，16:41 那次跑只拿到 11-19，
    整页日期跟着退回 T-1，而宽度/基差/上证都是 11-20，同页混两天。
    """
    best = None
    for name, call in (("腾讯", lambda: _fetch_tencent(code, lmt)),
                       ("东财", lambda: _fetch_em(code, lmt)),
                       ("中证官网", lambda: _fetch_cs(code))):
        got = None
        for _ in range(2):
            try:
                out = call()
                if len(out) >= 60:
                    got = out[-lmt:]
                    break
            except Exception:
                pass
            time.sleep(0.5)
        if got is None:
            continue
        d = got[-1]["d"]
        if best is None or d > best[1]:
            best = (name, d, got)
        if not want or d >= want:  # 没指定目标日 / 已经够新了，收工
            break
    if best is None:
        SRC_LOG[code] = "失败"
        print(f"[warn] {code} 取数失败")
        return []
    SRC_LOG[code] = best[0]
    return best[2]


_PREV = [None]


def prev_payload():
    """上一版页面数据。云端 checkout 里没有 site/，所以先本地、再回读线上 Pages。"""
    if _PREV[0] is not None:
        return _PREV[0]
    try:
        with open("site/data.json", encoding="utf-8") as f:
            _PREV[0] = json.load(f) or {}
    except Exception:
        _PREV[0] = {}
    if not _PREV[0]:
        try:
            req = urllib.request.Request(
                LIVE_JSON + "?t=" + str(int(time.time())),
                headers={"User-Agent": HDR["User-Agent"], "Cache-Control": "no-cache"})
            with urllib.request.urlopen(req, timeout=20) as r:
                _PREV[0] = json.loads(r.read().decode("utf-8")) or {}
            print("[info] 上一版数据取自线上 Pages")
        except Exception as e:  # noqa
            print(f"[warn] 上一版数据取不到：{e}")
    return _PREV[0]


def ma(arr, n):
    return sum(arr[-n:]) / n if len(arr) >= n else None


def pctile(arr, v):
    if not arr:
        return None
    s = sorted(arr)
    lo = sum(1 for x in s if x < v)
    return round(lo / len(s) * 100)


def main():
    data = {}
    # 价格序列统一走腾讯（15:00 后即有 T 日收盘），成交额另走「中证官网日线 + 新浪当日快照」
    # 最近交易日（快照口径）先定下来：价格源要拿到这一天，拿不到就让位给下一个源
    mdate = market_date()
    # 2026-12-16：未收盘不写“收盘”页。12-15 11:59 的旧 schedule 曾把盘中快照
    # 写成收盘版并污染 vh/layer.hist；这里直接跳过，等 15:05 后那趟。
    if mdate and not after_close(mdate):
        print("未收盘（%s），本轮跳过，保留上一版；15:05 后再跑。" % mdate)
        return
    for k, (code, name) in IDX.items():
        data[k] = fetch_kline(code, 520, want=mdate)
    sh, hs, dv, al = data["sh"], data["hs300"], data["div"], data["all"]
    if not sh or not hs or not dv:
        raise SystemExit("核心指数取数失败，稍后重试")

    csh = [x["close"] for x in sh]
    c300 = [x["close"] for x in hs]
    cdiv = [x["close"] for x in dv]
    last = csh[-1]
    ma20, ma60, ma200, ma250 = ma(csh, 20), ma(csh, 60), ma(csh, 200), ma(csh, 250)

    # 沪深300 与中证红利按「日期」对齐：任何一条落到 T-1 时，比值/涨幅都不会错位一天
    hs_by_d = {x["d"]: x["close"] for x in hs}
    dv_by_d = {x["d"]: x["close"] for x in dv}
    cd = sorted(set(hs_by_d) & set(dv_by_d))

    # 成交额：中证官网日线当底稿（当晚才更新），再用当日快照补上「官网还没出的今天」。
    # 只用成交额（亿元），绝不把成交量混进来——混了会让量能分位/红利占比差好几个数量级。
    amts = {}
    for code in ("000300", "000922", "000985"):
        try:
            amts[code] = _cs_amt_map(code)
        except Exception as e:  # noqa
            print(f"[warn] {code} 成交额取数失败：{e}")
            amts[code] = {}
    if mdate and after_close(mdate):
        patched = set()
        # 东财快照一次给三条指数，数值与中证官网 tradingValue 一致（4411.08 亿对得上）
        try:
            for code, s in (em_snaps() or {}).items():
                if code in amts and s.get("amt") and (not amts[code] or mdate > max(amts[code])):
                    amts[code][mdate] = s["amt"]
                    patched.add(code)
        except Exception as e:  # noqa
            print(f"[warn] 东财快照失败：{e}")
        if "000300" not in patched:  # 新浪只有 000300 有效，兜底用
            try:
                s = sina_snaps([SNAP["000300"]]).get(SNAP["000300"]) or {}
                if s.get("amt") and (not amts["000300"] or mdate > max(amts["000300"])):
                    amts["000300"][mdate] = s["amt"]
                    patched.add("000300")
            except Exception as e:  # noqa
                print(f"[warn] 新浪快照失败：{e}")
        if patched:
            print(f"[info] 成交额补当日 {mdate}：{'、'.join(sorted(patched))}")
    amt_asof = max(amts["000300"]) if amts.get("000300") else None
    ams = [amts["000300"][d] for d in sorted(amts.get("000300") or {})]

    # 量能分位：20日均额 在过去一年 20日均额分布中的分位
    avg20 = [sum(ams[i - 19:i + 1]) / 20 for i in range(19, len(ams))]
    vol_pct = pctile(avg20[-250:] if len(avg20) >= 250 else avg20, avg20[-1]) if avg20 else None

    # 当日快照：涨跌、量比、离均线位置
    today = {}
    try:
        chg = (csh[-1] / csh[-2] - 1) * 100
        base = sum(ams[-21:-1]) / 20 if len(ams) > 21 else (ams[-1] if ams else 0)
        amt_ratio = (ams[-1] / base) if (ams and base) else None
        div_chg = (dv_by_d[cd[-1]] / dv_by_d[cd[-2]] - 1) * 100 if len(cd) > 1 else 0.0
        sig = "常态波动"
        if abs(chg) >= 2 and (amt_ratio or 0) >= 1.3:
            sig = "放量变盘" + ("（向上）" if chg > 0 else "（向下）")
        elif abs(chg) >= 2:
            sig = "单日异动（未放量）"
        today = {"chg": round(chg, 2),
                 "amt_ratio": round(amt_ratio, 2) if amt_ratio is not None else None,
                 "div_chg": round(div_chg, 2), "rel": round(div_chg - chg, 2),
                 "above20": round((last / ma20 - 1) * 100, 2),
                 "above60": round((last / ma60 - 1) * 100, 2),
                 "sig": sig}
    except Exception as e:  # noqa
        print(f"[warn] 当日快照失败: {e}")

    # 红利相对强弱：比值与其 60 日线（按日期对齐，不用位置对齐）
    rs = [dv_by_d[d] / hs_by_d[d] for d in cd] or [1.0]
    rs_ma20, rs_ma60 = ma(rs, 20), ma(rs, 60)
    rs_now = rs[-1]
    rs_5d = round((rs_now / rs[-6] - 1) * 100, 2) if len(rs) > 6 else None
    rs_20d = round((rs_now / rs[-21] - 1) * 100, 2) if len(rs) > 21 else None

    # 红利成交额占比（中证红利 / 中证全指，同一套成交额口径，按日期对齐）
    share = None
    share_5d = None
    share_asof = None
    try:
        a_dv = amts.get("000922") or {}
        a_al = amts.get("000985") or {}
        md = [d for d in sorted(a_dv) if a_al.get(d)]
        r = [a_dv[d] / a_al[d] for d in md]
        if r and r[-1] > 0:
            share = round(ma(r, 20) * 100, 2)
            share_5d = round((r[-1] / r[-6] - 1) * 100, 2) if len(r) > 6 else None
            share_asof = md[-1]
    except Exception as e:  # noqa
        print(f"[warn] 红利成交额占比失败: {e}")

    # 进攻侧：20 日超额收益排名（按日期对齐，某条指数滞后一天时也不会错位）
    hs_close = {x["d"]: x["close"] for x in hs}
    rows = []
    for secid, name in SECTORS:
        try:
            k = fetch_kline(secid, 120)
            if len(k) < 25:
                continue
            sc = {x["d"]: x["close"] for x in k}
            common = sorted(set(sc) & set(hs_close))
            if len(common) < 25:
                continue
            c = [sc[d] for d in common]
            b = [hs_close[d] for d in common]
            r5 = c[-1] / c[-6] - 1 if len(c) > 6 else 0
            b20 = b[-1] / b[-21] - 1 if len(b) > 21 else 0
            b5 = b[-1] / b[-6] - 1 if len(b) > 6 else 0
            r20 = c[-1] / c[-21] - 1 if len(c) > 21 else 0
            hi, lo = max(c[-60:]), min(c[-60:])
            rows.append({
                "name": name,
                "r20": round((r20 - b20) * 100, 2),
                "r5": round((r5 - b5) * 100, 2),
                "pos": round((c[-1] - lo) / (hi - lo) * 100) if len(c) >= 60 and hi > lo else None,
            })
        except Exception as e:  # noqa
            print(f"[warn] {name} 失败: {e}")
    rows.sort(key=lambda x: -(x["r20"]))

    # 判定
    below200 = last < ma200
    rs_up = rs_now > rs_ma60
    if below200 and rs_up:
        regime, tone = "防御档", "def"
    elif (not below200) and (not rs_up):
        regime, tone = "进攻档", "off"
    else:
        regime, tone = "中间态", "mix"
    bear = last < ma250

    # ---- 估值：中证全指 PE（含银行），2017 至今 ----
    val = {"pe": None}
    try:
        series = fetch_index_perf("000985")
    except Exception as e:  # noqa
        print(f"[warn] 估值数据失败: {e}")
        series = []
    if len(series) > 200:
        pe = [x[1] for x in series]
        mean = sum(pe) / len(pe)
        sd = (sum((x - mean) ** 2 for x in pe) / len(pe)) ** 0.5
        cur = pe[-1]
        weekly = series[::5]
        if weekly[-1][0] != series[-1][0]:
            weekly.append(series[-1])
        # 2026-12-22：图表只看近 1000 个交易日（200 个周点，约 4 年）；
        # 「2017 以来全样本」只用于均值/±1σ/分位，二者不要混。
        # 注意先在完整序列上 [::5] 抽点，再取尾部，不能先截 1000 天再抽
        # （那样每天新增一天会让抽样相位整体挪位）。
        val_win = weekly[-200:]
        val = {"pe": round(cur, 2), "mean": round(mean, 2),
               "hi": round(mean + sd, 2), "lo": round(mean - sd, 2),
               "pct": pctile(pe, cur), "start": series[0][0], "n": len(series),
               "asof": series[-1][0],
               "series": [round(x[1], 2) for x in val_win],
               "chart_start": val_win[0][0], "chart_points": len(val_win),
               "window": 1000,
               # 日频 PE，给环境层 ERP 折线用（每周只取 1 点的 series 画不了 120 日线）
               "pe_daily": [[x[0], round(x[1], 2)] for x in series[-160:]]}
    if not val.get("pe"):
        prev = (prev_payload().get("val") or {})
        if prev.get("pe"):
            val = prev
            print("[warn] 估值取数失败，沿用上次数据")
    for code, key in (("000300", "pe300"), ("000934", "pe_bank")):
        val[key] = None
        try:
            vv = fetch_index_perf(code)
            if vv:
                val[key] = round(vv[-1][1], 2)
        except Exception as e:  # noqa
            print(f"[warn] {code} 估值失败: {e}")

    # 四指数速览：主基准上证在前，沪深300最后对照
    idx4 = []
    for code, name, series in (("000001", "上证", sh),
                               ("399006", "创业板", None),
                               ("000688", "科创50", None),
                               ("000300", "沪深300", hs)):
        if series is None:
            try:
                series = fetch_kline(code, 520, want=mdate)
            except Exception as e:  # noqa
                print(f"[warn] {name} 取数失败: {e}")
                continue
        try:
            closes = [x["close"] for x in series]
            if len(closes) < 250 or closes[-2] <= 0:
                continue
            hi, lo = max(closes[-60:]), min(closes[-60:])
            idx4.append({
                "name": name, "code": code, "date": series[-1]["d"],
                "close": round(closes[-1], 2),
                "chg": round((closes[-1] / closes[-2] - 1) * 100, 2),
                "ma20": round(ma(closes, 20), 2),
                "ma60": round(ma(closes, 60), 2),
                "ma250": round(ma(closes, 250), 2),
                "above20": round((closes[-1] / ma(closes, 20) - 1) * 100, 2),
                "above60": round((closes[-1] / ma(closes, 60) - 1) * 100, 2),
                "above250": round((closes[-1] / ma(closes, 250) - 1) * 100, 2),
                "pos": round((closes[-1] - lo) / (hi - lo) * 100) if hi > lo else None,
            })
        except Exception as e:  # noqa
            print(f"[warn] {name} 四指数计算失败: {e}")

    used = sorted({v for v in SRC_LOG.values() if v and v != "失败"})
    payload = {
        "updated": datetime.now(TZ).strftime("%Y-%m-%d %H:%M"),
        "date": sh[-1]["d"],
        "market_date": mdate,
        "amt_asof": amt_asof,
        "px": round(last, 2),
        "hs300_px": round(hs[-1]["close"], 2),
        "indices": idx4,
        "ma20": round(ma20, 2), "ma60": round(ma60, 2),
        "ma200": round(ma200, 2), "ma250": round(ma250, 2),
        "above200": round((last / ma200 - 1) * 100, 2),
        "vol_pct": vol_pct,
        "rs": round(rs_now, 4), "rs_ma60": round(rs_ma60, 4),
        "rs_above": rs_now > rs_ma60,
        "rs_5d": rs_5d, "rs_20d": rs_20d,
        "share": share, "share_5d": share_5d, "share_asof": share_asof,
        "share_unit": "成交额",
        "regime": regime, "tone": tone, "bear": bear,
        "sectors": rows,
        "src_note": ("（价格源：" + "、".join(used) + "；成交额：中证官网＋东财/新浪快照）") if used else "",
        "rs_series": [round(x, 4) for x in rs[-120:]],
        "rs_ma_series": [round(x, 4) for x in [ma(rs[:i + 1], 60) or rs[i] for i in range(len(rs) - 120, len(rs))]],
        "dates": [x["d"][5:] for x in dv[-120:]],
        "val": val,
        "today": today,
    }
    os.makedirs("site", exist_ok=True)
    # 基差放最前面：它只依赖新浪期货 + 东财指数日线，不依赖 daily。
    # 放到 daily 之后跑，会在「全市场 5500 只快照」把东财/IP 配额用掉之后再打东财，容易被限流。
    if basis_block:
        try:
            payload["basis"] = basis_block.build()
        except Exception as e:  # noqa
            print(f"[warn] 期指基差取数失败: {e}")
            prev = dict(prev_payload().get("basis") or {})
            if prev.get("rows"):
                prev["stale"] = True
                prev["err"] = f"{type(e).__name__}: {e}"[:300]
                payload["basis"] = prev
                print("[warn] 期指基差沿用上次数据")
    daily_stale = False
    if daily_block:
        dd = None
        try:
            dd = daily_block.build(mdate)
        except Exception as e:  # noqa
            print(f"[warn] 每日体检取数失败: {e}")
        if dd and dd.get("ok"):
            payload["daily"] = dd
        else:
            prev = dict(prev_payload().get("daily") or {})
            if prev:
                prev["stale"] = True
                prev["err"] = (str((dd or {}).get("err") or "build 返回 ok=false"))[:200]
                payload["daily"] = prev
                daily_stale = True
                print("[warn] 每日体检取数失败，沿用上次")
            elif dd:
                payload["daily"] = dd
    if nine_block:
        if daily_stale:
            prev = dict(prev_payload().get("nine") or {})
            if prev.get("rows"):
                prev["stale"] = True
                prev["err"] = "daily 沿用上次"
                payload["nine"] = prev
                print("[warn] 九流派沿用上次（daily 未更新）")
        else:
            try:
                payload["nine"] = nine_block.build(payload)
            except Exception as e:  # noqa
                print(f"[warn] 九流派取数失败: {e}")
                prev = (prev_payload().get("nine") or {})
                if prev.get("rows"):
                    prev = dict(prev)
                    prev["stale"] = True
                    prev["err"] = f"{type(e).__name__}: {e}"[:200]
                    payload["nine"] = prev
                    print("[warn] 九流派沿用上次数据")
    try:
        payload["etf"] = etf_share_block(payload)
    except Exception as e:  # noqa
        print(f"[warn] ETF 份额取数失败: {e}")
        prev = dict(prev_payload().get("etf") or {})
        if prev.get("hist") and prev.get("broad"):
            prev["stale"] = True
            prev["err"] = f"{type(e).__name__}: {e}"[:200]
            payload["etf"] = prev
            print("[warn] ETF 份额沿用上次数据")
    # 三层放在最后：它要读 daily(pe/广度) + etf(b20) + basis(ann)，三个都得先跑完
    if layer_block:
        if daily_stale:
            prev = dict(prev_payload().get("layer") or {})
            if prev.get("env") or prev.get("struct"):
                prev["stale"] = True
                prev["err"] = "daily 沿用上次"
                payload["layer"] = prev
                print("[warn] 三层沿用上次（daily 未更新）")
        else:
            try:
                payload["layer"] = layer_block.build(payload)
                _L = payload["layer"]
                print(f"[info] 三层 环境={(_L.get('env') or {}).get('state')} "
                      f"结构={(_L.get('struct') or {}).get('verdict')} "
                      f"波动={(_L.get('vol') or {}).get('state')}")
            except Exception as e:  # noqa
                print(f"[warn] 三层取数失败: {e}")
                prev = dict(prev_payload().get("layer") or {})
                if prev.get("env") or prev.get("struct"):
                    prev["stale"] = True
                    prev["err"] = f"{type(e).__name__}: {e}"[:200]
                    payload["layer"] = prev
                    print("[warn] 三层沿用上次数据")
    # 2026-12-16：顶层生成时间放最后再写，避免页面顶端 18:46、各块 18:50 两个时间。
    payload["updated"] = datetime.now(TZ).strftime("%Y-%m-%d %H:%M")
    with open("site/data.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)

    html = render(payload)
    with open("site/index.html", "w", encoding="utf-8") as f:
        f.write(html)
    lag = "" if (not mdate or mdate == payload["date"]) else f" ⚠数据日期≠最近交易日({mdate})"
    print(f"DONE {payload['date']} {regime} px={payload['px']} rs_above={payload['rs_above']} "
          f"vol={vol_pct} amt_asof={amt_asof}{lag}")


def svg_path(vals, w=560, h=120):
    if not vals:
        return ""
    lo, hi = min(vals), max(vals)
    rng = (hi - lo) or 1
    step = w / max(len(vals) - 1, 1)
    pts = [(round(i * step, 1), round(h - (v - lo) / rng * (h - 8) - 4, 1)) for i, v in enumerate(vals)]
    d = "M" + " L".join(f"{x},{y}" for x, y in pts)
    return d


def top_cards(p):
    """顶部四卡：量能 / 红利相对强度 / 均线位置 / 估值——一屏看完所有结论"""
    t = p.get("today") or {}
    v = p.get("val") or {}
    vol = p.get("vol_pct")
    tone_vol = "dim" if vol is None else ("good" if vol >= 60 else "warn" if vol >= 35 else "bad")
    vol_txt = "—" if vol is None else f"{vol}%"
    ratio = t.get("amt_ratio")
    ratio_txt = f"今日量比 {ratio:.2f} 倍" if ratio is not None else "今日量比 —"
    rs5, rs20 = p.get("rs_5d"), p.get("rs_20d")
    rs_lbl = "↑ 上方" if p["rs_above"] else "↓ 下方"
    rs_cls = "good" if p["rs_above"] else "bad"
    rs_5 = f"{rs5:+.2f}%" if rs5 is not None else "—"
    rs_20 = f"{rs20:+.2f}%" if rs20 is not None else "—"
    pe, pct = v.get("pe"), v.get("pct")
    share = p.get("share")
    share_txt = f"{share}%" if share is not None else "—"
    s5 = p.get("share_5d")
    share_5d = f"{s5:+.1f}%" if s5 is not None else "—"
    if pe:
        pe_asof = f" · 截至 {v['asof']}" if v.get("asof") and v.get("asof") != p.get("date") else ""
        pe_txt = f"{pe} · {pct}%"
        pe_note = f"2017 至今分位 · 仅描述（仓位看环境层 ERP）{pe_asof}"
    else:
        pe_txt, pe_note = "—", "估值取数失败"
    share_note = ""
    if p.get("share_asof") and p.get("share_asof") != p.get("date"):
        share_note = f" · 截至 {p['share_asof']}"
    return f"""<div class="grid">
  <div class="card"><div class="k">红利相对强度（vs 60日线）</div><div class="v"><span class="{rs_cls}">{rs_lbl}</span><small>5日 {rs_5} · 20日 {rs_20}</small></div></div>
  <div class="card"><div class="k">红利{p["share_unit"]}占比（20日均）</div><div class="v" style="font-size:20px">{share_txt}<small>20日均 · 5日 {share_5d}{share_note}</small></div></div>
  <div class="card"><div class="k">中证全指 PE / 历史分位</div><div class="v" style="font-size:20px">{pe_txt}<small>{pe_note}</small></div></div>
</div>"""


def val_chart(v):
    """估值曲线：默认折叠，点开看"""
    if not v.get("pe"):
        return ""
    vals = v["series"]
    lo = min(min(vals), v["lo"])
    hi = max(max(vals), v["hi"])
    rng = (hi - lo) or 1
    W, H, PAD = 1000.0, 220.0, 26.0

    def yy(x):
        return round(H - PAD - (x - lo) / rng * (H - 2 * PAD), 1)

    step = W / max(len(vals) - 1, 1)
    d = "M" + " L".join(f"{round(i * step, 1)},{yy(x)}" for i, x in enumerate(vals))
    cur = v["pe"]
    return f"""<details><summary>市场估值曲线 · 中证全指市盈率（近 {v.get('window', 1000)} 交易日 · 2017 以来全样本阈值）</summary>
<div class="card" style="padding:14px 18px">
<svg viewBox="0 0 1000 220" preserveAspectRatio="none" role="img" aria-label="中证全指市盈率近1000交易日曲线，含均值与一倍标准差阈值" style="height:210px;width:100%">
<path d="{d}" fill="none" stroke="#58a6ff" stroke-width="1.6"/>
<line x1="0" y1="{yy(v['hi'])}" x2="1000" y2="{yy(v['hi'])}" stroke="#ff6b6b" stroke-width="1.2" stroke-dasharray="7 5"/>
<line x1="0" y1="{yy(v['mean'])}" x2="1000" y2="{yy(v['mean'])}" stroke="#f0b429" stroke-width="1.2" stroke-dasharray="7 5"/>
<line x1="0" y1="{yy(v['lo'])}" x2="1000" y2="{yy(v['lo'])}" stroke="#2fd47a" stroke-width="1.2" stroke-dasharray="7 5"/>
<circle cx="1000" cy="{yy(cur)}" r="4" fill="#58a6ff"/>
<text x="10" y="{yy(v['hi']) - 8}" fill="#ff6b6b" font-size="13">高估线 {v['hi']}</text>
<text x="10" y="{yy(v['mean']) + 18}" fill="#f0b429" font-size="13">均值 {v['mean']}</text>
<text x="10" y="{yy(v['lo']) + 20}" fill="#2fd47a" font-size="13">低估线 {v['lo']}</text>
<text x="4" y="214" fill="#8b949e" font-size="13">{v.get('chart_start', '')}</text>
<text x="996" y="214" text-anchor="end" fill="#8b949e" font-size="13">{v['asof']}</text>
</svg>
<div class="sub">蓝线=近 {v.get('window', 1000)} 交易日（每 5 个交易日取 1 点，共 {len(vals)} 点）中证全指市盈率（含银行，官方口径）· 红/黄/绿虚线=2017 年以来全样本（{v['n']} 个交易日）均值+1σ {v['hi']} / 均值 {v['mean']} / −1σ {v['lo']}；{v['pct']}% 历史分位也按全样本，不随窗口缩短 · 沪深300 {v.get('pe300') or '-'} · 中证金融 {v.get('pe_bank') or '-'}</div>
</div></details>"""


# ---------- 资金三态 / 宽度证伪 / ETF 份额（2026-12-09 增补） ----------
# 设计原则：只做「裁决提示」，不参与 12 项打分，也不合成新分数。
ETF_BROAD = [("1.510300", "沪深300ETF"), ("1.510050", "上证50ETF"), ("1.588000", "科创50ETF"),
             ("0.159915", "创业板ETF"), ("1.510500", "中证500ETF")]
ETF_SECTOR = [("1.512480", "半导体ETF"), ("1.512660", "军工ETF"), ("1.512880", "证券ETF"),
              ("1.512170", "医疗ETF"), ("1.515030", "新能车ETF")]


def _etf_rows_map(rows):
    got = {}
    for x in rows or []:
        try:
            code, px, mc = str(x.get("f12")), float(x.get("f2")), float(x.get("f20"))
        except (TypeError, ValueError):
            continue
        if px > 0 and mc > 0:
            got[code] = mc / px / 1e8
    return got


_ETF_UT = "fa5fd1943c7b386f172d6893dbfba10b"
_ETF_PROBE = {}


def _etf_secid(code):
    return ("1." if code[0] in "56" else "0.") + code


def _em_etf_shares():
    """东财三路取数，谁通用谁：ulist 一把抓 → 逐只 stock/get → 翻全市场列表。

    份额 ≈ 总市值 ÷ 价格，误差 <1%（价格≈净值）。份额是"份额"不是成交额：
    宽基份额增=申购（国家队/机构常用），行业份额增=追涨。
    记录每路匹配数到 payload["etf"]["probe"]，出问题时不用翻 Actions 日志。
    """
    hosts = ("push2.eastmoney.com", "82.push2.eastmoney.com", "push2delay.eastmoney.com")
    want = [c for c, _ in ETF_BROAD + ETF_SECTOR]
    probe = {"ulist": 0, "stock": 0, "clist": 0}
    got = {}

    def pull(url):
        req = urllib.request.Request(url, headers=dict(HDR, Referer="https://quote.eastmoney.com/"))
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read().decode("utf-8", "ignore"))

    # 1) 一次拿 10 只
    secids = ",".join(_etf_secid(c) for c in want)
    for h in hosts:
        try:
            j = pull("https://%s/api/qt/ulist.np/get?ut=%s&secids=%s"
                     "&fields=f2,f12,f14,f20&fltt=2&invt=2" % (h, _ETF_UT, secids))
            got.update(_etf_rows_map((j.get("data") or {}).get("diff") or []))
        except Exception:  # noqa
            pass
        probe["ulist"] = len(got)
        if len(got) >= len(want):
            _ETF_PROBE.clear(); _ETF_PROBE.update(probe)
            return got

    # 2) 逐只补缺
    for c in want:
        if c in got:
            continue
        for h in hosts[:2]:
            try:
                j = pull("https://%s/api/qt/stock/get?ut=%s&secid=%s"
                         "&fields=f2,f12,f14,f20&fltt=2&invt=2" % (h, _ETF_UT, _etf_secid(c)))
                m = _etf_rows_map([j.get("data") or {}])
                if m:
                    got.update(m)
                    break
            except Exception:  # noqa
                pass
            time.sleep(0.15)
    probe["stock"] = len(got)
    if len(got) >= len(want):
        _ETF_PROBE.clear(); _ETF_PROBE.update(probe)
        return got

    # 3) 翻列表兜底：按总市值从大到小排，目标 10 只都是大 ETF，前几页必中
    #    （按代码升序翻页到 300 条就被截断，永远到不了 51/58 开头的代码）
    tmpl = ("https://%s/api/qt/clist/get?po=1&np=1&fltt=2&invt=2&fid=f20"
            "&fs=b:MK0021&fields=f2,f12,f14,f20&pz=200&pn=%d")
    for h in hosts:
        try:
            j = pull(tmpl % (h, 1))
        except Exception:  # noqa
            j = None
        if not (j and (j.get("data") or {}).get("diff")):
            continue
        got.update(_etf_rows_map((j.get("data") or {}).get("diff") or []))
        for pn in range(2, 6):
            if all(c in got for c in want):
                break
            try:
                jj = pull(tmpl % (h, pn))
            except Exception:  # noqa
                continue
            diff = (jj.get("data") or {}).get("diff") or []
            if not diff:
                break
            got.update(_etf_rows_map(diff))
            time.sleep(0.2)
        if len(got) >= 8:
            break
    probe["clist"] = len(got)
    _ETF_PROBE.clear(); _ETF_PROBE.update(probe)
    return got


def _sina_etf_shares():
    """新浪 ETF 全表 → 份额 = nmc（流通市值，万元）÷ 价格。

    2026-12-12 起改用新浪：东财 push2 的 ulist/stock/clist 三路在云端也是全 0
    （Actions 里 probe 全是 0），而新浪 Market_Center 的 etf_hq_fund 节点本地和
    云端都能拿到 nmc（万元）与 trade。口径不变：份额是「份额」不是成交额。

    2026-12-27：不能用 mktcap。ETF 行的 mktcap 与 nmc 差很多；nmc/价 才和
    turnoverratio×volume、东财 f84 对得上（510300：mktcap→241.2 亿份，
    nmc→678.0 亿份，成交量÷换手率→678.0 亿份）。用错字段会把宽基份额低估 59%。
    """
    got = {}
    tmpl = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
            "Market_Center.getHQNodeData?page=%d&num=100&sort=symbol&asc=1&node=etf_hq_fund")
    for page in range(1, 21):
        rows = None
        for _attempt in range(3):
            try:
                req = urllib.request.Request(tmpl % page, headers=dict(HDR, Referer="https://finance.sina.com.cn/"))
                with urllib.request.urlopen(req, timeout=20) as r:
                    rows = json.loads(r.read().decode("gbk", "ignore"))
                break
            except Exception as e:  # noqa
                print(f"[warn] 新浪 ETF 第 {page} 页第 {_attempt + 1} 次失败: {e}")
                time.sleep(1.2)
        if rows is None:
            continue          # 单页失败不 break：后面的页仍有效，缺的码由调用方校验
        if not rows:
            break
        for x in rows or []:
            try:
                code = str(x.get("code") or "")
                px = float(x.get("trade") or 0)
                mc = float(x.get("nmc") or 0)      # 流通市值（万元），= 总份额 × 价格
            except (TypeError, ValueError):
                continue
            if code and px > 0 and mc > 0:
                got[code] = mc / 1e4 / px          # 亿元 ÷ 元 = 亿份
    _ETF_PROBE.clear()
    _ETF_PROBE.update({"sina": len(got)})
    return got


def etf_share_block(payload):
    """宽基/行业 ETF 份额 + 自建 20 日变化（云端每天跑，历史自然攒出来，不从外部回补）。"""
    prev = (prev_payload().get("etf") or {})
    # 换源（2026-12-12 东财→新浪）后旧 hist 的单位/匹配口径不一样，必须清空重攒，
    # 否则 20 日变化会拿「新浪全量」比「东财残缺值」，出个假数字。
    SRC = "sina_nmc"   # 2026-12-27 修复：字段从 mktcap 换到 nmc，旧 hist 必须作废重攒
    hist = [] if (prev.get("src") != SRC) else [
        h for h in (prev.get("hist") or [])
        if isinstance(h, dict) and h.get("d") and (h.get("b") or 0) > 0][-60:]
    sh = _sina_etf_shares()
    if len(sh) < 8:
        print(f"[warn] 新浪 ETF 份额不足（{len(sh)} 只），回退东财 push2")
        sh = _em_etf_shares()
    missing = [n for s, n in ETF_BROAD + ETF_SECTOR if s.split(".")[1] not in sh]
    if missing:
        # 缺一只就整块不算：宁可沿用上次，也不把「少一只的合计」写进 hist，
        # 否则 20 日变化会拿残缺合计比完整合计算，那是假信号。
        raise RuntimeError(f"ETF 份额缺 {len(missing)} 只（{','.join(missing[:4])}）probe={_ETF_PROBE}")
    if len(sh) < 8:
        raise RuntimeError(f"ETF 份额只取到 {len(sh)} 只 probe={_ETF_PROBE}")

    def total(pairs):
        vals, miss = [], []
        for secid, name in pairs:
            code = secid.split(".")[1]
            if code in sh:
                vals.append(sh[code])
            else:
                miss.append(name)
        return sum(vals), miss

    broad, mb = total(ETF_BROAD)
    sector, ms = total(ETF_SECTOR)
    print(f"[info] ETF 份额匹配 {len(sh)} 只 · 宽基 {broad:.0f} 亿份 · 行业 {sector:.0f} 亿份")
    d = payload["date"]
    row = {"d": d, "b": round(broad, 1), "s": round(sector, 1)}
    # 2026-12-16：同一天重跑覆盖当天行，避免 11:59 盘中值留在 etf.hist。
    if hist and hist[-1]["d"] == d:
        hist[-1] = row
    else:
        hist.append(row)
    hist = hist[-60:]

    def chg(key, n):
        if len(hist) <= n or not hist[-1 - n].get(key):
            return None
        return round((hist[-1][key] / hist[-1 - n][key] - 1) * 100, 2)

    return {"asof": d, "src": SRC, "broad": round(broad, 1), "sector": round(sector, 1),
            "b5": chg("b", 5), "b20": chg("b", 20), "s5": chg("s", 5), "s20": chg("s", 20),
            "n": len(hist), "miss": mb + ms, "hist": hist, "probe": dict(_ETF_PROBE)}


def etf_chart(e):
    """ETF 份额线图：要到第 21 个交易日（b20 能算）才出，窗口用 hist 的 60 日。"""
    hist = e.get("hist") or []
    if e.get("b20") is None or len(hist) < 21:
        return ""
    pb, ps = [], []
    for h in hist:
        try:
            d = str(h["d"])
            pb.append((d, float(h["b"])))
            ps.append((d, float(h["s"])))
        except Exception:
            continue
    if len(pb) < 21:
        return ""
    try:
        svgb = chart_svg.line_chart(pb, unit=" 亿份", aria="宽基 ETF 份额近 60 个交易日折线")
        svgs = chart_svg.line_chart(ps, unit=" 亿份", aria="行业 ETF 份额近 60 个交易日折线")
    except Exception:
        return ""
    return (
        '<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));'
        'gap:14px;margin-top:10px">'
        '<div><div class="k">宽基 ETF 份额（5 只合计 · 亿份）</div>' + svgb + '</div>'
        '<div><div class="k">行业 ETF 份额（5 只合计 · 亿份）</div>' + svgs + '</div>'
        '</div>'
        '<div class="sub">近 60 个交易日 · 判定阈值：宽基 20 日变化 ≥ +3% 或 ≤ −3%，'
        '行业 ≥ +10%（只作提示、不参与打分）。线条跳变先看是不是份额拆分。</div>'
    )


def fund_strip(p):
    """资金三态：量 / 流 / 对冲。前两个投票，对冲只报状态——它是拥挤度，不是方向。"""
    t = p.get("today") or {}
    vol, ratio = p.get("vol_pct"), t.get("amt_ratio")
    n9 = p.get("nine") or {}
    # 九流派沿用旧值时，主力资金也是旧值——宁可显示"—"，不拿隔夜数据当今天
    flow = n9.get("src_flow") if (not n9.get("date") or n9.get("date") == p.get("date")) else None
    bb = p.get("basis") or {}
    rows = bb.get("rows") or []
    ifr = next((x for x in rows if x.get("prod") == "IF"), (rows[0] if rows else {}))

    v_vote = None if vol is None else (1 if vol >= 50 else (-1 if vol <= 35 else 0))
    f_vote = None if flow is None else (1 if flow > 0 else (-1 if flow < 0 else 0))
    v_cls = "up" if v_vote == 1 else ("dn" if v_vote == -1 else "dim2")
    f_cls = "up" if f_vote == 1 else ("dn" if f_vote == -1 else "dim2")
    if v_vote and f_vote and v_vote == f_vote:
        tag, tcls = "两票同向", "dim"
    elif v_vote and f_vote:
        tag, tcls = "分歧", "warn"
    else:
        tag, tcls = "一票未定", "dim"

    v_sub = "沪深300 20日均额分位" + (f" · 量比 {ratio:.2f}" if ratio is not None else "")
    if p.get("amt_asof") and p.get("date") and p["amt_asof"] != p["date"]:
        v_sub += f" · 成交额截至 {p['amt_asof']}"
    f_sub = "东财口径主力净流入" if flow is not None else "主力取数失败（缺一票）"
    ann, pctl, win = ifr.get("ann"), ifr.get("pct"), bb.get("window")
    if ann is None:
        d_val, d_sub = "—", "基差未取到"
    else:
        d_val = f"{ann:+.1f}%"
        d_sub = (f"IF 年化 · {win or 250} 日年化分位 {pctl}%（只报状态）"
                 if pctl is not None else f"IF 年化 · {win or 250} 日窗口")
    return f"""<div class="fund">
<div class="fund-h"><b>资金三态</b><span class="badge {tcls}">{tag}</span>
<span class="dim2">量 / 流 投票，对冲只报状态 · 不参与打分</span></div>
<div class="fund-r">
<div><div class="k">量</div><div class="v {v_cls}">{'—' if vol is None else str(vol) + '%'}</div><div class="sub">{v_sub}</div></div>
<div><div class="k">流</div><div class="v {f_cls}">{'—' if flow is None else f'{flow:+.0f} 亿'}</div><div class="sub">{f_sub}</div></div>
<div><div class="k">对冲</div><div class="v dim2">{d_val}</div><div class="sub">{d_sub}</div></div>
</div></div>"""


def breadth_flag(p):
    """宽度证伪：指数和「多数票」往两个方向走时才提示，单日噪声大，只作提示不作信号。"""
    d = p.get("daily") or {}
    ur = d.get("breadth")          # 含平盘，和波动层/每日体检同一个“在涨%”
    m20 = (d.get("ma20") or {}).get("pct")
    px, ma = p.get("px"), p.get("ma20")
    if px is None or ma is None or ur is None:
        return ""
    if px > ma and (ur < 40 or (m20 is not None and m20 < 40)):
        w = f"、均线宽度 {m20:.0f}%" if m20 is not None else ""
        return f'<span class="badge warn" title="单日噪声大，只作提示">假涨：广度 {ur:.0f}%{w}</span>'
    if px <= ma and ur > 60:
        return f'<span class="badge warn" title="单日噪声大，只作提示">跌不动：广度 {ur:.0f}%</span>'
    return ""


def etf_details(p):
    e = p.get("etf") or {}
    if not e.get("asof"):
        return ""
    b20, s20 = e.get("b20"), e.get("s20")
    pos = None
    for s in p.get("sectors") or []:
        if s.get("name") == "沪深300":
            pos = s.get("pos")
    if b20 is None:
        head = f"宽基 {e['broad']:.0f} 亿份 · 建库中 {e.get('n', 1)}/21 日"
        verdict = "份额变化需要 20 个交易日才有意义，先只看总量。"
    else:
        head = f"宽基 20 日 {b20:+.1f}% · 行业 20 日 {'—' if s20 is None else f'{s20:+.1f}%'}"
        if b20 >= 3 and p.get("px") is not None and p.get("ma250") and p["px"] < p["ma250"]:
            verdict = "宽基份额低位放量申购：常见于机构/国家队托底，方向偏反向（利多），但不保证立刻见底。"
        elif b20 <= -3:
            verdict = "宽基净赎回：托底资金在撤，比指数本身更值得警惕。"
        elif s20 is not None and s20 >= 10:
            extra = f"，且指数 60 日位置已 {pos:.0f}%" if pos is not None else ""
            verdict = f"行业份额放量：追涨结构，警惕见顶{extra}。"
        else:
            verdict = "无显著异动。"
    miss = ("　未取到：" + "、".join(e["miss"])) if e.get("miss") else ""
    stale = (f'　⚠ 沿用 {e.get("asof")} 旧值（{e.get("err", "取数失败")}）' if e.get("stale") else "")
    try:
        etf_chart_html = etf_chart(e)
    except Exception:
        etf_chart_html = ""
    return f"""<details><summary>ETF 份额 · {head}</summary>
<div class="card" style="padding:14px 18px">
<div class="chk"><div class="row"><div class="l">宽基合计（510300/510050/588000/159915/510500）</div>
<div class="r">{e['broad']:.0f} 亿份<div class="n">5 日 {'—' if e.get('b5') is None else f"{e['b5']:+.1f}%"} · 20 日 {'—' if b20 is None else f'{b20:+.1f}%'}</div></div></div>
<div class="row"><div class="l">行业合计（512480/512660/512880/512170/515030）</div>
<div class="r">{e['sector']:.0f} 亿份<div class="n">5 日 {'—' if e.get('s5') is None else f"{e['s5']:+.1f}%"} · 20 日 {'—' if s20 is None else f'{s20:+.1f}%'}</div></div></div>
</div>
{etf_chart_html}
<div class="sub">{verdict}{miss}{stale}</div>
<div class="sub">口径：份额 = 新浪 nmc（流通市值）÷ 价格，误差 &lt;1%；分红/份额拆分会造成跳变。历史由本页每天运行累积，不从外部回补。</div>
</div></details>"""


def render(p):
    tone = p["tone"]
    lam = {"def": "#2fd47a", "off": "#ff6b6b", "mix": "#f0b429"}[tone]
    label = {"def": "红利 / 防御占优", "off": "进攻板块占优", "mix": "方向不明 · 降仓观望"}[tone]
    rs_d = svg_path(p["rs_series"])
    cards_html = top_cards(p)
    vchart = val_chart(p.get("val") or {})
    try:
        daily_html = daily_block.html(p.get("daily") or {}) if daily_block else ""
    except Exception:
        daily_html = ""
    try:
        nine_html = nine_block.html(p.get("nine") or {}) if nine_block else ""
    except Exception:
        nine_html = ""
    try:
        layer_html = layer_block.html(p.get("layer") or {}, p) if layer_block else ""
    except Exception:
        layer_html = ""
    ll = p.get("layer") or {}
    if ll.get("stale"):
        layer_html = ('<div class="alert">⚠ 三层读数沿用上次（'
                      + str(ll.get("err") or "今天没取到") + '）——环境/结构/波动三个格子是旧值。</div>'
                      + layer_html)
    # 数据日期 ≠ 最近交易日 → 页首红条。宁可刺眼，也别让人拿着昨天的结论做今天的决定。
    md = p.get("market_date") or ""
    lag_html = ""
    if md and md != p.get("date"):
        lag_html = (f'<div class="alert">⚠ 本页主数据是 <b>{p.get("date")}</b>，最近交易日 <b>{md}</b> 已有收盘'
                    f'——结论是按旧日期算的，今天别照着做。</div>')
    # 成交额链（中证官网底稿 + 东财/新浪快照）停在旧日期时，量能分位/量比会悄悄用旧值。
    amt_alert = ""
    if p.get("amt_asof") and p.get("date") and p["amt_asof"] != p["date"]:
        amt_alert = (f'<div class="alert">⚠ 成交额停在 <b>{p["amt_asof"]}</b>（本页主数据 {p["date"]}）'
                     f'——量能分位 / 量比 / 红利成交额占比可能还是旧值。</div>')
    # 基差块沿用旧值时也要刺眼：贴水/升水是可交易读数，悄悄停在上一周会把人骗反
    basis_html = basis_block.html(p.get("basis") or {}) if basis_block else ""
    bb = p.get("basis") or {}
    if bb.get("rows") and bb.get("asof") and p.get("date") and bb["asof"] != p["date"]:
        why = bb.get("err") or "云端没取到当天数据"
        basis_html = (f'<div class="alert">⚠ 期指基差停在 <b>{bb["asof"]}</b>（本页主数据 {p["date"]}）'
                      f'——下面这张卡片是旧值，当天的贴水/升水没算出来。原因：{why}</div>'
                      + basis_html)
    # 逐块 stale：daily / nine 各自带日期，沿用旧值时要标出来是谁旧了（不只基差）
    dd = p.get("daily") or {}
    if dd.get("date") and p.get("date") and dd["date"] != p["date"]:
        daily_html = (f'<div class="alert">⚠ 每日体检停在 <b>{dd["date"]}</b>（本页主数据 {p["date"]}）'
                      f'——涨停/成交额/涨家占比是旧值。</div>' + daily_html)
    nn = p.get("nine") or {}
    if nn.get("date") and p.get("date") and nn["date"] != p["date"]:
        nine_html = (f'<div class="alert">⚠ 九流派停在 <b>{nn["date"]}</b>（本页主数据 {p["date"]}）'
                     f'——下面这张表是旧值，别当今天用。</div>' + nine_html)
    lag_note = ""
    ma_d = svg_path(p["rs_ma_series"])
    lo = min(p["rs_series"]); hi = max(p["rs_series"])
    sec_html = ""
    for i, s in enumerate([x for x in p["sectors"] if x["name"] != "沪深300"][:8], 1):
        cls = "up" if s["r20"] > 0 else "dn"
        sec_html += (
            f'<tr><td class="rk">{i}</td><td>{s["name"]}</td>'
            f'<td class="{cls}">{s["r20"]:+.2f}%</td>'
            f'<td class="{"up" if s["r5"]>0 else "dn"}">{s["r5"]:+.2f}%</td>'
            f'<td class="dim">{s["pos"] if s["pos"] is not None else "-"}%</td></tr>'
        )
    idx_html = ""
    idx_m_html = ""
    for x in p.get("indices") or []:
        def _cls(v):
            return "up" if v > 0 else ("dn" if v < 0 else "dim")
        idx_html += (
            f'<tr><td>{x["name"]}</td>'
            f'<td>{x["close"]:.2f}</td>'
            f'<td class="{_cls(x["chg"])}">{x["chg"]:+.2f}%</td>'
            f'<td>{x["ma20"]:.2f} <span class="{_cls(x["above20"])}">{x["above20"]:+.2f}%</span></td>'
            f'<td>{x["ma60"]:.2f} <span class="{_cls(x["above60"])}">{x["above60"]:+.2f}%</span></td>'
            f'<td>{x["ma250"]:.2f} <span class="{_cls(x["above250"])}">{x["above250"]:+.2f}%</span></td>'
            f'<td class="dim">{x["pos"] if x["pos"] is not None else "-"}%</td></tr>'
        )
        # 手机专用卡片：7 列表在 390px 只能靠横滑，60日位置会被挤出屏幕。
        idx_m_html += (
            f'<div class="idxm"><div class="ixm-h"><b>{x["name"]}</b><span>{x["close"]:.2f}</span>'
            f'<span class="{_cls(x["chg"])}">{x["chg"]:+.2f}%</span></div>'
            f'<div class="ixm-r">20日 {x["ma20"]:.2f} <span class="{_cls(x["above20"])}">{x["above20"]:+.2f}%</span>'
            f' · 60日 {x["ma60"]:.2f} <span class="{_cls(x["above60"])}">{x["above60"]:+.2f}%</span></div>'
            f'<div class="ixm-r">250日 {x["ma250"]:.2f} <span class="{_cls(x["above250"])}">{x["above250"]:+.2f}%</span>'
            f' · 60日位置 {x["pos"] if x["pos"] is not None else "-"}%</div></div>'
        )
    idx_html = (
        '<h2>四指数 · 上证为基准（沪深300 最后对照）</h2>'
        '<div class="card idxwrap" style="overflow-x:auto"><table><tr><th>指数</th><th>收盘</th><th>当日</th>'
        '<th>20日线</th><th>60日线</th><th>250日线</th><th>60日位置</th></tr>'
        + idx_html + '</table></div>'
        + ('<div class="idxm-grid">' + idx_m_html + '</div>' if idx_m_html else '')
    ) if idx_html else ""
    if p["bear"]:
        pos20 = "已站上" if p["px"] >= p["ma20"] else "未站上"
        pos60 = "已站上" if p["px"] >= p["ma60"] else "未站上"
        first = "第一档 10% 条件满足" if pos20 == "已站上" else "第一档 10% 未满足"
        second = "第二档 10% 条件满足" if pos60 == "已站上" else "第二档 10% 未满足"
        bear_box = (
            f'<div class="alert">上证指数在年线（250日 {p["ma250"]:.2f}）下方。'
            f'按空仓纪律：总仓上限 30%（每档 10%）。'
            f'上证 {p["px"]:.2f}；20日线 {p["ma20"]:.2f}（{pos20}，{first}），'
            f'60日线 {p["ma60"]:.2f}（{pos60}，{second}）。不接「低位共振」信号。</div>'
        )
    else:
        bear_box = ""
    share_txt = f'{p["share"]}%' + (f'（5日 {p["share_5d"]:+.1f}%）' if p["share_5d"] is not None else "") if p["share"] is not None else "—"
    # 折叠区：九流派 / 主线排名 / 基差 三块默认收起，第一屏只留「档位 + 资金三态 + 每日体检」
    n9 = p.get("nine") or {}
    rows9 = n9.get("rows") or []
    if rows9:
        bull = sum(1 for r in rows9 if r.get("stance") == "bull")
        bear = sum(1 for r in rows9 if r.get("stance") == "bear")
        neu = len(rows9) - bull - bear
        nine_sum = f"多 {bull} · 空 {bear} · 观望 {neu}"
    else:
        nine_sum = "点开看"
    if nine_html:
        nine_fold = f'<details class="fold"><summary>九流派速扫 · {nine_sum}</summary>{nine_html}</details>'
    else:
        nine_fold = ""
    bb0 = ((p.get("basis") or {}).get("rows") or [{}])[0]
    basis_sum = f'IF {bb0.get("ann"):+.1f}%（年化）' if bb0.get("ann") is not None else "明细"
    basis_fold = (f'<details class="fold"><summary>期指基差 · {basis_sum}</summary>{basis_html}</details>'
                  if basis_html else "")
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="icon" href="data:,">
<title>资金温度计 {p['date']}</title>
<style>
*{{box-sizing:border-box}}
body{{margin:0;background:#0d1117;color:#e6edf3;font:15px/1.6 -apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}}
.wrap{{max-width:1080px;margin:0 auto;padding:24px 20px 60px}}
h1{{font-size:18px;font-weight:600;margin:0 0 4px}}
.sub{{color:#8b949e;font-size:12px}}
.hero{{margin:20px 0;background:#161b22;border:1px solid #30363d;border-left:6px solid {lam};border-radius:10px;padding:20px 22px}}
.regime{{font-size:30px;font-weight:700;color:{lam};letter-spacing:1px}}
.verdict{{color:#c9d1d9;margin-top:6px;font-size:14px}}
.alert{{margin:14px 0;background:#2d1b1b;border:1px solid #6e2b2b;border-radius:8px;padding:12px 16px;color:#ffb4b4;font-size:14px}}
.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:12px;margin:18px 0}}
.card{{background:#161b22;border:1px solid #30363d;border-radius:10px;padding:14px 16px}}
/* 资金三态：三格一行，量/流投票，对冲只报状态 */
.fund{{margin:18px 0;background:#161b22;border:1px solid #30363d;border-radius:10px;padding:14px 18px}}
.fund-h{{display:flex;align-items:center;gap:10px;flex-wrap:wrap;font-size:13px}}
.fund-h b{{font-size:14px;color:#e6edf3}}
.fund-r{{display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin-top:10px}}
.fund-r .v{{font-size:24px}}
.dim2{{color:#8b949e}}
.fold summary{{color:#8b949e;font-size:13px}}
.k{{color:#8b949e;font-size:12px}}
.v{{font-size:22px;font-weight:600;margin-top:4px}}
.v small{{display:block;font-size:12px;color:#8b949e;font-weight:400;margin-top:6px}}
/* 配色口径（A 股）：红=涨/强/热/贵，绿=跌/弱/冷/便宜，黄=中性/注意。
   红绿只表达「强弱」一个维度，不再兼任「好/坏」。 */
.good{{color:#ff6b6b}} .bad{{color:#2fd47a}} .warn{{color:#f0b429}}
table{{width:100%;border-collapse:collapse;margin-top:6px;font-size:14px}}
th{{text-align:left;color:#8b949e;font-weight:500;font-size:12px;padding:8px 6px;border-bottom:1px solid #30363d}}
td{{padding:8px 6px;border-bottom:1px solid #21262d}}
.rk{{color:#8b949e;width:28px}} .up{{color:#ff6b6b}} .dn{{color:#2fd47a}} .dim{{color:#8b949e}}
svg{{width:100%;height:130px;margin-top:8px}}
.foot{{color:#8b949e;font-size:12px;margin-top:28px}}
details{{margin:10px 0;background:#161b22;border:1px solid #30363d;border-radius:10px;padding:10px 16px}}
summary{{cursor:pointer;color:#8b949e;font-size:13px}}
details[open] summary{{margin-bottom:8px}}
h2{{font-size:14px;color:#8b949e;font-weight:500;margin:26px 0 8px}}
.chk{{margin:14px 0 18px;background:#161b22;border:1px solid #30363d;border-radius:10px;padding:14px 16px}}
.chk-top{{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:6px}}
.chk-act{{font-size:14px;font-weight:600;color:#e6edf3}}
.badge{{display:inline-block;padding:2px 9px;border-radius:999px;font-size:12px;border:1px solid currentColor}}
.chk .row{{display:flex;justify-content:space-between;gap:14px;padding:10px 0;border-bottom:1px solid #21262d}}
.chk .row:last-child{{border-bottom:0}}
.chk .l{{color:#8b949e;font-size:13px;flex:1 1 40%}}
.chk .r{{font-size:14px;font-weight:600;text-align:right;flex:1 1 55%;color:#e6edf3}}
.chk .r .n{{font-size:12px;color:#8b949e;font-weight:400;margin-top:3px}}
.chk-foot{{color:#8b949e;font-size:12px;margin-top:8px;line-height:1.5}}
.nine-wrap{{padding:6px 14px}}
.nine{{font-size:13px}}
.nine th:nth-child(1){{width:112px}}
.nine th:nth-child(3){{width:138px}}
.nine td{{vertical-align:top}}
.nine-id{{display:inline-block;width:18px;height:18px;line-height:18px;text-align:center;border-radius:4px;background:#21262d;color:#8b949e;font-size:11px;margin-right:6px}}
.nine-dot{{display:inline-block;width:7px;height:7px;border-radius:50%;margin-right:6px;vertical-align:middle}}
.nine-dot.good{{background:#ff6b6b}}.nine-dot.bad{{background:#2fd47a}}.nine-dot.warn{{background:#f0b429}}
.nine-gates{{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin:10px 0}}
.nine-gates>div{{background:#161b22;border:1px solid #30363d;border-radius:8px;padding:8px 12px;font-size:12px;color:#c9d1d9;line-height:1.5}}
.nine-gates b{{display:block;color:#8b949e;font-weight:500;font-size:11px;margin-bottom:2px}}
.nine-a .badge{{font-size:12px;white-space:nowrap}}
.nine-note{{color:#8b949e;font-size:11px;margin-top:4px;line-height:1.45}}
.nine-sum{{margin:8px 0 10px;color:#c9d1d9;font-size:13px;display:flex;gap:10px;flex-wrap:wrap}}
.nine-sum span{{color:#8b949e}}
@media(max-width:680px){{.nine thead{{display:none}}.nine tr{{display:block;border-bottom:1px solid #21262d;padding:10px 0}}.nine td{{display:block;border:0;padding:3px 0}}.nine td:nth-child(3){{margin-top:4px}}.nine-gates{{grid-template-columns:1fr}}}}
@media(max-width:480px){{.chk .row{{flex-direction:column;gap:2px}}.chk .r{{text-align:left}}}}
.idxm-grid{{display:none}}
.swipe{{display:none}}
@media(max-width:680px){{
  .idxwrap{{display:none}}
  .idxm-grid{{display:grid;gap:8px}}
  .swipe{{display:block;color:#8b949e;font-size:12px;margin:0 0 4px}}
  .idxm{{background:#161b22;border:1px solid #30363d;border-radius:10px;padding:10px 14px;font-size:13px}}
  .ixm-h{{display:flex;gap:8px;align-items:baseline;font-size:15px}}
  .ixm-h b{{margin-right:auto}}
  .ixm-r{{color:#c9d1d9;font-size:12px;line-height:1.7}}
  .detail{{overflow-x:auto}}
  .detail table{{min-width:640px}}
}}
</style></head><body><div class="wrap">
<h1>资金温度计 · 量价版的行情判定</h1>
<div class="sub">数据截至 {p['date']} 收盘 · 最近交易日 {md or '—'} {'✓' if md == p.get('date') else '⚠'} {lag_note}· 生成于 {p['updated']} · 仅供自己复盘，不构成投资建议</div>
    {lag_html}
    {amt_alert}
    <div class="hero">
  <div class="regime">{p['regime']} · {label}</div>
  <div class="verdict">上证 {p['px']}（{p['above200']:+.1f}% vs 200日线）· 红利/300 比值{'站上' if p['rs_above'] else '跌破'} 60日线 {breadth_flag(p)}</div>
</div>
{idx_html}
{layer_html}
{fund_strip(p)}
    {daily_html}{bear_box}
{cards_html}
{etf_details(p)}
{nine_fold}
<details class="fold"><summary>主线候选排名（20 日相对沪深300超额 · 前 8）</summary>
<div class="card">
<table><tr><th>#</th><th>板块</th><th>20日超额</th><th>5日超额</th><th>60日位置</th></tr>{sec_html}</table>
</div></details>
<details><summary>红利 / 沪深300 相对强弱曲线（近 120 交易日 · 蓝=比值 灰=60日线）</summary>
<div class="card" style="padding:12px 16px">
<svg viewBox="0 0 560 120" preserveAspectRatio="none" role="img" aria-label="红利与沪深300相对强弱比值曲线，近120交易日">
<path d="{ma_d}" fill="none" stroke="#6e7681" stroke-width="1.2" stroke-dasharray="4 3"/>
<path d="{rs_d}" fill="none" stroke="#58a6ff" stroke-width="1.8"/>
</svg>
<div class="sub">区间 {lo:.4f} ~ {hi:.4f} · 上行=钱在往红利躲，下行=钱在往进攻跑</div>
</div></details>
{vchart}
{basis_fold}
<div class="foot">口径：量能分位=<b>沪深300</b> 20日均成交额在过去一年分布中的位置；相对强弱=中证红利收盘/沪深300收盘；基差=期货收盘−现货指数，主力合约按持仓量拼接，分位为年化基差分位；三层框架见上方明细（环境管仓位、结构管方向、波动管当天真假）。数据源：中证指数官网、新浪期货、东方财富（资金流/股指期权）、中国货币网（FDR007/同业存单）、腾讯（恒指）。{p['src_note']}</div>
</div></body></html>"""


if __name__ == "__main__":
    main()

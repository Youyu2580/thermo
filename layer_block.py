# -*- coding: utf-8 -*-
"""三层框架：环境层 / 结构层 / 波动层。

口径约定（2026-12-12 定，写死在代码里，改之前先看 README）：
1) 环境层只给「仓位上限」，不产生买卖信号。三组数实际只有 2~3 个独立维度，
   不再把 PE 分位和 10Y 方向当两条腿数（合成 ERP 一个数）。
2) 结构层六个观察点按 4 个独立维度去重：估值 / 国家队·被动资金 / 对冲需求 / 外部偏好。
   汇金季度持仓与宽基 ETF 份额是同一件事的两个频率，只算一维（用 ETF 份额代理，
   因为 2024 年起国家队增持主通道是买 ETF，不进个股十大股东）。
3) 波动层只给「当天结构定性」。广度 / 额价差 / 阿姆士同源于一张 2x2 表，
   三个读数只算一项证据。

每个数据源都独立 try，单块失败不影响其它块；整体失败由 update.py 沿用上次 payload。
"""
import gzip
import json
import re
import ssl
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

import chart_svg

TZ = timezone(timedelta(hours=8))
CTX = ssl.create_default_context()
# 2026-12-27：恢复默认 TLS 证书校验（此前 check_hostname=False + CERT_NONE）。
UA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0 Safari/537.36",
    "Accept": "*/*",
    "Accept-Encoding": "gzip",
}
LIVE_JSON = "https://youyu2580.github.io/thermo/data.json"

# 7 天逆回购（当前主要政策利率）调整表。央行每次调息后手工补一行，别写死一个数。
POLICY = [("2024-07-22", 1.70), ("2024-09-27", 1.50), ("2025-05-08", 1.40)]


def _get(url, ref=None, timeout=20, tries=2):
    last = None
    for _ in range(tries):
        try:
            h = dict(UA)
            if ref:
                h["Referer"] = ref
            req = urllib.request.Request(url, headers=h)
            resp = urllib.request.urlopen(req, timeout=timeout, context=CTX)
            b = resp.read()
            if resp.headers.get("Content-Encoding") == "gzip":
                b = gzip.decompress(b)
            return b.decode("utf-8", "ignore")
        except Exception as e:  # noqa
            last = e
            time.sleep(0.35)
    raise last


def _f(x):
    try:
        v = float(x)
        return v
    except (TypeError, ValueError):
        return None


def _tag(block, name):
    m = re.search(r"<%s>(.*?)</%s>" % (name, name), block, re.S)
    return (m.group(1).strip() if m else "")


def _prev():
    try:
        return json.loads(_get(LIVE_JSON, timeout=15))
    except Exception:  # noqa
        return {}


# ==================== 环境层 ====================
def policy_rate(dstr):
    r = 1.80
    for k, v in POLICY:
        if dstr >= k:
            r = v
    return r


def fetch_frr(days=70):
    """回购定盘利率。FDR007 = 存款类机构 7 天定盘，等价于 DR007 的定盘版；
    FR007 = 全机构 7 天定盘（含非银，系统性高于 FDR007）。"""
    end = date.today()
    p = {"lang": "CN",
         "startDate": (end - timedelta(days=days)).isoformat(),
         "endDate": end.isoformat()}
    u = ("https://www.chinamoney.com.cn/ags/ms/cm-u-bk-currency/FrrHis?"
         + urllib.parse.urlencode(p))
    j = json.loads(_get(u, "https://www.chinamoney.com.cn/chinese/bkcurv/"))
    out = []
    for r in j.get("records") or []:
        m = r.get("frValueMap") or {}
        d = m.get("date")
        if not d:
            continue
        out.append({"d": d, "fdr007": _f(m.get("FDR007")), "fr007": _f(m.get("FR007"))})
    out.sort(key=lambda x: x["d"])
    return out


def fetch_ncd():
    """同业存单收益率：1M/3M/6M/1Y，取 1Y 看银行负债成本。"""
    end = date.today()
    p = {"lang": "CN",
         "startDate": (end - timedelta(days=25)).isoformat(),
         "endDate": end.isoformat()}
    u = ("https://www.chinamoney.com.cn/ags/ms/cm-u-bk-currency/DrHis?"
         + urllib.parse.urlencode(p))
    j = json.loads(_get(u, "https://www.chinamoney.com.cn/chinese/bkcurv/"))
    for r in j.get("records") or []:
        v = _f(r.get("1Y"))
        if v:
            return {"y1": v, "d": r.get("showDateCN")}
    return {}


def fetch_treasury():
    """东财中美国债收益率：EMM00166466=中国10Y，EMG00001310=美国10Y。"""
    u = ("https://datacenter-web.eastmoney.com/api/data/v1/get?"
         "reportName=RPTA_WEB_TREASURYYIELD&columns=ALL&pageSize=500"
         "&sortColumns=SOLAR_DATE&sortTypes=-1&source=WEB&client=WEB")
    j = json.loads(_get(u, "https://data.eastmoney.com/"))
    out = []
    for r in (j.get("result") or {}).get("data") or []:
        d = str(r.get("SOLAR_DATE") or "")[:10]
        us = _f(r.get("EMG00001310"))
        cn = _f(r.get("EMM00166466"))
        if d and (us is not None or cn is not None):
            out.append({"d": d, "us10y": us, "cn10y": cn})
    return out


def erp_history(val, trs, erp_w=None, limit=120):
    """ERP 近 120 个交易日的日频序列：中证全指官方 PE 的倒数 − 10Y 国债。

    val["pe_daily"] 由 update.py 在取估值时一并存（约 160 个交易日，含日期）。
    10Y 用东财中美国债表（fetch_treasury 一次取 500 行≈两年）；与页面卡片的
    中债 10Y 差 <1bp。最后一点若与 val.asof 同日则对齐卡片的 erp_w，避免
    图上的「当前」和卡片数字差 0.01。
    """
    out = []
    try:
        ymap = {}
        for r in trs or []:
            d = str(r.get("d") or "")[:10]
            v = r.get("cn10y")
            if d and v is not None:
                ymap[d] = float(v)
        for row in val.get("pe_daily") or []:
            d, pe = str(row[0])[:10], row[1]
            y = ymap.get(d)
            if y is None or not pe:
                continue
            out.append([d, round(100.0 / float(pe) - y, 2)])
        if out and erp_w is not None and out[-1][0] == str(val.get("asof") or ""):
            out[-1][1] = erp_w
        out = out[-limit:]
    except Exception:
        return []
    return out


def build_env(payload):
    env = {"ok": False, "items": []}
    daily = payload.get("daily") or {}
    val = payload.get("val") or {}
    curves = daily.get("curve") or {}
    y10 = _f(curves.get("y10"))
    y10_src = "中债曲线(国债)"
    trs = []
    try:
        trs = fetch_treasury()
    except Exception as e:  # noqa
        env["err_treasury"] = type(e).__name__
    # 2026-12-16：不能只取 trs[0]。12-15 那行只有中国 10Y，美国 10Y 在 12-14；
    # 旧逻辑把 us10 取成 None，整条中美利差都显示“—”。
    us_row = next((r for r in trs if r.get("us10y") is not None
                   and r.get("cn10y") is not None), None)
    if us_row is None:
        us_row = next((r for r in trs if r.get("us10y") is not None), None)
    us10 = us_row["us10y"] if us_row else None
    us_cn10 = us_row.get("cn10y") if us_row else None
    if y10 is None and trs and trs[0].get("cn10y"):
        y10 = trs[0]["cn10y"]
        y10_src = "东财中美国债表"

    frr = []
    try:
        frr = fetch_frr()
    except Exception as e:  # noqa
        env["err_frr"] = type(e).__name__
    fvals = [r["fdr007"] for r in frr if r.get("fdr007") is not None]
    fdr007 = fvals[-1] if fvals else None
    fr007 = next((r["fr007"] for r in reversed(frr) if r.get("fr007") is not None), None)
    n20 = min(20, len(fvals))
    dr20 = round(sum(fvals[-n20:]) / n20, 4) if n20 else None

    ncd = {}
    try:
        ncd = fetch_ncd()
    except Exception as e:  # noqa
        env["err_ncd"] = type(e).__name__

    pol = policy_rate(str(daily.get("date") or date.today().isoformat()))
    # 中美利差用同一天的 cn/us（取最近一条两者都有的），不能拿今天的中国 10Y 减昨天的美国 10Y。
    spread_bp = (round((us_cn10 - us10) * 100, 1)
                 if (us_cn10 is not None and us10 is not None) else None)
    dr_spread = round((dr20 - pol) * 100, 1) if dr20 is not None else None

    pe_w = _f(daily.get("pe_w"))
    pe_med = _f(daily.get("pe_med"))
    # 2026-12-16：仓位闸门的 PE 用中证全指 000985 官方 PE，与 2019-2026 回测一致；
    # 旧版用新浪全 A 加权 PE（16.93），和回测的 000985（16.31）不是同一条序列。
    pe_gate = _f(val.get("pe")) or pe_w
    erp_w = round(100.0 / pe_gate - y10, 2) if (pe_gate and y10) else None
    erp_m = round(100.0 / pe_med - y10, 2) if (pe_med and y10) else None

    # ===== 2026-12-12 回测结论（2019-01~2026-11，1907 个交易日，中证全指 000985）=====
    # ①合成一个 0-4 分再线性映射仓位 —— 不成立：分数与未来 20 日收益相关只有 +0.046；
    #   固定阈值下 20 日均值虽递减（1.19→0.85→0.65→0.38→0.15），但中位数
    #   (+1.42/−0.08/−1.28/+0.58/+0.04) 与胜率都不单调；换成 3 年滚动分位后排序
    #   直接反过来（偏紧档 +1.41%、胜率 66%，最松档 −0.43%）。均值是尾部驱动的。
    # ②唯一有单调性的是 ERP 极端档：最高五分位（≥4.39pp）20 日均值 +2.07%、胜率 60.2%，
    #   其余四档在 −0.41%~+0.38% 之间乱序。
    # ③DR007−政策利率历史分布：中位数 +18.1bp，只有 11.9% 的日子 ≤−5bp，
    #   所以「趴在政策利率上方就是紧」会把 75% 的时间判成紧——固定 ±5bp 不能用。
    # 结论：环境层只在 ERP 极端档说话，其余一律「不调整」；DR007 / 利差降为描述项。
    ERP_CHEAP, ERP_RICH = 4.66, 3.05      # 2019-2026 的 p90 / p25
    if erp_w is None:
        state, cap, basis_note = "数据不足", None, "ERP 取不到"
    elif erp_w >= ERP_CHEAP:
        state, cap = "极端便宜", 80
        basis_note = (f"ERP {erp_w:.2f}pp ≥ p90 {ERP_CHEAP}"
                      "（回测同档 n=189，20日均值 +3.30%/胜率 60.8%）")
    elif erp_w <= ERP_RICH:
        state, cap = "极端贵", 30
        basis_note = f"ERP {erp_w:.2f}pp ≤ p25 {ERP_RICH}"
    else:
        state, cap = "中性", None
        basis_note = f"ERP {erp_w:.2f}pp 在 p25~p90 之间"

    env.update({
        "ok": bool(y10 is not None or dr20 is not None),
        "asof": daily.get("date"),
        "y10": y10, "y10_src": y10_src, "us10y": us10,
        "us10_d": us_row.get("d") if us_row else None,
        "us_cn10y": us_cn10, "spread_bp": spread_bp,
        "fdr007": fdr007, "fr007": fr007, "dr20": dr20, "policy": pol, "dr_spread": dr_spread,
        "ncd1y": ncd.get("y1"), "ncd_d": ncd.get("d"),
        "pe_w": pe_w, "pe_med": pe_med, "pe_gate": pe_gate, "erp_w": erp_w, "erp_m": erp_m,
        "state": state, "cap": cap, "basis_note": basis_note,
        "erp_cheap": ERP_CHEAP, "erp_rich": ERP_RICH,
        "n_frr": len(frr),
    })
    env["erp_hist"] = erp_history(val, trs, erp_w)
    return env


def _erp_fold(env):
    """ERP 近 120 交易日折线（默认折叠，口径见下方说明）。数据不足时不出图。"""
    hist = env.get("erp_hist") or []
    pts = []
    for row in hist:
        try:
            pts.append((str(row[0]), float(row[1])))
        except Exception:
            continue
    cheap, rich = env.get("erp_cheap"), env.get("erp_rich")
    if len(pts) < 20 or cheap is None or rich is None:
        return ""
    try:
        svg = chart_svg.line_chart(
            pts, thresholds=[(cheap, "p90 %.2f" % cheap), (rich, "p25 %.2f" % rich)],
            unit="pp", aria="ERP 近 120 交易日折线，含 p90 与 p25 两条阈值线")
    except Exception:
        return ""
    cur = pts[-1][1]
    if cur >= cheap:
        head_txt = "≥ p90 %.2f → 上限 80%%" % cheap
    elif cur <= rich:
        head_txt = "≤ p25 %.2f → 上限 30%%" % rich
    else:
        head_txt = "中性 · 距 p90 %.2f 还差 %.2fpp" % (cheap, cheap - cur)
    em = env.get("erp_m")
    em_txt = ("全 A 中位 PE 的 ERP 是 %.2fpp，另一个口径、不套这两条线。" % em) if em is not None else ""
    return (
        '<details class="fold"><summary>ERP 近 120 交易日 · %.2fpp · %s</summary>'
        '<div class="card" style="padding:12px 14px;max-width:660px">%s'
        '<div class="sub" style="margin-top:6px">蓝线 = 1 / 中证全指 000985 官方 PE − 10Y 国债（pp）；'
        '10Y 取东财中美国债表（与页面卡片的中债 10Y 差 &lt;1bp）。黄虚线 = 2019–2026 全样本 '
        'p90 %.2f（≥ 则仓位上限 80%%）/ p25 %.2f（≤ 则上限 30%%），是固定阈值，不是滚动分位。'
        ' %s</div></div></details>'
    ) % (cur, head_txt, svg, cheap, rich, em_txt)


def _vol_fold(p):
    """波动层近 60 日折线：满 20 个交易日后才出图（数据自 2026-12-11 起自建）。"""
    vh = ((p or {}).get("daily") or {}).get("vh") or []
    rows = []
    for h in vh[-60:]:
        try:
            rows.append((str(h["d"]), float(h["b"]), float(h["au"]),
                         float(h["zt"]), float(h["dt"])))
        except Exception:
            continue
    if len(rows) < 20:
        return ""
    try:
        svg1 = chart_svg.multi_line_chart(
            [("广度", "#58a6ff", [(r[0], r[1]) for r in rows]),
             ("涨侧成交额占比", "#f0b429", [(r[0], r[2]) for r in rows])],
            unit="%", ylim=(0, 100), fmt=".1f",
            aria="波动层近 60 个交易日：广度与涨侧成交额占比（同 0 到 100% 轴）")
        svg2 = chart_svg.multi_line_chart(
            [("涨停", "#ff6b6b", [(r[0], r[3]) for r in rows]),
             ("跌停", "#2fd47a", [(r[0], r[4]) for r in rows])],
            unit="家", zero_axis=True, fmt=".0f",
            aria="波动层近 60 个交易日：涨停与跌停家数")
    except Exception:
        return ""
    return f"""<details class="fold"><summary>波动层近 {len(rows)} 交易日 · 广度 {rows[-1][1]:.1f}% · 涨侧占比 {rows[-1][2]:.1f}%</summary>
<div class="card" style="padding:12px 14px;max-width:660px">
{svg1}{svg2}
<div class="sub" style="margin-top:6px">近 {len(rows)} 个交易日（{rows[0][0]} → {rows[-1][0]}；窗口最多 60 日）。
上：广度 vs 涨侧成交额占比（同为 0–100% 轴）；下：涨停 / 跌停家数。
只作快变量的连续观察，不进任何仓位或择时公式。额价差 = 涨侧占比 − 广度，TRIN = 家数比 ÷ 金额比，
都是同一组数的换算，不另画。快照从 2026-12-11 起每日自建，满 20 个交易日才显示本图。</div>
</div></details>"""


# ==================== 结构层 ====================
def fetch_hsi(n=160):
    for host in ("web.ifzq.gtimg.cn", "ifzq.gtimg.cn"):
        try:
            u = f"https://{host}/appstock/app/kline/kline?param=hkHSI,day,,,{n}"
            j = json.loads(_get(u, "https://gu.qq.com/"))
            node = (j.get("data") or {}).get("hkHSI") or {}
            arr = node.get("day") or node.get("qfqday") or []
            if arr:
                return [(x[0], float(x[2])) for x in arr]
        except Exception:  # noqa
            continue
    return []


def fetch_gdp():
    """最近一个完整年度 GDP（亿元）。总市值/GDP 用年度值，不用累计季度。"""
    u = ("https://datacenter-web.eastmoney.com/api/data/v1/get?reportName=RPT_ECONOMY_GDP"
         "&columns=ALL&pageSize=60&sortColumns=REPORT_DATE&sortTypes=-1&source=WEB&client=WEB")
    j = json.loads(_get(u, "https://data.eastmoney.com/"))
    for r in (j.get("result") or {}).get("data") or []:
        d = str(r.get("REPORT_DATE") or "")[:10]
        # 年度记录挂在「第1-4季度」，REPORT_DATE 是 12-01 不是 12-31（踩过一次）
        if len(d) < 7 or d[5:7] != "12":
            continue
        v = _f(r.get("DOMESTICL_PRODUCT_BASE")) or _f(r.get("DOMESTICL_PRODUCT"))
        if v:
            return {"gdp_yi": v, "d": d}
    return {}


def build_struct(payload):
    daily = payload.get("daily") or {}
    val = payload.get("val") or {}
    st = {"ok": False, "dims": [], "hist": []}
    pm = _f(daily.get("pe_med"))
    st["pe_med"] = pm
    st["pe_w"] = _f(daily.get("pe_w"))
    st["pe300"] = _f(val.get("pe300"))   # 缺就留空，别拿中证全指 PE 冒充沪深300

    # 中位 PE 历史分位：每天存一行，云端自然攒（不外部回补，和时间/资金温度计的做法一致）
    hist = [h for h in ((_prev().get("layer") or {}).get("struct") or {}).get("hist") or []
            if isinstance(h, dict) and h.get("d") and _f(h.get("m"))]
    d0 = daily.get("date") or payload.get("date")
    if pm and d0:
        # 2026-12-16：同一天重跑覆盖当天行（11:59 盘中值不能留在归档里）
        if hist and hist[-1].get("d") == d0:
            hist[-1] = {"d": d0, "m": pm}
        else:
            hist.append({"d": d0, "m": pm})
    hist = [{"d": h["d"], "m": _f(h["m"])} for h in hist][-400:]
    st["hist"] = hist
    pct = None
    if pm and len(hist) >= 60:
        arr = [h["m"] for h in hist]
        pct = round(sum(1 for x in arr if x <= pm) / len(arr) * 100, 1)
    st["pe_pct"] = pct
    st["hist_n"] = len(hist)

    gdp = {}
    try:
        gdp = fetch_gdp()
    except Exception as e:  # noqa
        st["err_gdp"] = type(e).__name__
    st["gdp_yi"] = gdp.get("gdp_yi")
    st["gdp_d"] = gdp.get("d")
    mc = _f(daily.get("mktcap_yi"))
    st["mktcap_yi"] = mc
    st["buffett"] = round(mc / gdp["gdp_yi"] * 100, 1) if (mc and gdp.get("gdp_yi")) else None

    etf = payload.get("etf") or {}
    st["etf_b20"] = _f(etf.get("b20"))
    st["etf_broad"] = _f(etf.get("broad"))
    bb0 = ((payload.get("basis") or {}).get("rows") or [{}])[0]
    st["basis_ann"] = _f(bb0.get("ann"))

    hs = []
    try:
        hs = fetch_hsi()
    except Exception as e:  # noqa
        st["err_hsi"] = type(e).__name__
    if len(hs) >= 61:
        px = hs[-1][1]
        st["hsi_px"] = round(px, 1)
        st["hsi_20"] = round((px / hs[-21][1] - 1) * 100, 2)
        st["hsi_ma60"] = round(sum(x[1] for x in hs[-60:]) / 60, 1)
        st["hsi_above60"] = px > st["hsi_ma60"]

    dims = []
    # 1 估值：优先用自建「中位 PE 分位」（普通股票贵不贵）；攒够 60 日之前，
    #    用中证全指的加权 PE 分位兜底——它会被大票压低，所以必须标出来是兜底。
    vpct = _f(val.get("pct"))
    if pct is not None:
        pct_use, pct_tag, pct_n = pct, "中位PE分位", f"自建 {len(hist)} 日"
    elif vpct is not None:
        pct_use, pct_tag, pct_n = vpct, "加权PE分位·兜底", "中证全指 2017至今"
    else:
        pct_use, pct_tag, pct_n = None, "", ""
    st["pe_pct_use"], st["pe_pct_tag"] = pct_use, pct_tag
    if pm and pct_use is not None:
        s = "偏弱" if pct_use >= 70 else ("偏强" if pct_use <= 30 else "中性")
        dims.append({"k": "估值（中位 PE）", "v": f"{pm:.1f} 倍", "s": s,
                     "n": f"{pct_n} 分位 {pct_use:.0f}%（{pct_tag}）；加权 PE {st['pe_w']}，中位 {pm}"})
    elif pm:
        dims.append({"k": "估值（全A中位PE）", "v": f"{pm:.1f} 倍", "s": "中性",
                     "counted": False, "n": f"分位待积累（{len(hist)}/60 日）· 不计数"})
    # 2 国家队 / 被动资金（汇金季度持仓与 ETF 份额合并成一维）
    b20 = st["etf_b20"]
    b5 = _f(etf.get("b5"))
    if b20 is not None:
        bval, bwin = b20, "20日"
    elif b5 is not None:
        bval, bwin = b5, "5日（20日待攒）"
    else:
        bval, bwin = None, None
    if bval is not None:
        s = "偏强" if bval > 0.5 else ("偏弱" if bval < -0.5 else "中性")
        dim = {"k": "被动资金（宽基ETF份额）", "v": f"{bval:+.1f}% / {bwin}", "s": s,
               "n": f"宽基合计 {etf.get('broad')} 亿份 · 全表 {((etf.get('probe') or {}).get('sina') or '—')} 只"}
        if b20 is None:
            # 2026-12-27：5 日值只展示、不计覆盖。此前没设 counted=False，cover 会虚增 1 项，
            # 「覆盖不足·只观察」被误判成「分歧」。
            dim["counted"] = False
            dim["n"] += " · 仅 5 日值，20 日满后才计入"
        dims.append(dim)
    # 3 对冲需求（IF 年化基差）：basis.ann =(期货−现货)/现货，负=贴水。
    #    贴水越深=期货端越弱、套保盘愿付成本越高 → 偏弱。
    ann = st["basis_ann"]
    if ann is not None:
        s = "偏弱" if ann <= -3 else ("偏强" if ann >= 3 else "中性")
        dims.append({"k": "对冲需求（IF年化基差）", "v": f"{ann:+.1f}%", "s": s,
                     "n": "负=贴水（套保需求强）；正=升水（对冲需求减弱）· 未回测（期货历史接口未通）"})
    # 4 外部偏好（恒指）：2026-12-12 回测过（1794 个交易日），与 A 股未来 20 日收益
    #    相关只有 +0.044，同期相关 +0.576；且恒指 20 日跌超 8% 之后，A 股未来 20 日
    #    均值 +1.67%、胜率 70%（n=140）——「恒指破位=外部风险收缩」方向是反的。
    #    所以这一维只显示、不计数。
    if st.get("hsi_px"):
        dims.append({"k": "外部偏好（恒指 同步）", "v": f"{st['hsi_20']:+.1f}% / 20日", "s": "同步",
                     "counted": False,
                     "n": (f"{'站上' if st['hsi_above60'] else '跌破'} 60 日线 · 已回测：与未来20日相关 +0.04，"
                           "恒指跌超8%后A股反涨（+1.67%/胜率70%）→ 只作同步看，不计数")})

    st["dims"] = dims
    live = [x for x in dims if x.get("counted", True)]
    strong = sum(1 for x in live if x["s"] == "偏强")
    weak = sum(1 for x in live if x["s"] == "偏弱")
    cover = len(live)
    agree = max(strong, weak)
    st["cover"], st["agree"] = cover, agree
    st["cover_all"] = len(dims)
    st["n_strong"], st["n_weak"] = strong, weak
    if cover < 3:
        st["verdict"] = "覆盖不足·只观察"
    elif agree >= 3:
        st["verdict"] = "同向偏强" if strong >= weak else "同向偏弱"
    else:
        st["verdict"] = "分歧"
    st["ok"] = cover >= 1
    return st


# ==================== 波动层 ====================
def fetch_pools(dstr):
    """东财涨停/跌停池：tc=总家数，lbc=连板数。"""
    out = {}
    ymd = (dstr or date.today().isoformat()).replace("-", "")
    for tag, api, sort in (("zt", "getTopicZTPool", "fbt%3Aasc"),
                           ("dt", "getTopicDTPool", "fund%3Aasc")):
        u = ("https://push2ex.eastmoney.com/%s?ut=7eea3edcaed734bea9cbfc24409ed989"
             "&dpt=wz.ztzt&Pageindex=0&pagesize=200&sort=%s&date=%s" % (api, sort, ymd))
        try:
            j = json.loads(_get(u, "https://quote.eastmoney.com/"))
            d = j.get("data") or {}
            out[tag] = d.get("tc")
            if tag == "zt":
                lb = [x.get("lbc") or 0 for x in (d.get("pool") or [])]
                out["max_lb"] = max(lb) if lb else None
        except Exception as e:  # noqa
            out["err_" + tag] = type(e).__name__
    return out


def fetch_pcr(dstr):
    """中金所股指期权日行情 -> PCR（认沽/认购），成交量与持仓量两个口径分开。

    注意：这是股指期权（IO 沪深300 / HO 上证50 / MO 中证1000），不是 ETF 期权；
    ETF 期权（300/500）需上交所 sqlId，暂未接，页面上会标来源。
    """
    try:
        d = datetime.strptime(dstr, "%Y-%m-%d")
    except Exception:  # noqa
        d = datetime.now(TZ)
    # 官网目前 443 不通（2026-12-27 实测 TCP 超时），先试 https；不行才回退 http，并把 scheme 标出来。
    blocks = []
    scheme = ""
    for sc in ("https", "http"):
        u = f"{sc}://www.cffex.com.cn/sj/hqsj/rtj/{d:%Y%m}/{d:%d}/index.xml"
        try:
            s = _get(u, f"{sc}://www.cffex.com.cn/", timeout=8 if sc == "https" else 20)
        except Exception:  # noqa
            continue
        blocks = re.findall(r"<dailydata>(.*?)</dailydata>", s, re.S)
        if blocks:
            scheme = sc
            break
    if not blocks:
        return {}
    put_v = call_v = 0.0
    put_o = call_o = 0.0
    by = {}
    for b in blocks:
        ins = _tag(b, "instrumentid")
        pid = _tag(b, "productid") or ins[:2]
        vol = _f(_tag(b, "volume")) or 0.0
        oi = _f(_tag(b, "openinterest")) or 0.0
        k = by.setdefault(pid, {"pv": 0.0, "cv": 0.0, "po": 0.0, "co": 0.0})
        if "-P-" in ins:
            put_v += vol
            put_o += oi
            k["pv"] += vol
            k["po"] += oi
        elif "-C-" in ins:
            call_v += vol
            call_o += oi
            k["cv"] += vol
            k["co"] += oi
    if not call_v:
        return {}
    out = {"pcr_vol": round(put_v / call_v, 3) if call_v else None,
           "pcr_oi": round(put_o / call_o, 3) if call_o else None,
           "by": {p: {"vol": round(v["pv"] / v["cv"], 3) if v["cv"] else None,
                      "oi": round(v["po"] / v["co"], 3) if v["co"] else None}
                  for p, v in by.items() if v["cv"] or v["co"]},
           "src": "cffex", "scheme": scheme}
    return out


def build_vol(payload):
    daily = payload.get("daily") or {}
    vol = {"ok": False, "asof": daily.get("date") or payload.get("date")}
    vol["breadth"] = _f(daily.get("breadth")) if daily.get("breadth") is not None else _f(daily.get("up_ratio"))
    vol["up"], vol["dn"], vol["flat"] = daily.get("up"), daily.get("dn"), daily.get("flat")
    vol["amt_up_ratio"] = _f(daily.get("amt_up_ratio"))
    vol["spread"] = _f(daily.get("spread"))
    vol["trin"] = _f(daily.get("trin"))
    vol["amt"] = _f(daily.get("amt"))
    vol["amt_ratio"] = _f((payload.get("today") or {}).get("amt_ratio"))
    pools = {}
    try:
        pools = fetch_pools(payload.get("date")) or {}
        vol["max_lb"] = pools.get("max_lb")
        vol["pool_zt"] = pools.get("zt")
        vol["pool_dt"] = pools.get("dt")
    except Exception as e:  # noqa
        vol["err_pool"] = type(e).__name__
    # 2026-12-16：涨跌停家数与九派 F / 每日体检统一用 daily_block 的精确涨停价口径；
    # 东财池只保留 max_lb（连板高度），避免同一页出现 41 和 40 两个涨停数。
    vol["zt"] = daily.get("lu") if daily.get("lu") is not None else pools.get("zt")
    vol["dt"] = daily.get("ld") if daily.get("ld") is not None else pools.get("dt")
    try:
        vol["pcr"] = fetch_pcr(payload.get("date"))
    except Exception as e:  # noqa
        vol["err_pcr"] = type(e).__name__

    chg = _f((payload.get("today") or {}).get("chg"))
    vol["chg"] = chg
    sp, br = vol["spread"], vol["breadth"]
    if sp is not None and br is not None:
        if sp <= -8 and br >= 50:
            state, note = "小票普涨·钱在流出", "涨的家数过半，但涨侧只占了小成交额：涨的是小票，大票在跌"
        elif sp >= 8 and br <= 40:
            if chg is not None and chg > 0:
                state, note = "权重撑指数·多数在跌", "指数被少数权重撑住，多数股票在跌（假红）"
            else:
                state, note = "权重抗跌·多数在跌", "指数也在跌，权重相对强、多数股票更弱"
        elif abs(sp) <= 8:
            state, note = "两侧均衡", "涨跌两侧家数与成交额大致匹配，没有明显偏向"
        else:
            state, note = ("钱偏涨侧" if sp > 0 else "钱偏跌侧"), "家数与成交额的偏向不一致，看方向"
    else:
        state, note = "数据不足", "广度或成交额缺失，今天不判"
    vol["state"], vol["note"] = state, note
    vol["ok"] = bool(vol.get("breadth") is not None or vol.get("zt") is not None)
    return vol


def build(payload):
    layer = {"ts": datetime.now(TZ).strftime("%Y-%m-%d %H:%M")}
    try:
        layer["env"] = build_env(payload)
    except Exception as e:  # noqa
        layer["env"] = {"ok": False, "err": f"{type(e).__name__}: {e}"[:200]}
    try:
        layer["struct"] = build_struct(payload)
    except Exception as e:  # noqa
        layer["struct"] = {"ok": False, "err": f"{type(e).__name__}: {e}"[:200]}
    try:
        layer["vol"] = build_vol(payload)
    except Exception as e:  # noqa
        layer["vol"] = {"ok": False, "err": f"{type(e).__name__}: {e}"[:200]}
    # 每日读数存档：一个月后要回答「这三层到底有没有用」，没有历史读数就没法对账。
    # 只存一行/天，不参与任何计算（etf.hist / daily.vh 同一个套路）。
    try:
        h = [x for x in (_prev().get("layer") or {}).get("hist") or []
             if isinstance(x, dict) and x.get("d")]
        # 历史 px 是沪深300，保留连续；2026-12-17 起主口径上证，另记 px_sh 与 bench。
        for x in h:
            if "bench" not in x:
                x["bench"] = "sh000300"
        # 2026-12-27：12-18 ~ 12-25 的 cover=3 来自被误计入的「5日 ETF 份额」维度。
        # 该维度不足 20 日，只展示不计数；把这几天归档里的 cov / verdict 改回正确值。
        for x in h:
            if ("2026-12-18" <= str(x.get("d") or "") <= "2026-12-25"
                    and x.get("cov") == 3 and x.get("s") == "分歧"):
                x["cov"] = 2
                x["s"] = "覆盖不足·只观察"
        d0 = payload.get("date")
        if d0:
            en = layer.get("env") or {}
            st = layer.get("struct") or {}
            vo = layer.get("vol") or {}
            row = {"d": d0, "px": _f(payload.get("hs300_px") or payload.get("px")),
                   "px_sh": _f(payload.get("px")), "bench": "sh000001",
                   "pe300": st.get("pe300"),
                   "e": en.get("state"), "cap": en.get("cap"), "erp": en.get("erp_w"),
                   "s": st.get("verdict"), "cov": st.get("cover"), "ag": st.get("agree"),
                   "v": vo.get("state"), "b": vo.get("breadth"), "sp": vo.get("spread")}
            if h and h[-1].get("d") == d0:
                h[-1] = row
            else:
                h.append(row)
        layer["hist"] = h[-400:]
    except Exception as e:  # noqa
        layer["hist_err"] = f"{type(e).__name__}"
    return layer


# ==================== HTML ====================
def _num(v, fmt="%.2f", dash="—"):
    return dash if v is None else (fmt % v)


def html(layer, p=None):
    if not layer:
        return ""
    env = layer.get("env") or {}
    st = layer.get("struct") or {}
    vol = layer.get("vol") or {}
    bear = bool((p or {}).get("bear"))
    vh_n = len(((p or {}).get("daily") or {}).get("vh") or [])

    def tone(s, good_word):
        if s == good_word:
            return "up"
        if s in ("偏弱", "偏紧", "紧", "流出"):
            return "dn"
        return "warn"

    cards = []
    cap = env.get("cap")
    # 环境层只在 ERP 极端档给上限，其余不调整（回测见 build_env 注释）。
    # 指数在年线下方时，任何上限再压到 30% 以下，否则首屏出现「防御档」与「上限 70%」打架。
    if cap:
        cap_txt = f"上限 {cap}%"
        if bear:
            cap_txt += f" → 年线下方实际 ≤{min(cap, 30)}%"
    elif bear:
        cap_txt = "ERP 不调整；年线下方实际 ≤30%"
    else:
        cap_txt = "上限不调整（按档位）"
    cards.append(
        '<div class="card"><div class="k">环境层 · 能不能出门</div>'
        '<div class="v {c}">{s}<small>{cap} · {note}</small></div></div>'.format(
            c="up" if env.get("state") == "极端便宜" else (
                "dn" if env.get("state") == "极端贵" else "warn"),
            s=env.get("state") or "取数失败", cap=cap_txt,
            note=env.get("basis_note") or ""))
    cards.append(
        '<div class="card"><div class="k">结构层 · 往哪一侧靠</div>'
        '<div class="v {c}">{s}<small>有效 {cov} 项 · 同向 {ag} 项</small></div></div>'.format(
            c="up" if st.get("verdict") == "同向偏强" else (
                "dn" if st.get("verdict") == "同向偏弱" else "warn"),
            s=st.get("verdict") or "取数失败", cov=st.get("cover", "—"), ag=st.get("agree", "—")))
    cards.append(
        '<div class="card"><div class="k">波动层 · 今天实不实</div>'
        '<div class="v {c}">{s}<small>广度 {br} · 额价差 {sp}pp</small></div></div>'.format(
            c="warn" if abs(vol.get("spread") or 0) > 8 else "dim2",
            s=vol.get("state") or "取数失败",
            br=_num(vol.get("breadth"), "%.1f%%"), sp=_num(vol.get("spread"), "%.1f")))

    # 环境层明细
    env_rows = [
        ("10Y 国债", _num(env.get("y10"), "%.4f%%"), env.get("y10_src") or "",
         "方向看 20 日均线，不看单日"),
        ("美国 10Y", _num(env.get("us10y"), "%.2f%%"),
         "东财中美国债" + (f"（{env.get('us10_d')}）" if env.get("us10_d") else ""),
         "只作利差输入"),
        ("中美 10Y 利差", _num(env.get("spread_bp"), "%+.1fbp"), "中国−美国（同一交易日）",
         "只作描述：取最近一条中美都有的同日数据，回测未见方向性"),
        ("DR007（FDR007 定盘）", _num(env.get("fdr007"), "%.4f%%"), "中国货币网",
         "存款类机构 7 天回购定盘，等价 DR007 定盘版"),
        ("DR007 20 日均", _num(env.get("dr20"), "%.4f%%"), "自算",
         "看均值不看单日，避开月末季末噪音"),
        ("政策利率（7天逆回购）", _num(env.get("policy"), "%.2f%%"), "央行",
         "锚变了结论会反，调息后要改 POLICY 表"),
        ("DR007 − 政策利率", _num(env.get("dr_spread"), "%+.1fbp"), "自算",
         "只作描述：历史中位 +18bp、75% 日子在 +5bp 上，固定 ±5bp 不可用"),
        ("同业存单 1Y", _num(env.get("ncd1y"), "%.4f%%"), "中国货币网", "银行负债成本"),
        ("股债性价比 ERP（中证全指 PE）", _num(env.get("erp_w"), "%+.2fpp"),
         f"1/PE {env.get('pe_gate') or env.get('pe_w')} − 10Y",
         "极端便宜 ≥p90 4.66pp / 极端贵 ≤p25 3.05pp（2019-2026 回测标定，回测即用 000985 官方 PE）"),
        ("股债性价比 ERP（全A中位 PE）", _num(env.get("erp_m"), "%+.2fpp"),
         f"1/PE {env.get('pe_med')} − 10Y", "两个口径会打架，差 >2pp 说明盈利集中在大票"),
    ]
    env_html = "".join(
        f'<tr><td>{a}</td><td>{b}</td>'
        f'<td class="dim">{c}</td><td class="dim">{d}</td></tr>'
        for a, b, c, d in env_rows)

    # 结构层明细
    dim_html = "".join(
        f'<tr><td>{x["k"]}</td><td>{x["v"]}</td>'
        f'<td class="{"up" if x["s"]=="偏强" else ("dn" if x["s"]=="偏弱" else "warn")}">'
        f'{x["s"]}{"" if x.get("counted", True) else "（不计数）"}</td>'
        f'<td class="dim">{x.get("n","")}</td></tr>'
        for x in st.get("dims") or [])
    etf_cur = (p or {}).get("etf") or {}
    st_extra = [
        ("全A 中位 PE", _num(st.get("pe_med"), "%.2f"), "普通股票贵不贵"),
        ("全A 加权 PE", _num(st.get("pe_w"), "%.2f"), "大票压着，会被粉饰"),
        ("沪深300 PE", _num(st.get("pe300"), "%.2f"), "加权指数口径"),
        ("中位 PE 分位", (_num(st.get("pe_pct"), "%.0f%%") if st.get("pe_pct") is not None
                        else f"待积累 {st.get('hist_n') or 0}/60 日"),
         "自建序列，60 日后切换为估值维度的主判据"),
        ("被动资金（宽基ETF份额）",
         (f"{st.get('etf_b20'):+.1f}% / 20日" if st.get("etf_b20") is not None
          else (f"待积累 {etf_cur.get('n')}/21 日（满 21 日才计入）" if etf_cur.get("n") else "取数失败")),
         "新浪 ETF 全表（份额=总市值÷价格）；攒够 20 日才计入，缺码或失败时这一维不计入"),
        ("总市值/GDP", _num(st.get("buffett"), "%.1f%%"),
         f"市值 {st.get('mktcap_yi')} 亿 / GDP {st.get('gdp_yi')} 亿（{st.get('gdp_d') or '年度值'}）"),
    ]
    st_html = "".join(
        f'<tr><td>{a}</td><td>{b}</td><td class="dim">{c}</td></tr>' for a, b, c in st_extra)

    # 波动层明细
    pcr = vol.get("pcr") or {}
    pcr_by = pcr.get("by") or {}
    pcr_txt = "、".join(f"{p} {v['vol']}" for p, v in pcr_by.items() if v.get("vol") is not None)
    pcr_scheme = "（官网仅 http 明文）" if pcr.get("scheme") == "http" else ""
    vol_rows = [
        ("广度（上涨家数占比）", _num(vol.get("breadth"), "%.2f%%"),
         f'涨 {vol.get("up")} / 跌 {vol.get("dn")} / 平 {vol.get("flat", 0)}',
         "&gt;80% 普涨 / &lt;20% 普跌；含平盘"),
        ("涨侧成交额占比", _num(vol.get("amt_up_ratio"), "%.2f%%"), "", "不看权重，只看钱"),
        ("额价差", _num(vol.get("spread"), "%+.2fpp"), "涨额占比−广度", "正=钱偏涨侧，负=钱偏跌侧"),
        ("阿姆士 TRIN", _num(vol.get("trin"), "%.3f"), "家数比÷金额比", "=1 正常，离 1 越远越极端"),
        ("成交额", _num(vol.get("amt"), "%.0f 亿"), "全市场", "跨年不可直接比"),
        ("量比", _num(vol.get("amt_ratio"), "%.2f"), "沪深300 ÷20日均额", "放量不含方向"),
        ("涨停 / 跌停", f'{vol.get("zt", "—")} / {vol.get("dt", "—")}',
         "按收盘涨停价（连板来自东财池）", "剔除 ST"),
        ("最高连板", _num(vol.get("max_lb"), "%d 板"), "", "赚钱效应的高度"),
        ("股指期权 PCR（量）", _num(pcr.get("pcr_vol"), "%.3f"), pcr_txt or "中金所",
         "认沽/认购；IO 大盘、MO 小盘分开看；ETF 期权 300/500 未打通" + pcr_scheme),
        ("期权 PCR（持仓量）", _num(pcr.get("pcr_oi"), "%.3f"), "", "量与仓是两个口径，别混"),
    ]
    vol_html = "".join(
        f'<tr><td>{a}</td><td>{b}</td><td class="dim">{c}</td><td class="dim">{d}</td></tr>'
        for a, b, c, d in vol_rows)

    head = (
        f'<h2>三层速览 · 环境 → 结构 → 波动'
        f'<span class="dim" style="font-weight:400">　环境管仓位、结构管方向、波动管当天真假；'
        f'环境层只给上限，不产生买卖信号</span>'
        + ('<span class="dim">（沿用上次）</span>' if layer.get("stale") else '')
        + '</h2>'
        f'<div class="grid">{"".join(cards)}</div>'
    )
    detail = (
        '<details class="fold"><summary>三层明细 · 口径 / 读数 / 阈值</summary>'
        '<div class="card detail">'
        '<div class="sub swipe">← 左右滑动看全表 →</div>'
        '<div class="k" style="margin-top:6px">环境层：慢变量，只回答「能不能出门」</div>'
        '<table><tr><th>指标</th><th>读数</th><th>来源</th><th>口径</th></tr>'
        f'{env_html}</table>'
        '<div class="k" style="margin-top:18px">结构层：中变量，只回答「往哪侧靠」（4 个独立维度）</div>'
        '<table><tr><th>维度</th><th>读数</th><th>判定</th><th>说明</th></tr>'
        f'{dim_html}</table>'
        '<table><tr><th>估值口径</th><th>读数</th><th>说明</th></tr>'
        f'{st_html}</table>'
        '<div class="k" style="margin-top:18px">波动层：快变量，只回答「今天涨得实不实」</div>'
        '<table><tr><th>指标</th><th>读数</th><th>备注</th><th>口径</th></tr>'
        f'{vol_html}</table>'
        '<div class="sub" style="margin-top:8px">'
        '<b>环境层已回测</b>（2019-01~2026-11，1907 个交易日，中证全指）：三数合成打分不成立'
        '（与未来 20 日收益相关 +0.05；固定阈值下均值递减但中位数/胜率不单调，换滚动分位后排序反转），'
        '所以只在 ERP 极端档给仓位上限，DR007 与利差只作描述。'
        '<br><b>结构层</b>：恒指这一维已回测并证伪（与未来 20 日相关 +0.04；恒指跌超 8% 后 A 股未来 20 日'
        '反而 +1.67%、胜率 70%），已降为「只显示、不计数」；估值与对冲两维尚无完整历史'
        '（期货历史接口未通），标注未回测；被动资金要等 ETF 份额攒满 21 个点（20 日变化）才计入。'
        f'<br><b>波动层不可回测</b>：广度 / 额价差 / 阿姆士 / 连板都要「每日全市场快照」，公开源只给当天；'
        f'本页自 2026-12-11 起每日自建，已有 {vh_n} 个交易日，满 20 日会多一张走势图，但仍太短、不能回测，别当仓位信号。'
        '三个读数同源于一张 2×2 表（涨家数·跌家数·涨额·跌额），只算一项证据。'
        '期权 PCR 目前是中金所<b>股指期权</b>（IO 沪深300 / HO 上证50 / MO 中证1000），'
        'ETF 期权（300/500）接口未打通（上交所 sqlId 动态加载、新浪旧接口已停）。'
        '</div></div></details>'
    )
    try:
        erp_fold = _erp_fold(env)
    except Exception:
        erp_fold = ""
    try:
        vol_fold = _vol_fold(p)
    except Exception:
        vol_fold = ""
    return head + erp_fold + vol_fold + detail

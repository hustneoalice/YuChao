"""数据源适配层：东财 clist / datacenter · 腾讯 qt+kline · 新浪资金流。

只取数、标准化输出，不碰库（写库在任务层）。字段口径全部自 1.0 原样移植：
  · 估值 f115=PE(TTM) f23=PB f20/f21=总/流通市值（元） f6=成交额（'-'=停牌）
    f26=上市日期 f100=东财行业（'-'=无分类）
  · 财务 RPT_LICO_FN_CPD（归母净利润/同比/加权ROE）+ RPT_DMSK_FN_BALANCE（负债率）
    + RPT_DMSK_FN_CASHFLOW（经营现金流）——按报告期全量分页，绝不能按股取
  · 腾讯 qt：[39] PE(TTM) 与东财同口径；[44]/[45] 市值单位亿；[37] 成交额万元
  · 腾讯 fqkline：不复权原始价（全系统统一入库基准，前复权在查询层派生）
  · 新浪 MoneyFlow：netamount=主力净流入(超大+大单)、r0/r1/r2/r3=四档
"""
from __future__ import annotations

import json
import re
import time
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from .http import get_json, get_json_hosts, get_text, sina_symbol, tx_symbol
from .normalize import normalize_rows

_CLIST_HOSTS = ("https://push2.eastmoney.com", "https://push2delay.eastmoney.com")
# K 线宿主：只有 push2his 提供 kline/get，push2 会回空 klines
_KLINE_HOSTS = ("https://push2his.eastmoney.com",) + _CLIST_HOSTS
_DATACENTER_HOSTS = ("https://datacenter-web.eastmoney.com", "https://data.eastmoney.com")

# 全市场 A 股（沪深主板/创业板/科创板/北交所）
_FS_SCOPE = "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048"
_VAL_FIELDS = "f12,f14,f115,f23,f20,f21,f6,f26,f100"
_PAGE_SIZE = 200
_MAX_PAGES = 60


def _num(v: Any) -> Optional[float]:
    if v in (None, "", "-"):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _parse_f26(v: Any) -> Optional[str]:
    """上市日期（东财以毫秒时间戳或日期串返回）。"""
    if v in (None, "", "-"):
        return None
    if isinstance(v, (int, float)):
        try:
            from datetime import datetime

            return datetime.fromtimestamp(float(v) / 1000).strftime("%Y-%m-%d")
        except Exception:
            return None
    s = str(v)[:10]
    return s if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s) else None


# ---------------------------------------------------------------------------
# 东财：估值快照（16:20 主车道）
# ---------------------------------------------------------------------------

def fetch_valuation_snapshot(progress=None, cancel=None) -> Tuple[
        Dict[str, Tuple], Dict[str, str], Dict[str, str], Dict[str, str]]:
    """全市场快照 → ({sym: (pe,pb,total_mv,circ_mv,amount)}, {sym: 上市日},
    {sym: 行业}, {sym: 名称})。

    顺带取回上市日期（新股 list_date 缺失补齐用）、f100 行业与简称
    （新股入池 = 名称+上市日+行业一次拿齐）——同一分页请求，零额外开销。
    """
    out: Dict[str, Tuple] = {}
    listed: Dict[str, str] = {}
    industries: Dict[str, str] = {}
    names: Dict[str, str] = {}
    page, total = 1, None
    while page <= _MAX_PAGES and (total is None or len(out) < total):
        params = {"pn": page, "pz": _PAGE_SIZE, "po": 0, "np": 1, "fltt": 2, "invt": 2,
                  "fid": "f12", "fs": _FS_SCOPE, "fields": _VAL_FIELDS}
        data = get_json_hosts("/api/qt/clist/get", params, _CLIST_HOSTS,
                              "https://quote.eastmoney.com/")
        d = data.get("data") or {}
        if total is None:
            total = int(d.get("total") or 0)
            _emit(progress, stage="采集估值快照", total=total, done=0,
                  message=f"全市场 {total} 个标的，每页 {_PAGE_SIZE} 条")
        diff = d.get("diff") or []
        if not diff:
            break
        for r in diff:
            sym = str(r.get("f12") or "").strip()
            if not (len(sym) == 6 and sym.isdigit()):
                continue
            out[sym] = (_num(r.get("f115")), _num(r.get("f23")),
                        _num(r.get("f20")), _num(r.get("f21")), _num(r.get("f6")))
            ld = _parse_f26(r.get("f26"))
            if ld:
                listed[sym] = ld
            ind = str(r.get("f100") or "").strip()
            if ind and ind != "-":            # 退市/无分类返回 '-'，不写
                industries[sym] = ind
            nm = str(r.get("f14") or "").strip()
            if nm:
                names[sym] = nm
        _emit(progress, done=len(out), total=total,
              log=f"估值快照 [{len(out)}/{total}] 第 {page} 页")
        if cancel and cancel():
            break
        page += 1
        time.sleep(0.12)                       # 限流礼貌间隔
    return out, listed, industries, names


# ---------------------------------------------------------------------------
# 腾讯 smartbox：联想兜底（新股未入池也能被搜到）
# ---------------------------------------------------------------------------

def search_suggest(q: str, limit: int = 8) -> List[Dict[str, str]]:
    """腾讯 smartbox 联想词 → [{symbol, name, market}]，只保留 A 股。

    本地 stock_universe 是慢变量（新股要等当天估值任务入池），搜索时用它
    兜底：命中的新股能立刻打开，晚上入池后再由本地库接管。
    """
    text = get_text("https://smartbox.gtimg.cn/s3/",
                    {"q": q, "t": "all", "c": "1"}, "https://gu.qq.com/",
                    timeout=3.0)
    m = re.search(r'v_hint="(.*)"', text)
    if not m or not m.group(1) or m.group(1) in ("N", ""):
        return []
    out: List[Dict[str, str]] = []
    for item in m.group(1).split("^"):
        parts = item.split("~")
        if len(parts) < 5:
            continue
        mkt, code, name, _py, cls = parts[0], parts[1], parts[2], parts[3], parts[4]
        if mkt not in ("sh", "sz", "bj") or not re.fullmatch(r"\d{6}", code):
            continue
        if not cls.startswith("GP-A"):        # GP-A / GP-A-KCB / GP-A-CYB
            continue
        try:                                   # 名称是 \uXXXX 转义（js 片段）
            nm = json.loads(f'"{name}"')
        except Exception:
            nm = name
        # py：腾讯自带的市场口径拼音缩写（长电科技 = cdkj），供搜索排序复用
        out.append({"symbol": code, "name": nm, "market": mkt.upper(), "py": _py.lower()})
        if len(out) >= limit:
            break
    return out


def search_suggest_em(q: str, limit: int = 8) -> List[Dict[str, str]]:
    """东财联想 → [{symbol, name, market, py}]，只保留 A 股。

    腾讯联想只认当前简称，**曾用名/旧简称搜不到**（「易华录」已改名 *ST易录、
    「际华集团」已改名 ST际华），东财这条能命中旧名，作为腾讯的补充。
    """
    text = get_text("https://searchapi.eastmoney.com/api/suggest/get",
                    {"input": q, "type": "14", "count": str(max(1, limit))},
                    "https://www.eastmoney.com/", timeout=3.0)
    try:
        data = ((json.loads(text) or {}).get("QuotationCodeTable") or {}).get("Data") or []
    except Exception:
        return []
    out: List[Dict[str, str]] = []
    for d in data:
        code = str(d.get("Code") or "")
        if str(d.get("Classify") or "") != "AStock" or not re.fullmatch(r"\d{6}", code):
            continue
        name = str(d.get("Name") or "").strip()
        if not name:
            continue
        label = str(d.get("SecurityTypeName") or "")     # 沪A / 深A / 京A
        if label.startswith("沪"):
            mkt = "SH"
        elif label.startswith("京"):
            mkt = "BJ"
        elif label.startswith("深"):
            mkt = "SZ"
        else:
            mkt = "SH" if code[0] == "6" else ("BJ" if code[0] in "489" else "SZ")
        out.append({"symbol": code, "name": name, "market": mkt,
                    "py": str(d.get("PinYin") or "").lower()})
        if len(out) >= limit:
            break
    return out


# ---------------------------------------------------------------------------
# 东财：板块快照（15:35，行业 t:2 / 概念 t:3）+ 概念成分映射
# ---------------------------------------------------------------------------

def fetch_sector_snapshot(board_type: str = "industry",
                          progress=None, cancel=None) -> List[Dict[str, Any]]:
    """东财板块清单（fs=m:90+t:2 行业 / t:3 概念）→ [{industry, code, close,
    pct_change, up_count, down_count, leader, leader_change}]。"""
    out: List[Dict[str, Any]] = []
    fs = f"m:90+t:{'2' if board_type == 'industry' else '3'}"
    page, total = 1, None
    while page <= 10 and (total is None or len(out) < total):
        params = {"pn": page, "pz": 100, "po": 0, "np": 1, "fltt": 2, "invt": 2,
                  "fid": "f3", "fs": fs,
                  "fields": "f12,f14,f2,f3,f104,f105,f128,f136"}
        data = get_json_hosts("/api/qt/clist/get", params, _CLIST_HOSTS,
                              "https://quote.eastmoney.com/")
        d = data.get("data") or {}
        if total is None:
            total = int(d.get("total") or 0)
        diff = d.get("diff") or []
        if not diff:
            break
        for r in diff:
            name = str(r.get("f14") or "").strip()
            if not name or name == "-":
                continue
            out.append({
                "industry": name,
                "code": str(r.get("f12") or ""),
                "close": _num(r.get("f2")),
                "pct_change": _num(r.get("f3")),
                "up_count": int(r["f104"]) if _num(r.get("f104")) is not None else None,
                "down_count": int(r["f105"]) if _num(r.get("f105")) is not None else None,
                "leader": str(r.get("f128") or "") or None,
                "leader_change": _num(r.get("f136")),
            })
        _emit(progress, done=len(out), total=total, log=f"板块快照 [{len(out)}/{total}]")
        if cancel and cancel():
            break
        page += 1
        time.sleep(0.12)
    return out


def fetch_board_members(bk_code: str, progress=None, cancel=None) -> List[Dict[str, Any]]:
    """东财板块成分股清单（fs=b:BKxxxx 翻页）→ [{symbol, stock_name}]。

    概念板块成分的唯一来源——f100 只给行业标签，概念归属必须逐板块拉。
    """
    out: List[Dict[str, Any]] = []
    page, total = 1, None
    while page <= 40 and (total is None or len(out) < total):
        params = {"pn": page, "pz": 100, "po": 0, "np": 1, "fltt": 2, "invt": 2,
                  "fid": "f12", "fs": f"b:{bk_code}", "fields": "f12,f14"}
        data = get_json_hosts("/api/qt/clist/get", params, _CLIST_HOSTS,
                              "https://quote.eastmoney.com/")
        d = data.get("data") or {}
        if total is None:
            total = int(d.get("total") or 0)
        diff = d.get("diff") or []
        if not diff:
            break
        for r in diff:
            sym = str(r.get("f12") or "").strip()
            if sym:
                out.append({"symbol": sym,
                            "stock_name": str(r.get("f14") or "").strip()})
        _emit(progress, done=len(out), total=total,
              log=f"成分映射 {bk_code} [{len(out)}/{total}]")
        if cancel and cancel():
            break
        page += 1
        time.sleep(0.12)
    return out


# ---------------------------------------------------------------------------
# 东财数据中心：财务（17:30，按报告期）
# ---------------------------------------------------------------------------

def fetch_financial_period(period: str) -> List[Tuple]:
    """业绩报表 → [(symbol, report_date, net_profit, yoy, roe)]。"""
    rows: List[Tuple] = []
    page, total = 1, None
    while page <= 200 and (total is None or len(rows) < total):
        params = {"reportName": "RPT_LICO_FN_CPD",
                  "columns": "SECURITY_CODE,PARENT_NETPROFIT,SJLTZ,WEIGHTAVG_ROE",
                  "pageSize": 500, "pageNumber": page,
                  "filter": f"(REPORTDATE='{period}')"}
        data = get_json_hosts("/api/data/v1/get", params, _DATACENTER_HOSTS,
                              "https://data.eastmoney.com/", timeout=25)
        res = data.get("result") or {}
        if total is None:
            total = int(res.get("count") or 0)
            if total == 0:
                return []
        chunk = res.get("data") or []
        if not chunk:
            break
        for k in chunk:
            sym = str(k.get("SECURITY_CODE") or "").strip()
            if not (len(sym) == 6 and sym.isdigit()):
                continue
            rows.append((sym, period, _num(k.get("PARENT_NETPROFIT")),
                         _num(k.get("SJLTZ")), _num(k.get("WEIGHTAVG_ROE"))))
        page += 1
        time.sleep(0.15)
    return rows


def fetch_financial_extras(period: str) -> Dict[str, Tuple[Optional[float], Optional[float]]]:
    """按期取负债率与经营现金流 → {symbol: (debt_ratio, operating_cashflow)}。

    必须按期取（一期 ~12 次分页），按股取要 5500+ 次请求（1.0 教训）。"""
    out: Dict[str, Tuple[Optional[float], Optional[float]]] = {}

    def _all(report: str, columns: str):
        rows: List[Dict[str, Any]] = []
        page, total = 1, None
        while page <= 200 and (total is None or len(rows) < total):
            params = {"reportName": report, "columns": columns,
                      "pageSize": 500, "pageNumber": page,
                      "filter": f"(REPORT_DATE='{period}')"}
            data = get_json_hosts("/api/data/v1/get", params, _DATACENTER_HOSTS,
                                  "https://data.eastmoney.com/", timeout=25)
            res = data.get("result") or {}
            if total is None:
                total = int(res.get("count") or 0)
                if total == 0:
                    return rows
            chunk = res.get("data") or []
            if not chunk:
                break
            rows.extend(chunk)
            page += 1
            time.sleep(0.15)
        return rows

    for r in _all("RPT_DMSK_FN_BALANCE", "SECURITY_CODE,DEBT_ASSET_RATIO"):
        sym = str(r.get("SECURITY_CODE") or "").strip()
        if len(sym) == 6 and sym.isdigit():
            out[sym] = (_num(r.get("DEBT_ASSET_RATIO")), None)
    for r in _all("RPT_DMSK_FN_CASHFLOW", "SECURITY_CODE,NETCASH_OPERATE"):
        sym = str(r.get("SECURITY_CODE") or "").strip()
        if not (len(sym) == 6 and sym.isdigit()):
            continue
        prev = out.get(sym) or (None, None)
        out[sym] = (prev[0], _num(r.get("NETCASH_OPERATE")))
    return out


# ---------------------------------------------------------------------------
# 腾讯：qt 批量报价（行情快照 16:00 / 估值备用车道）
# ---------------------------------------------------------------------------

_QT_BATCH = 60


def fetch_qt_batch(codes: List[str], progress=None, cancel=None) -> Dict[str, Tuple]:
    """腾讯 qt 批量报价 → {sym: (name, price, pe, pb, total_mv, circ_mv, amount, turnover)}。

    字段口径（1.0 实测对齐）：[1]名称 [3]现价 [37]成交额(万元) [38]换手率
    [39]PE(TTM) [44]流通市值(亿) [45]总市值(亿) [46]PB。市值/成交额换算成元后
    与东财对齐。"""
    out: Dict[str, Tuple] = {}
    from .http import tx_symbol           # 裸码 → sh/sz/bj 前缀（腾讯丢弃裸码请求）
    total = len(codes)
    for i in range(0, total, _QT_BATCH):
        chunk = codes[i:i + _QT_BATCH]
        prefixed = [c for c in (tx_symbol(s) for s in chunk) if c]
        if not prefixed:
            continue
        url = f"https://qt.gtimg.cn/q={','.join(prefixed)}"
        resp = _get_text(url)
        for m in re.finditer(r'v_(?:sh|sz|bj)(\d{6})="([^"]*)"', resp):
            sym, payload = m.group(1), m.group(2).split("~")
            if len(payload) <= 46:
                continue
            name = payload[1]
            price = _num(payload[3])
            pe = _num(payload[39])
            pb = _num(payload[46])
            total_mv = _num(payload[45])
            circ_mv = _num(payload[44])
            amt = _num(payload[37]) if len(payload) > 37 else None
            turn = _num(payload[38]) if len(payload) > 38 else None
            out[sym] = (name, price, pe, pb,
                        total_mv * 1e8 if total_mv is not None else None,
                        circ_mv * 1e8 if circ_mv is not None else None,
                        (amt * 1e4) if amt else None, turn)
        _emit(progress, done=min(i + _QT_BATCH, total), total=total,
              log=f"腾讯报价 [{min(i + _QT_BATCH, total)}/{total}]")
        if cancel and cancel():
            break
        time.sleep(0.12)
    return out


def fetch_qt_snapshot(codes: List[str], progress=None, cancel=None, expected_date=None,
                      with_date: bool = False, with_time: bool = False) -> Dict[str, Tuple]:
    """腾讯 qt 全字段快照 → {sym: 快照元组}（全景大页 market_snapshot 专用）。

    字段口径（qt payload 下标实测）：[3]现价 [4]昨收 [5]今开 [6]成交量(手)
    [7]外盘 [8]内盘 [9][10]买一价量 [19][20]卖一价量 [31]涨跌 [32]涨跌%
    [33]最高 [34]最低 [37]成交额(万元) [38]换手% [43]振幅% [44]流通市值(亿)
    [45]总市值(亿) [47]涨停价 [48]跌停价 [49]量比。返回元组顺序 =
    (name, current, change_amount, change_rate, open, high, low, pre_close,
     up_limit, down_limit, volume, amount, turnover_rate, vol_ratio,
     amplitude, bid1, bid1_vol, ask1, ask1_vol, outer_vol, inner_vol,
     market_value, circ_value)。with_date=True 时末尾追加快照归属日
    （YYYY-MM-DD，来自 p[30] 时间戳；解析失败为 None）。
    with_time=True 时再追加完整报价时间 YYYY-MM-DD HH:MM:SS（用于实时监控新鲜度校验）。
    指数同样适用（涨跌停/换手等为空，写入侧按 kind 兜底 0）。"""
    out: Dict[str, Tuple] = {}
    from .http import tx_symbol
    total = len(codes)
    for i in range(0, total, _QT_BATCH):
        chunk = codes[i:i + _QT_BATCH]
        prefixed = [c for c in (tx_symbol(s) for s in chunk) if c]
        if not prefixed:
            continue
        url = f"https://qt.gtimg.cn/q={','.join(prefixed)}"
        resp = _get_text(url)
        for m in re.finditer(r'v_(sh|sz|bj)(\d{6})="([^"]*)"', resp):
            pfx, num, payload = m.group(1), m.group(2), m.group(3).split("~")
            sym = f"{num}.{pfx.upper()}"      # 完整码键：上证指数 000001.SH 与
            p = payload                        # 平安银行 000001.SZ 裸码冲突必须区分
            if len(p) <= 49:
                continue
            if expected_date is not None:
                timestamp = p[30]
                quote_day = f"{timestamp[:4]}-{timestamp[4:6]}-{timestamp[6:8]}" if len(timestamp)>=8 and timestamp[:8].isdigit() else None
                if quote_day != str(expected_date):
                    continue
            price = _num(p[3])
            if not price:
                continue
            chg = _num(p[31])
            chg_pct = _num(p[32])
            amt = _num(p[37])
            total_mv = _num(p[45])
            circ_mv = _num(p[44])
            row = (
                p[1], price, chg, chg_pct,
                _num(p[5]), _num(p[33]), _num(p[34]), _num(p[4]),
                _num(p[47]), _num(p[48]),
                _num(p[6]),
                (amt * 1e4) if amt else 0.0,
                _num(p[38]) or 0.0, _num(p[49]) or 0.0, _num(p[43]) or 0.0,
                _num(p[9]), _num(p[10]), _num(p[19]), _num(p[20]),
                _num(p[7]) or 0.0, _num(p[8]) or 0.0,
                total_mv * 1e8 if total_mv else None,
                circ_mv * 1e8 if circ_mv else None,
            )
            if with_date:
                ts = p[30] if len(p) > 30 else ""
                qd = (f"{ts[:4]}-{ts[4:6]}-{ts[6:8]}"
                      if len(ts) >= 8 and ts[:8].isdigit() else None)
                row = row + (qd,)
            if with_time:
                ts = p[30]
                qt = (f"{ts[:4]}-{ts[4:6]}-{ts[6:8]} {ts[8:10]}:{ts[10:12]}:{ts[12:14]}"
                      if len(ts) == 14 and ts.isdigit() else None)
                row = row + (qt,)
            out[sym] = row
        _emit(progress, done=min(i + _QT_BATCH, total), total=total,
              log=f"快照 [{min(i + _QT_BATCH, total)}/{total}]")
        if cancel and cancel():
            break
        time.sleep(0.12)
    return out


def _get_text(url: str) -> str:
    from .http import client, _UA

    r = client.get(url, headers={"User-Agent": _UA}, timeout=15.0)
    r.raise_for_status()
    r.encoding = "gbk"                          # 腾讯 qt 固定 GBK
    return r.text


# ---------------------------------------------------------------------------
# 东财：日 K 线（17:00 增量主车道，不复权）· 腾讯 fqkline 备用
# ---------------------------------------------------------------------------

def fetch_kline_em(code: str, count: int = 3000, fqt: int = 0) -> List[Dict[str, Any]]:
    """东财 push2his 日线（fqt=0 不复权）→ [{t,o,h,l,c,v,amount,pct_chg,turnover}]。

    一次请求带回 amount/pct_chg/turnover（腾讯车道只有价量），增量行不留空。
    v 原始为手，换算在 normalize_rows 单点（em 声明：手，含指数/ETF）。
    fqt=1 前复权 / fqt=2 后复权：仅场内基金复权因子反推用（见 adjust_factor）。"""
    from .http import market_prefix, pure_of

    s = pure_of(code)
    mkt = market_prefix(s)
    secid = f"{'1' if mkt == 'sh' else '0'}.{s}"
    params = {
        "secid": secid, "klt": 101, "fqt": fqt,
        "beg": "0", "end": "20500101", "lmt": max(count, 120),
        "fields1": "f1,f2,f3,f4,f5,f6",
        "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
    }
    # K 线只由 push2his 提供，push2/push2delay（行情列表宿主）会回 data.klines=[]
    data = get_json_hosts("/api/qt/stock/kline/get", params, _KLINE_HOSTS,
                          "https://quote.eastmoney.com/", timeout=15)
    d = data.get("data") or {}
    klines = d.get("klines") or []
    raw = []
    for k in klines:
        p = str(k).split(",")
        if len(p) < 7:
            continue
        raw.append({
            "t": p[0][:10],
            "o": p[1], "c": p[2], "h": p[3], "l": p[4],
            "v": p[5],                                # 手，normalize 单点换算
            "amount": p[6],
            "pct_chg": p[8] if len(p) > 8 else None,
            "turnover_rate": p[10] if len(p) > 10 else None,
        })
    rows, _ = normalize_rows(raw, "em")               # 出口收口+自证纠偏
    return rows


def fetch_kline_tx(code: str, count: int = 3200, fqt: str = "",
                   end: str | None = None) -> List[Dict[str, Any]]:
    """腾讯 fqkline 日线（不复权原始价）→ [{t,o,h,l,c,v,amount,...}]（主车道）。

    end 非空时只取截至该日（含）的单页，供调用方按日期往回翻页（前复权序列
    单页根数有另一条硬顶，长历史必须翻页）。

    单车道内 4 个域名轮换（1.0 kline_lanes 教训：单端点被 WAF 拦会让全市场
    增量「跑得飞快但一个都写不进去」）。v 换算成股：科创板（688/689）腾讯
    原始即股，其余为手 ×100；amount 腾讯不返回，写 None（涨跌幅由写库侧按
    前收盘补算）。

    单次请求根数有硬顶：count=2000 正常，2500+ 源站返回
    `{"code":0,"msg":"param error","data":[]}`（data 此时是 **list 不是 dict**，
    直接 .get 会抛 AttributeError 被误记成车道故障）。深回补按日期区间
    **从今天往回翻页**，接口的 end 生效、start 被忽略（实测
    `sh600519,day,2023-01-01,2024-01-01,800,` 返回截至 2023-12-29 的 800 根）。
    """
    from .http import pure_of          # 局部导入避免环（fetch_kline_em 同款）
    tx = tx_symbol(code)
    if not tx:
        return []
    klines: list = []
    if end:
        klines = _tx_raw_bars(tx, end, min(count, _TX_MAX_PAGE), fqt)
    elif count <= _TX_MAX_PAGE:
        klines = _tx_raw_bars(tx, None, count, fqt)
    else:
        klines = _tx_paged_bars(tx, count, fqt)
    return _tx_rows(pure_of(code), klines)


#: 腾讯单次请求根数硬顶（实测 2500 起 param error；留 2000 安全边际）
_TX_MAX_PAGE = 2000
_TX_MAX_PAGES = 12


def _tx_raw_bars(tx: str, end: str | None, count: int, fqt: str = "") -> list:
    """打一次腾讯日线，返回原始 bar 列表；end 为空 = 取最近 count 根。

    fqt="" 不复权 · "qfq" 前复权 · "hfq" 后复权（仅 fqkline/newfqkline 端点
    支持；不支持 fq 的端点会回空，按失败轮换到下一个）。4 端点轮换（WAF 只拦
    特定路径），全部失败才抛；param error 的 list 结构显式识别，避免旧代码
    .get() 崩成 AttributeError。
    """
    param = (f"{tx},day,,{end},{count},{fqt}" if end
             else f"{tx},day,,,{count},{fqt}")
    key = f"{fqt}day" if fqt else "day"
    failures: list[str] = []
    for url, ref in _TX_KLINE_ENDPOINTS:
        if fqt and "fqkline" not in url:      # kline/kline 不认复权参数，会静默回裸价
            continue
        try:
            data = get_json(url, {"param": param}, ref, timeout=10)
        except Exception as e:
            failures.append(f"{url.split('/')[2]}:{type(e).__name__}")
            continue
        body = data.get("data") if isinstance(data, dict) else None
        if isinstance(body, list):
            failures.append(f"{url.split('/')[2]}:param error(count={count})")
            continue
        node = (body or {}).get(tx) or {}
        bars = node.get(key) or []
        if bars:
            return bars
        if fqt and node.get("day"):
            return []        # 只有裸价、没有 *_day 复权键：源站没有该品种复权序列
        failures.append(f"{url.split('/')[2]}:空数据")
    raise RuntimeError("腾讯 K 线全部端点不可用（" + "；".join(failures) + "）")


def _tx_paged_bars(tx: str, count: int, fqt: str = "") -> list:
    """按日期区间往回翻页取深度历史（去重后按时间升序）。

    前复权（fqt=qfq）单页硬顶只有 640 根（复权端点另一条限制），因此页数上限
    放到 12；翻到上市日之前源站回空，属正常结束而非故障。
    """
    got: list = []
    seen: set = set()
    window_end = date.today()
    for _ in range(_TX_MAX_PAGES):
        try:
            page = _tx_raw_bars(tx, window_end.isoformat(), _TX_MAX_PAGE, fqt)
        except RuntimeError:
            if not got:          # 首屏就取不到 = 端点整体不可用，向上抛
                raise
            break                # 已翻过上市日，源站回空
        for k in page:
            if isinstance(k, list) and k and str(k[0]) not in seen:
                seen.add(str(k[0]))
                got.append(k)
        if len(got) >= count or not page:
            break
        earliest = min(str(k[0])[:10] for k in page)
        try:
            window_end = datetime.strptime(earliest, "%Y-%m-%d").date() - timedelta(days=1)
        except ValueError:
            break
        if window_end <= date(2000, 1, 1):
            break
    got.sort(key=lambda k: str(k[0]))
    return got


#: 腾讯 K 线端点池（1.0 kline_lanes 同款四个域名；第一个走代理域名优先试）
_TX_KLINE_ENDPOINTS = (
    ("https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get",
     "https://gu.qq.com/"),
    ("https://web.ifzq.gtimg.cn/appstock/app/kline/kline", "https://gu.qq.com/"),
    ("https://ifzq.gtimg.cn/appstock/app/kline/kline", "https://gu.qq.com/"),
    ("https://web.ifzq.gtimg.cn/appstock/app/fqkline/get", "https://gu.qq.com/"),
)


def _tx_rows(pure: str, klines: list) -> List[Dict[str, Any]]:
    """腾讯 klines 数组 → 统一行。单位先验（科创板即股/其余手）在 normalize
    单点声明，这里只提原始字段。"""
    raw = [{"t": str(k[0])[:10], "o": k[1], "c": k[2], "h": k[3], "l": k[4],
            "v": k[5], "amount": None, "pct_chg": None, "turnover_rate": None}
           for k in klines if len(k) >= 6]
    rows, _ = normalize_rows(raw, "tx",
                             sci=pure.startswith(("688", "689")))
    return rows


def fetch_kline_sina(symbol: str, count: int = 3000) -> List[Dict[str, Any]]:
    """新浪日线（scale=240 即日线，不复权原始价）→ 统一行（第二车道）。

    1.0 实测：与腾讯互为备份（腾讯被 WAF 拦时全靠它兜住）；datalen=6000
    一次可回到 2001 年；volume 单位为股（与库内一致）；**不返回成交额**
    （amount 置 None，与腾讯 6 字段端点行为一致）；仅支持 sh/sz（北交所
    无数据，自然落到下一车道）。"""
    from .http import sina_symbol
    daima = sina_symbol(symbol)
    if not daima:
        return []
    data = get_json("https://money.finance.sina.com.cn/quotes_service/api/"
                    "json_v2.php/CN_MarketData.getKLineData",
                    {"symbol": daima, "scale": "240", "ma": "no",
                     "datalen": str(max(1, min(int(count), 6000)))},
                    "https://finance.sina.com.cn/", timeout=12)
    rows: List[Dict[str, Any]] = []
    for k in data or []:
        try:
            rows.append({
                "t": str(k["day"])[:10],
                "o": k["open"], "c": k["close"],
                "h": k["high"], "l": k["low"],
                "v": k.get("volume") or 0,            # 股，normalize 单点收口
                "amount": None, "pct_chg": None, "turnover_rate": None,
            })
        except (KeyError, TypeError, ValueError):
            continue
    rows, _ = normalize_rows(rows, "sina")
    return rows


# ---------------------------------------------------------------------------
# 新浪：个股资金流（16:30 唯一写入路径）
# ---------------------------------------------------------------------------

_SINA_FF_URL = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/"
                "json_v2.php/MoneyFlow.ssl_qsfx_lscjfb")


def fetch_fund_flow_sina(symbol: str, days: int = 5,
                         strict: bool = False) -> Optional[List[Dict]]:
    """新浪逐只资金流 → [{date, main_net, super_net, large_net, mid_net, small_net}]。

    字段映射（1.0 定案）：netamount=主力净流入（超大+大单合计），
    r0/r1/r2/r3=超大/大/中/小单。指数无此数据（接口只覆盖个股）。

    strict=True：异常上抛给调用方计失败。默认吞异常返回 None，调用方
    分不清「限流/断连」和「该标的没有数据」，失败数会永远是 0。
    """
    daima = sina_symbol(symbol)
    if not daima:
        return None
    try:
        r = get_json(_SINA_FF_URL,
                     {"page": "1", "num": str(days), "sort": "opendate",
                      "asc": "0", "daima": daima},
                     "https://finance.sina.com.cn/", timeout=10)
        if not r:
            return None
        result = []
        for item in r:
            try:
                result.append({
                    "date": item["opendate"],
                    "main_net": float(item.get("netamount", 0) or 0),
                    "super_net": float(item.get("r0_net", 0) or 0),
                    "large_net": float(item.get("r1_net", 0) or 0),
                    "mid_net": float(item.get("r2_net", 0) or 0),
                    "small_net": float(item.get("r3_net", 0) or 0),
                })
            except (KeyError, ValueError, TypeError):
                continue
        return result or None
    except Exception:
        if strict:
            raise
        return None


def _emit(progress, **fields):
    if progress:
        progress(**fields)


# ---------------------------------------------------------------------------
# 东财：场内基金清单（MK0021-24 ETF 四类，fund_universe 日级同步）
# ---------------------------------------------------------------------------

def fetch_etf_list(progress=None, cancel=None) -> List[Dict[str, str]]:
    """东财场内 ETF 清单（fs=b:MK0021..24，实测 1655 只）→ [{symbol, name, market}]。
    f13: 1=SH / 0=SZ；裸码入 fund_universe（行情走 qt 快照 kind='fund'）。"""
    out: List[Dict[str, str]] = []
    page, total = 1, None
    while page <= 30 and (total is None or len(out) < total):
        params = {"pn": page, "pz": 100, "po": 0, "np": 1, "fltt": 2, "invt": 2,
                  "fid": "f12", "fs": "b:MK0021,b:MK0022,b:MK0023,b:MK0024",
                  "fields": "f12,f13,f14"}
        data = get_json_hosts("/api/qt/clist/get", params, _CLIST_HOSTS,
                              "https://quote.eastmoney.com/")
        d = data.get("data") or {}
        if total is None:
            total = int(d.get("total") or 0)
        diff = d.get("diff") or []
        if not diff:
            break
        for r in diff:
            sym = str(r.get("f12") or "").strip()
            if len(sym) == 6 and sym.isdigit():
                out.append({"symbol": sym,
                            "name": str(r.get("f14") or "").strip(),
                            "market": "SH" if str(r.get("f13")) == "1" else "SZ"})
        _emit(progress, done=len(out), total=total, log=f"ETF 清单 [{len(out)}/{total}]")
        if cancel and cancel():
            break
        page += 1
        time.sleep(0.12)
    return out


# ---------------------------------------------------------------------------
# 新浪：场内基金清单（ETF + LOF + REIT/封闭，fund_universe 日级同步）
# ---------------------------------------------------------------------------
_SINA_HQ_NODE = ("https://vip.stock.finance.sina.com.cn"
                 "/quotes_service/api/json_v2.php/Market_Center.getHQNodeData")
_SINA_FUND_NODES = ("etf_hq_fund", "lof_hq_fund", "close_fund")
_SINA_FUND_REFERER = "https://vip.stock.finance.sina.com.cn/"
_JS_KEY_RE = re.compile(r'([{,])\s*([A-Za-z_][A-Za-z0-9_]*)\s*:')


def _parse_js_array(text: str) -> Any:
    """新浪行情节点返回键名不带引号的 JS 数组：先按 JSON 解，失败再补引号。"""
    text = (text or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return json.loads(_JS_KEY_RE.sub(r'\1"\2":', text))


def fetch_fund_list(progress=None, cancel=None) -> List[Dict[str, str]]:
    """新浪场内基金清单（ETF+LOF+REIT/封闭，实测 2168 只）→ [{symbol, name, market}]。

    东财 clist 被封后的等价源：节点 etf_hq_fund / lof_hq_fund / close_fund 按
    symbol 升序全量；crefund（场外）返回 sys_auth 假数据，不采。
    """
    from .http import client, _UA, market_prefix

    out: Dict[str, Dict[str, str]] = {}
    for node in _SINA_FUND_NODES:
        page = 1
        while page <= 50:
            params = {"page": page, "num": 80, "sort": "symbol", "asc": 1,
                      "node": node, "symbol": "", "_s_r_a": "page"}
            try:
                r = client.get(_SINA_HQ_NODE, params=params,
                               headers={"User-Agent": _UA,
                                        "Referer": _SINA_FUND_REFERER,
                                        "Accept": "*/*"},
                               timeout=15.0)
                r.raise_for_status()
                rows = _parse_js_array(r.text)
            except Exception as e:
                raise RuntimeError(
                    f"新浪基金节点 {node} 第 {page} 页失败（{type(e).__name__}）") from e
            if not rows:
                break
            for it in rows:
                it = it or {}
                sym = str(it.get("symbol") or "").strip().lower()
                name = str(it.get("name") or "").strip()
                code = sym[2:] if sym[:2] in ("sh", "sz") \
                    else str(it.get("code") or "").strip()
                if not re.fullmatch(r"\d{6}", code) or not name:
                    continue
                if "FAILED" in name or "sys_auth" in name:
                    continue
                market = sym[:2].upper() if sym[:2] in ("sh", "sz") else ""
                if not market:
                    try:
                        market = market_prefix(code).upper()
                    except ValueError:
                        continue
                if market not in ("SH", "SZ"):
                    continue
                out.setdefault(code, {"symbol": code, "name": name,
                                      "market": market})
            _emit(progress, done=len(out), total=None,
                  log=f"基金清单 [{len(out)}]")
            if cancel and cancel():
                break
            page += 1
            time.sleep(0.2)
    return [out[k] for k in sorted(out)]

"""宽基/红利 + 行业主题 ETF · 10% 涨跌逻辑量化（与前端「涨跌统计」卡同一口径）。

名单分五组（前端 tab）：饭钱 33 只宽基/红利、菜钱 29 只行业/主题、酒钱 8 只行业/主题，
外加央企100（000927）与中证央企（000926）的最新成分股，随指数样本半年调整自动同步。

口径来源：`frontend/src/updown-stats.ts`（行情页右列「涨跌统计」卡 + 主图波段线段）。

- 拐点取「日内最高 / 最低价」所在的那根 K 线；上一段的终点与下一段起点是同一个
  拐点、同一个价。
- 有效阈值 10%：低点 → 高点涨 >10% 才算一段有效上涨；回落到 10% 才确认转跌，
  否则原上涨段继续延伸、起点不变（**没超过 10% 就不否定原逻辑**）。下跌同理。
- 8%~10% 的回撤 / 反弹记为「无效线段」（灰色），说明趋势为何继续。
- 同日也算：单根 K 线内低点→高点（或高点→低点）走满 10% 同样算一段；
  日内先后按开收盘方向还原（收盘 ≥ 开盘 = 先低后高）。
- K 线一律用**前复权**（qfq）：分红除权造成的价格缺口不算跌，波段百分比才可比。

数据来自腾讯日线（`sources.fetch_kline_tx`，本机可用；东财 push2his 目前被掐），
实时价与今日涨跌来自腾讯 qt 快照。结果缓存到 `data/etf_updown.json`：
日线按「数据日」缓存 6 小时，实时报价缓存 60 秒，页面刷新不会每次都打 33 次 HTTP。

指数成分 tab 的日线同样取腾讯（单页 800 根 ≈ 3 年），不走本地 DuckDB——
000926 有 445 只成分，逐只扫全历史会让进程常驻内存多出 600MB；算好的行
缓存到 `data/etf_index.json`，重启后先读盘，省掉重算等待。
"""
from __future__ import annotations

import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import httpx

from ..config import settings
from ..updater.collectors import sources
from .repo.market import dkx_state
from .ta import macd_series

logger = logging.getLogger("yuchao.etf")

UD_VALID = 0.10        # 有效波段阈值（与前端 UD_VALID 一致）
UD_NEAR = 0.08         # 8%~10% 记无效线段（灰色）

#: 用户名单·饭钱（两页截图 1~33，顺序与简称严格照截图）：
#: (代码, 名单简称, 全称) —— 简称沿用截图，全称取东财/腾讯口径
RICE: tuple[tuple[str, str, str], ...] = (
    ("510210", "综指ETF", "上证指数ETF富国"),
    ("510760", "上证ETF", "上证指数ETF国泰"),
    ("510300", "300ETF", "沪深300ETF华泰柏瑞"),
    ("159919", "沪深300", "沪深300ETF嘉实"),
    ("510330", "华夏300", "沪深300ETF华夏"),
    ("510310", "HS300ETF", "沪深300ETF易方达"),
    ("510050", "50ETF", "上证50ETF华夏"),
    ("159351", "A500中证", "A500ETF嘉实"),
    ("159901", "深100ETF", "深证100ETF易方达"),
    ("159338", "中证A500", "中证A500ETF国泰"),
    ("510500", "500ETF", "中证500ETF南方"),
    ("159922", "CSI500", "中证500ETF嘉实"),
    ("512100", "1000ETF", "中证1000ETF南方"),
    ("159845", "中证1000", "中证1000ETF华夏"),
    ("159915", "创业板", "创业板ETF易方达"),
    ("159952", "创业ETF", "创业板ETF广发"),
    ("159682", "创业五零", "创业板50ETF景顺"),
    ("159949", "创业板50", "创业板50ETF华安"),
    ("588080", "科创板50", "科创50ETF易方达"),
    ("588000", "科创50", "科创50ETF华夏"),
    ("588050", "科创ETF", "科创50ETF工银"),
    ("588090", "科创板", "科创50ETF华泰柏瑞"),
    ("588060", "上证科创", "科创50ETF广发"),
    ("588030", "科创指基", "科创100ETF博时"),
    ("588190", "科创100", "科创100ETF银华"),
    ("588290", "芯片科创", "科创芯片ETF华安"),
    ("588200", "科创芯片", "科创芯片ETF嘉实"),
    ("515080", "中证红利", "中证红利ETF招商"),
    ("510880", "红利ETF", "红利ETF华泰柏瑞"),
    ("512890", "红利低波", "红利低波ETF华泰柏瑞"),
    ("510720", "红利国泰", "红利国企ETF国泰"),
    ("515300", "红利300", "300红利低波ETF嘉实"),
    ("515180", "100红利", "红利ETF易方达"),
)

#: 用户名单·菜钱（自选股「菜钱」标签页截图 1~29，行业/主题 ETF）：
VEG: tuple[tuple[str, str, str], ...] = (
    ("562800", "稀有金属", "稀有金属ETF嘉实"),
    ("512070", "证券保险", "证券保险ETF易方达"),
    ("515210", "钢铁ETF", "钢铁ETF国泰"),
    ("159870", "化工ETF", "化工ETF鹏华"),
    ("159766", "旅游ETF", "旅游ETF富国"),
    ("159667", "工业母机", "工业母机ETF国泰"),
    ("159865", "养殖ETF", "养殖ETF国泰"),
    ("159825", "农业ETF", "农业ETF富国"),
    ("516780", "稀土ETF", "稀土ETF华泰柏瑞"),
    ("159755", "电池ETF", "电池ETF广发"),
    ("516510", "云计算", "云计算ETF易方达"),
    ("516160", "新能源", "新能源ETF南方"),
    ("159611", "电力ETF", "电力ETF广发"),
    ("512980", "传媒ETF", "传媒ETF广发"),
    ("512400", "有色ETF", "有色金属ETF南方"),
    ("515170", "食品饮料", "食品饮料ETF华夏"),
    ("159928", "消费ETF", "消费ETF汇添富"),
    ("512690", "酒ETF", "酒ETF鹏华"),
    ("512880", "证券ETF", "证券ETF国泰"),
    ("159995", "芯片ETF", "芯片ETF华夏"),
    ("512480", "半导体", "半导体ETF国联安"),
    ("515050", "5GETF", "5GETF华夏"),
    ("515880", "通信ETF", "通信ETF国泰"),
    ("159852", "软件ETF", "软件ETF嘉实"),
    ("515220", "煤炭ETF", "煤炭ETF国泰"),
    ("159992", "创新药", "创新药ETF银华"),
    ("512010", "医药ETF", "医药ETF易方达"),
    ("512170", "医疗ETF", "医疗ETF华宝"),
    ("512800", "银行ETF", "银行ETF华宝"),
)

#: 用户名单·酒钱（自选股「酒钱」标签页截图，8 只行业/主题 ETF）：
WINE: tuple[tuple[str, str, str], ...] = (
    ("159227", "航空航天", "航空航天ETF华夏"),
    ("159206", "卫星ETF", "卫星ETF永赢"),
    ("159732", "消费电子", "消费电子ETF华夏"),
    ("515000", "科技ETF", "科技ETF华宝"),
    ("159819", "AI智能", "人工智能ETF易方达"),
    ("562500", "机器人", "机器人ETF华夏"),
    ("159851", "金科ETF", "金融科技ETF华宝"),
    ("159869", "游戏ETF", "游戏ETF华夏"),
)

#: 分组：key 前后端共用；label 是页面 tab 文案。顺序即 tab 顺序。
GROUPS: tuple[tuple[str, str, tuple[tuple[str, str, str], ...]], ...] = (
    ("rice", "饭钱", RICE),
    ("veg", "菜钱", VEG),
    ("wine", "酒钱", WINE),
)

#: 全部名单（饭钱 + 菜钱 + 酒钱），供日线/报价批量拉取与行情页兜底识别。
ETFS: tuple[tuple[str, str, str], ...] = RICE + VEG + WINE

#: ETF → 东财行业板块（stock_universe.industry 口径）。
#: 只给行业/主题 ETF 归板块；宽基、红利、科创宽基没有单一对应行业，保持空（页面显示「—」）。
#: 板块名必须与 stock_universe.industry 完全一致，否则取不到成分股。
SECTOR_MAP: dict[str, str] = {
    # 饭钱：仅科创芯片有明确行业
    "588290": "半导体", "588200": "半导体",
    # 菜钱
    "562800": "小金属", "512070": "证券Ⅱ", "515210": "普钢", "159870": "化学制品",
    "159766": "旅游及景区", "159667": "通用设备", "159865": "养殖业", "159825": "种植业",
    "516780": "小金属", "159755": "电池", "516510": "软件开发", "516160": "光伏设备",
    "159611": "电力", "512980": "广告营销", "512400": "工业金属", "515170": "饮料乳品",
    "159928": "白酒Ⅱ", "512690": "白酒Ⅱ", "512880": "证券Ⅱ", "159995": "半导体",
    "512480": "半导体", "515050": "通信设备", "515880": "通信设备", "159852": "软件开发",
    "515220": "煤炭开采", "159992": "化学制药", "512010": "化学制药", "512170": "医疗器械",
    "512800": "银行Ⅱ",
    # 酒钱
    "159227": "航空装备Ⅱ", "159206": "航天装备Ⅱ", "159732": "消费电子", "515000": "半导体",
    "159819": "软件开发", "562500": "自动化设备", "159851": "软件开发", "159869": "游戏Ⅱ",
}

_SECTOR_YEARS = 3                  # 板块跌幅极值/当前回撤的统计窗口（近 3 年）

_QUOTE_TTL = 60                    # 实时报价缓存（秒）
_BARS_TTL = 6 * 3600               # 日线缓存（秒）：盘中每 6 小时重取一次，收盘后无需重取
_lock = threading.Lock()
_mem: dict | None = None           # 进程内缓存（避免每次请求都读 JSON）


def _as_bar(r: dict) -> dict:
    return {"t": str(r.get("t"))[:10], "o": float(r.get("o") or 0),
            "h": float(r.get("h") or 0), "l": float(r.get("l") or 0),
            "c": float(r.get("c") or 0), "v": float(r.get("v") or 0)}


# ── 指数成分 tab（央企100 000927 / 中证央企 000926）：随指数样本同步 ────────────
#: 指数成分 tab：(group key, 页面标签, 中证指数代码)
_INDEX_GROUPS: tuple[tuple[str, str, str], ...] = (
    ("state100", "央企100", "000927"),
    ("state", "中证央企", "000926"),
)
_IDX_TTL = 6 * 3600               # 成分名单 / 日线一起缓存 6 小时
_IDX_BARS = 800                   # 成分股日线根数（约 3 年；腾讯前复权单页上限 800，
                                  # 取 1000+ 会回落到只有 640 根的旧端点）
_INDEX_CACHE_PATH = settings.etf_updown_path.with_name("etf_index.json")
_idx_lock = threading.Lock()
_idx_cache: dict[str, tuple[float, tuple[tuple[str, str, str], ...], list[dict]]] = {}
_idx_loaded = False


def _stock_names(codes: list[str]) -> dict[str, str]:
    """6 位代码 → 名称（stock_universe）；库不可用时退回代码。"""
    if not codes:
        return {}
    from . import db
    conn = None
    try:
        conn = db.open_conn()
        marks = ",".join("?" * len(codes))
        rows = conn.execute(
            f"SELECT symbol, name FROM stock_universe WHERE symbol IN ({marks})",
            codes).fetchall()
        return {r[0]: r[1] for r in rows if r[1]}
    except Exception as exc:                     # noqa: BLE001
        logger.warning("[ETF] 指数成分名称查询失败：%s", type(exc).__name__)
        return {}
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:                 # noqa: BLE001
                pass


def _index_members_fetch(index_code: str) -> tuple[tuple[str, str, str], ...]:
    """东财指数成分接口（RPT_INDEX_COMPONENT）拉最新样本；分页取全。"""
    url = "https://datacenter-web.eastmoney.com/api/data/v1/get"
    found: set[str] = set()
    page, pages = 1, 1
    with httpx.Client(timeout=15, headers={"User-Agent": "Mozilla/5.0"}) as cli:
        while page <= pages and page <= 10:
            resp = cli.get(url, params={
                "reportName": "RPT_INDEX_COMPONENT",
                "columns": "SECURITY_CODE",
                "filter": f'(INDEX_CODE="{index_code}")',
                "pageNumber": page, "pageSize": 50,
            })
            result = (resp.json() or {}).get("result") or {}
            found.update(str(d.get("SECURITY_CODE") or "")
                         for d in (result.get("data") or []))
            pages = int(result.get("pages") or 1)
            page += 1
    codes = sorted(c for c in found if len(c) == 6 and c.isdigit())
    if not codes:
        raise ValueError(f"指数 {index_code} 成分返回为空")
    names = _stock_names(codes)
    return tuple((c, names.get(c, c), "") for c in codes)


def _index_bars_fetch(codes: list[str]) -> dict[str, list[dict]]:
    """成分股日线：腾讯 fqkline 单页 800 根（约 3 年），优先前复权。

    不走本地 DuckDB：000926 有 445 只成分，逐只扫全历史会让进程常驻内存多出
    600MB（线上机器只有 2GB、swap 已满），而腾讯一次请求就够 3 年，内存只按
    当前块（40 只）计算、随即释放。
    少数科创板/北交所标的没有复权序列（如 688981 中芯国际），退回裸价：
    分红除权造成 1~3% 的缺口，对 10% 阈值影响有限。
    """
    if not codes:
        return {}

    def one(code: str) -> list[dict]:
        for fqt in ("qfq", ""):
            try:
                raw = sources.fetch_kline_tx(code, _IDX_BARS, fqt)
            except Exception as exc:              # noqa: BLE001 换下一口径再试
                logger.warning("[ETF] 成分 %s 日线拉取失败：%s", code, type(exc).__name__)
                continue
            bars = sorted((_as_bar(r) for r in raw if r.get("t")), key=lambda b: b["t"])
            if bars:
                return bars
        return []

    with ThreadPoolExecutor(max_workers=8) as pool:
        got = dict(zip(codes, pool.map(one, codes)))
    return {c: b for c, b in got.items() if b}


def _idx_cache_load() -> None:
    """进程启动后第一次用到时，把上次算好的成分行从磁盘恢复（省掉重算等待）。"""
    global _idx_loaded
    _idx_loaded = True
    try:
        raw = json.loads(_INDEX_CACHE_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return
    except Exception:                             # noqa: BLE001
        logger.warning("[ETF] 指数成分缓存读取失败，重新计算", exc_info=True)
        return
    for code, item in (raw or {}).items():
        try:
            _idx_cache[code] = (
                float(item["at"]),
                tuple((str(m[0]), str(m[1]), str(m[2])) for m in item["members"]),
                list(item["rows"]),
            )
        except Exception:                         # noqa: BLE001 单条坏了不影响另一条
            continue


def _idx_cache_save() -> None:
    try:
        _INDEX_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        raw = {code: {"at": at, "members": [list(m) for m in members], "rows": rows}
               for code, (at, members, rows) in _idx_cache.items()}
        _INDEX_CACHE_PATH.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    except Exception:                             # noqa: BLE001 缓存写不进去不影响页面
        logger.warning("[ETF] 指数成分缓存写入失败", exc_info=True)


def _index_snapshot(index_code: str, label: str, key: str,
                    force: bool = False) -> tuple[tuple[tuple[str, str, str], ...], list[dict]]:
    """某个指数 tab 的当前样本 + 已算好的行；6 小时一刷，样本变化时记日志。

    行在刷新时按块算完、日线随即释放（445 只若常驻会吃掉上 GB 内存），
    算好的行同时落盘，进程重启后先读盘、不重算；页面每次加载只用最新报价
    覆盖现价/涨跌，波段统计以最近收盘为准。
    force=True（页面「刷新」）会立刻重新核对指数样本，不等 6 小时缓存。
    """
    with _idx_lock:
        if not _idx_loaded:
            _idx_cache_load()
        at, members, rows = _idx_cache.get(index_code, (0.0, (), []))
        # 二级过滤信号上线前的旧缓存行没有 macd/kdj 字段：忽略时间戳重算一次
        if rows and any("macd" not in r or "kdj" not in r for r in rows):
            at = 0.0
        if not force and members and rows and time.time() - at < _IDX_TTL:
            return members, rows
        try:
            fresh = _index_members_fetch(index_code)
        except Exception as exc:                 # noqa: BLE001 源站抖动不该拖垮整页
            logger.warning("[ETF] %s 成分拉取失败：%s", label, str(exc)[:120])
            fresh = members
        if not fresh:
            return members, rows
        computed: dict[str, dict] = {}
        for start in range(0, len(fresh), 40):   # 分块：峰值内存只占 40 只的日线
            chunk = fresh[start:start + 40]
            bars = _index_bars_fetch([c for c, _, _ in chunk])
            for code, short, full in chunk:
                item = analyse(code, short, full, bars.get(code) or [], None)
                item["group"] = key
                computed[code] = item
        new_rows = [computed[c] for c, _, _ in fresh if c in computed]
        if rows and not any(r["bars"] for r in new_rows):
            # 日线全部拉取失败（源站被掐/断网）：沿用上次结果，别把 tab 清空；
            # 同时记一次时间戳，避免每个请求都全量重拉。
            logger.warning("[ETF] %s 成分日线全部缺失，沿用上次结果", label)
            _idx_cache[index_code] = (time.time(), members, rows)
            return fresh, rows
        if members:
            old = {c for c, _, _ in members}
            new = {c for c, _, _ in fresh}
            if old != new:
                logger.info("[ETF] %s 成分调整：新增 %s 剔除 %s",
                            label, sorted(new - old), sorted(old - new))
        _idx_cache[index_code] = (time.time(), fresh, new_rows)
        _idx_cache_save()
        return fresh, new_rows


#: 全部 ETF 代码集合（供行情页 K 线 / 快照兜底）
ETF_CODES: frozenset[str] = frozenset(c for c, _, _ in ETFS)


def etf_code(symbol: str) -> str | None:
    """从 510050 / 510050.SH / sh.510050 等形态里认出 ETF 代码；不是名单内返回 None。"""
    digits = "".join(ch for ch in str(symbol) if ch.isdigit())
    code = digits[-6:]
    return code if code in ETF_CODES else None


def updown_stats(bars: list[dict], valid: float = UD_VALID,
                 near: float = UD_NEAR) -> tuple[dict, dict | None]:
    """10% 波段统计（updown-stats.ts 的逐行翻译）。

    返回 (stats, tail)：stats 含 upN/downN/upPct/upAvg/downAvg/segs；
    tail 为当前未反转段的 {dir, anchor, ext, pend}（全序列没走出 10% 时是 None）。

    同日也算：一根 K 线内低点→高点（或高点→低点）走满 10% 同样算一段；
    日内先后按 K 线方向还原（收盘 ≥ 开盘 = 先低后高）。
    """
    segs: list[dict] = []
    n = len(bars)
    if n < 3:
        return {"upN": 0, "downN": 0, "upPct": 0.0, "upAvg": 0.0,
                "downAvg": 0.0, "segs": segs}, None

    def ext(i: int, p: float) -> dict:
        return {"i": i, "p": p}

    def is_up(b: dict) -> bool:
        o, c = b.get("o"), b.get("c")
        if not o or not c or o <= 0:
            return True
        return c >= o

    def push(f: dict, t: dict, d: int) -> None:
        if f["p"] <= 0 or t["p"] <= 0:
            return
        pct = (t["p"] - f["p"]) / f["p"] * 100
        # 同一根 K 线内：只有自身走满 10% 才算一段，避免零长度噪声
        if f["i"] == t["i"] and abs(pct) <= valid * 100:
            return
        segs.append({"from": f["i"], "to": t["i"], "from_price": f["p"],
                     "to_price": t["p"], "dir": d, "pct": pct,
                     "valid": abs(pct) > valid * 100})

    def finish() -> dict:
        segs.sort(key=lambda s: (s["from"], s["to"]))
        ups = [s for s in segs if s["valid"] and s["dir"] == 1]
        downs = [s for s in segs if s["valid"] and s["dir"] == -1]
        total = len(ups) + len(downs)

        def mean(items: list[dict]) -> float:
            return sum(s["pct"] for s in items) / len(items) if items else 0.0

        return {"upN": len(ups), "downN": len(downs),
                "upPct": (len(ups) / total * 100) if total else 0.0,
                "upAvg": mean(ups), "downAvg": mean(downs), "segs": segs}

    hi = ext(0, bars[0]["h"])
    lo = ext(0, bars[0]["l"])
    direction = 0
    anchor = lo
    peak = hi
    start = 1

    # 首根 K 线自身就走满 10%：按 K 线方向直接定首段（同日也算）
    if lo["p"] > 0 and (hi["p"] - lo["p"]) / lo["p"] >= valid:
        if is_up(bars[0]):
            anchor, peak, direction = lo, hi, 1
        else:
            anchor, peak, direction = hi, lo, -1

    if not direction:
        for i in range(1, n):
            b = bars[i]
            if b["h"] > hi["p"]:
                hi = ext(i, b["h"])
            if b["l"] < lo["p"]:
                lo = ext(i, b["l"])
            if hi["i"] == lo["i"]:
                # 高低点都在同一根：该根自身走满 10% 才算首段
                span = hi["p"] - lo["p"]
                up = is_up(b)
                ok = (lo["p"] > 0 and span / lo["p"] >= valid) if up \
                    else (hi["p"] > 0 and span / hi["p"] >= valid)
                if ok:
                    anchor, peak, direction = (lo, hi, 1) if up else (hi, lo, -1)
                    start = i + 1
                    break
                continue
            span = hi["p"] - lo["p"]
            if lo["i"] < hi["i"] and span / lo["p"] >= valid:
                anchor, peak, direction = lo, hi, 1
            elif hi["i"] < lo["i"] and span / hi["p"] >= valid:
                anchor, peak, direction = hi, lo, -1
            else:
                continue
            start = max(hi["i"], lo["i"]) + 1
            break
    if not direction:
        if hi["i"] != lo["i"]:
            up = lo["i"] < hi["i"]
            push(lo if up else hi, hi if up else lo, 1 if up else -1)
        return finish(), None

    pend: dict | None = None

    def step(i: int, side: str, p: float) -> None:
        """按日内先后处理一根 K 线的一个极值（同日走满 10% 也会在此换向）。"""
        nonlocal anchor, peak, direction, pend
        if direction == 1:
            if side == "high":
                if p > peak["p"]:
                    if pend:
                        push(peak, pend, -1)     # 8%~10% 的无效下跌补灰线，起点不变
                    peak = ext(i, p)
                    pend = None
            else:
                dd = (peak["p"] - p) / peak["p"]
                if dd > valid:
                    push(anchor, peak, 1)        # 反转确认：终点即下一段起点
                    anchor = peak
                    direction = -1
                    peak = ext(i, p)
                    pend = None
                elif dd > near and (not pend or p < pend["p"]):
                    pend = ext(i, p)
        else:
            if side == "low":
                if p < peak["p"]:
                    if pend:
                        push(peak, pend, 1)
                    peak = ext(i, p)
                    pend = None
            else:
                rb = (p - peak["p"]) / peak["p"]
                if rb > valid:
                    push(anchor, peak, -1)
                    anchor = peak
                    direction = 1
                    peak = ext(i, p)
                    pend = None
                elif rb > near and (not pend or p > pend["p"]):
                    pend = ext(i, p)

    for i in range(start, n):
        b = bars[i]
        # 按日内真实先后处理：阳线先低后高、阴线先高后低
        if is_up(b):
            step(i, "low", b["l"])
            step(i, "high", b["h"])
        else:
            step(i, "high", b["h"])
            step(i, "low", b["l"])

    push(anchor, peak, direction)
    if pend:
        push(peak, pend, -1 if direction == 1 else 1)
    return finish(), {"dir": direction, "anchor": dict(anchor), "ext": dict(peak),
                      "pend": dict(pend) if pend else None}


def _extreme(segs: list[dict], direction: int, dates: list[str]) -> dict | None:
    pool = [s for s in segs if s["valid"] and s["dir"] == direction]
    if not pool:
        return None
    best = max(pool, key=lambda s: abs(s["pct"]))
    return {"pct": round(best["pct"], 2),
            "from_date": dates[best["from"]] if best["from"] < len(dates) else "",
            "to_date": dates[best["to"]] if best["to"] < len(dates) else "",
            "from_price": best["from_price"], "to_price": best["to_price"]}


def _live_bar(last: dict, t: tuple, quote_date: str) -> dict | None:
    """用实时快照补出「今天」这根日线（与日线同口径），让盘中就参与 10% 波段判定。

    - 用今日涨跌幅把「昨日收盘（复权序列）」推到今日收盘：复权序列的收益率连续，
      除权日也不会因分红缺口算错。
    - 只在快照归属日晚于最后一根日线时补；数据源延迟/休市（同日快照）不补，
      避免凭空多出一根重复 K 线。
    """
    price, o, h, l, pct = t[1], t[4], t[5], t[6], t[3]
    if not price or pct is None or last["c"] <= 0 or last["t"] >= quote_date:
        return None
    close_hfq = last["c"] * (1 + pct / 100.0)
    factor = close_hfq / price
    o = o if o and o > 0 else price
    h = h if h and h > 0 else max(price, o)
    l = l if l and l > 0 else min(price, o)
    bar = {"t": quote_date, "o": o * factor, "h": h * factor,
           "l": l * factor, "c": close_hfq}
    if not (0.75 <= bar["c"] / last["c"] <= 1.35):      # 复权比例异常，宁可不补
        return None
    tol = last["c"] * 0.002
    if all(abs(bar[k] - last[k]) <= tol for k in ("o", "h", "l", "c")):
        return None                                     # 与最后一根重复（休市快照）
    return bar


def _drawdown_curve(points: list[tuple[str, float]]) -> dict:
    """等权板块指数 → 近 3 年最大跌幅（峰 → 谷）+ 当前回撤。"""
    idx = 100.0
    peak, peak_day = idx, points[0][0]
    max_dd, from_day, to_day = 0.0, None, None
    for day, ret in points:
        idx *= 1 + (ret or 0) / 100.0
        if idx > peak:
            peak, peak_day = idx, day
        dd = (idx / peak - 1) * 100
        if dd < max_dd:
            max_dd, from_day, to_day = dd, peak_day, day
    return {"max_dd": round(max_dd, 2), "from_date": from_day, "to_date": to_day,
            "cur_dd": round((idx / peak - 1) * 100, 2), "days": len(points)}


def _sector_drawdowns() -> dict[str, dict]:
    """各对应板块的等权日线 → 跌幅极值。

    不用 sector_index：本地只留了 19 个交易日（且 close 在 BK 值与本地合成值
    之间跳档），算不了历史极值；改用 daily_ohlcv × stock_universe.industry
    现场合成等权指数（每日涨跌幅简单平均后复合），历史完整、口径稳定。
    """
    names = sorted(set(SECTOR_MAP.values()))
    if not names:
        return {}
    from datetime import date, timedelta
    from . import db

    since = date.today() - timedelta(days=365 * _SECTOR_YEARS + 10)
    marks = ",".join("?" * len(names))
    sql = f"""
        SELECT s.industry, CAST(o.date AS VARCHAR) d, AVG(o.pct_chg) r, COUNT(*) n
        FROM daily_ohlcv o JOIN stock_universe s ON s.symbol = o.symbol
        WHERE s.industry IN ({marks}) AND o.date >= ? AND o.pct_chg IS NOT NULL
        GROUP BY 1, 2 HAVING COUNT(*) >= 3
        ORDER BY 1, 2
    """
    conn = None
    try:
        conn = db.open_conn()
        rows = conn.execute(sql, [*names, since]).fetchall()
    except Exception as exc:                      # noqa: BLE001 数据库被锁/缺失都不该拖垮整页
        logger.warning("[ETF] 板块日线聚合失败：%s: %s", type(exc).__name__, str(exc)[:120])
        return {}
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:                     # noqa: BLE001
                pass

    grouped: dict[str, list[tuple[str, float]]] = {}
    for name, day, ret, _n in rows:
        grouped.setdefault(name, []).append((day, float(ret)))
    return {name: _drawdown_curve(pts) for name, pts in grouped.items() if pts}


def _dd_percentile(segs: list[dict], mag: float) -> dict | None:
    """当前跌幅在历史有效下跌段中的百分位（0~100）。"""
    downs = [abs(s["pct"]) for s in segs if s["valid"] and s["dir"] == -1]
    if not downs:
        return None
    hit = sum(1 for v in downs if v <= mag)
    return {"pct": round(mag, 2), "pos": round(hit / len(downs) * 100), "n": len(downs)}


def _kdj_gold_ago(bars: list[dict]) -> tuple[int | None, float | None, float | None]:
    """KDJ(9,3,3) 最近一次 K 上穿 D 距今天数 + 最新 K/D（与行情页 KDJ 同口径）。"""
    k = d = 50.0
    prev_k = prev_d = None
    gold = None
    last_k = last_d = None
    for i in range(8, len(bars)):
        window = bars[i - 8:i + 1]
        hh = max(float(b["h"]) for b in window)
        ll = min(float(b["l"]) for b in window)
        rsv = 50.0 if hh == ll else (float(bars[i]["c"]) - ll) / (hh - ll) * 100
        k = (2 / 3) * k + (1 / 3) * rsv
        d = (2 / 3) * d + (1 / 3) * k
        if prev_k is not None and prev_k <= prev_d and k > d:
            gold = len(bars) - 1 - i
        prev_k, prev_d = k, d
        last_k, last_d = k, d
    return gold, last_k, last_d


def analyse(code: str, short: str, full: str, bars: list[dict],
            quote: tuple | None, adj: str = "qfq",
            quote_date: str | None = None, sector: dict | None = None) -> dict:
    """单只标的：今日涨跌 + 当前逻辑 + 历史极值 / 次数。"""
    if not bars:                            # 取不到日线（停牌/源站缺数据）：留一行空壳
        return {"code": code, "name": short, "full_name": full,
                "sector": SECTOR_MAP.get(code), "sectorDD": sector, "dd": None,
                "price": None, "chg": None, "chg_pct": None,
                "data_from": None, "data_to": None, "bars": 0, "adj": adj,
                "upN": 0, "downN": 0, "upPct": 0.0, "upAvg": 0.0, "downAvg": 0.0,
                "maxUp": None, "maxDn": None, "lastSeg": None, "run": None,
                "dkx": None, "macd": None, "kdj": None, "missing": True}
    work = bars
    live = bars[-1]["c"]                    # 与日线同口径（复权后）的最新价
    new_day = bool(quote_date and quote_date > bars[-1]["t"])
    fresh = bool(quote) and (not quote_date or quote_date >= bars[-1]["t"])
    if fresh:
        pct = quote[3]
        if pct is not None and len(bars) >= 2:
            # 用涨跌幅从「昨日收盘」推到最新价：hfq 收益连续，除权日也不会错位。
            base = bars[-1]["c"] if new_day else bars[-2]["c"]
            live = base * (1 + pct / 100.0)
        elif adj != "hfq" and quote[1]:
            live = quote[1]
        tb = _live_bar(bars[-1], quote, quote_date) if quote_date else None
        if tb:
            work = bars + [tb]
            live = tb["c"]
    dates = [b["t"] for b in work]
    last = work[-1]
    stats, tail = updown_stats(work)
    # 右侧确认：DKX 在 MADKX 上方（与行情页 DKX 副图/目标页同口径）。
    # 只作为独立标记展示，不参与下面的 10% 波段判定。
    closes = [float(b["c"]) for b in work]
    gold, death, above = dkx_state(closes)
    # 二级过滤信号：MACD 红柱（柱线 > 0）与 KDJ 金叉距今交易日（近 3 日算命中）。
    hist = macd_series(closes)[2][-1]
    kdj_gold, kdj_k, kdj_d = _kdj_gold_ago(work)
    price = quote[1] if quote and quote[1] else last["c"]
    chg_pct = quote[3] if quote else None
    if chg_pct is None:
        prev = bars[-2]["c"] if len(bars) > 1 else last["c"]
        chg_pct = (last["c"] - prev) / prev * 100 if prev else 0.0
    chg = quote[2] if quote else (price - (bars[-2]["c"] if len(bars) > 1 else price))

    item: dict = {
        "code": code, "name": short, "full_name": full,
        "sector": SECTOR_MAP.get(code), "sectorDD": sector, "dd": None,
        "price": round(price, 4), "chg": round(chg, 4), "chg_pct": round(chg_pct, 2),
        "data_from": dates[0], "data_to": dates[-1], "bars": len(work), "adj": adj,
        "upN": stats["upN"], "downN": stats["downN"],
        "upPct": round(stats["upPct"], 1),
        "upAvg": round(stats["upAvg"], 2), "downAvg": round(stats["downAvg"], 2),
        "maxUp": _extreme(stats["segs"], 1, dates),
        "maxDn": _extreme(stats["segs"], -1, dates),
        "lastSeg": None, "run": None,
        "dkx": {"gold_ago": gold, "death_ago": death, "above": above,
                "right": bool(above)},
        "macd": None if hist is None else {"hist": round(hist, 4), "red": hist > 0},
        "kdj": {"gold_ago": kdj_gold,
                "k": None if kdj_k is None else round(kdj_k, 1),
                "d": None if kdj_d is None else round(kdj_d, 1)},
    }
    valid_segs = [s for s in stats["segs"] if s["valid"]]
    if valid_segs:
        s = valid_segs[-1]
        item["lastSeg"] = {"dir": s["dir"], "pct": round(s["pct"], 2),
                           "from_date": dates[s["from"]], "to_date": dates[s["to"]]}

    if tail:
        d = tail["dir"]
        a, e = tail["anchor"], tail["ext"]
        cur_pct = (live - a["p"]) / a["p"] * 100 if a["p"] else 0.0
        ext_pct = (e["p"] - a["p"]) / a["p"] * 100 if a["p"] else 0.0
        against = ((e["p"] - live) / e["p"] * 100 if d == 1
                   else (live - e["p"]) / e["p"] * 100)
        item["run"] = {
            "dir": d,
            "anchor_date": dates[a["i"]], "anchor_price": round(a["p"], 4),
            "ext_date": dates[e["i"]], "ext_price": round(e["p"], 4),
            "cur_pct": round(cur_pct, 2),        # 起点 → 最新收盘（带符号）
            "ext_pct": round(ext_pct, 2),        # 起点 → 段内极值（带符号）
            "against_pct": round(max(against, 0.0), 2),   # 极值 → 最新（反向回撤/反弹）
            "confirmed": abs(ext_pct) >= UD_VALID * 100,  # 本轮是否已走出 10%
            "thresh": UD_VALID * 100,
        }
        # 当前跌幅：上涨逻辑看「从段内高点回撤」，下跌逻辑看「从起点高点跌到现在」
        mag = item["run"]["against_pct"] if d == 1 else abs(cur_pct)
        item["dd"] = _dd_percentile(valid_segs, mag)
    return item


_CACHE_VER = 4             # 4：新增 MACD 红柱 / KDJ 金叉信号，旧缓存整体作废


def _load_cache() -> dict | None:
    try:
        data = json.loads(settings.etf_updown_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except Exception:
        logger.warning("[ETF] 缓存读取失败，重建", exc_info=True)
        return None
    if isinstance(data, dict) and data.get("ver") == _CACHE_VER:
        return data
    return None


def _save_cache(payload: dict) -> None:
    try:
        settings.etf_updown_path.parent.mkdir(parents=True, exist_ok=True)
        settings.etf_updown_path.write_text(
            json.dumps({**payload, "ver": _CACHE_VER}, ensure_ascii=False), encoding="utf-8")
    except OSError:
        logger.warning("[ETF] 缓存写入失败（不影响本次请求）", exc_info=True)


_EM_ETF_FS = "b:MK0021,b:MK0022,b:MK0023,b:MK0024"   # 东财 ETF 列表分类


def _em_secid(code: str) -> str:
    """6 位代码 → 东财 secid：5/6 开头沪市(1.)，1 开头深市(0.)。"""
    return ("1." if code[0] in "56" else "0.") + code


def _etf_snapshot(codes: list[str]) -> dict[str, dict]:
    """东财批量快照：规模（总市值）与今日成交额，一次请求覆盖名单内全部 ETF。

    ETF 没有「总股本」概念，f20/f21（总/流通市值）= 份额 × 现价，就是规模口径。
    clist 单页最多 100 条，这里改用 ulist 按 secid 精确批量取。
    """
    url = "https://push2.eastmoney.com/api/qt/ulist.np/get"
    params = {"secids": ",".join(_em_secid(c) for c in codes),
              "fltt": 2, "invt": 2, "fields": "f6,f12,f20"}
    try:
        with httpx.Client(timeout=12, headers={"User-Agent": "Mozilla/5.0"}) as cli:
            resp = cli.get(url, params=params)
        diff = ((resp.json() or {}).get("data") or {}).get("diff") or []
    except Exception:
        logger.warning("[ETF] 东财 ETF 快照失败", exc_info=True)
        return {}
    out: dict[str, dict] = {}
    for d in diff:
        code = str(d.get("f12") or "")
        if not code:
            continue
        amt = d.get("f6")
        mv = d.get("f20") or d.get("f21")
        out[code] = {"amt": float(amt) if isinstance(amt, (int, float)) else None,
                     "aum": float(mv) if isinstance(mv, (int, float)) else None}
    return out


def _amt_stats(code: str) -> dict:
    """成交额画像（单位元）：5 / 20 / 60 / 250 日日均，以及当前 20 日均额在近 3 年
    滚动 20 日均额中的百分位（pos，越高越活跃）。

    单日成交额跟行情热度强相关（牛市放量、熊市缩量），所以既要短窗口看「当下」，
    也要 250 日看「常态」，再用历史分位说明现在处在什么水平。
    腾讯日线没有成交额，走东财 push2his。
    """
    try:
        bars = sources.fetch_kline_em(code, count=800)
    except Exception:
        return {}
    vals = [float(b["amount"]) for b in bars if b.get("amount")]
    if not vals:
        return {}

    def mean(n: int) -> float | None:
        pool = vals[-n:] if len(vals) >= n else vals
        return sum(pool) / len(pool)

    # 滚动 20 日均额 → 当前值的历史分位
    roll = [sum(vals[i - 20:i]) / 20 for i in range(20, len(vals) + 1)]
    pos = None
    if len(roll) >= 40:
        cur = roll[-1]
        pos = round(sum(1 for v in roll if v <= cur) / len(roll) * 100, 1)
    return {"amt5": mean(5), "amt20": mean(20), "amt60": mean(60),
            "amt250": mean(250), "pos": pos, "span": len(vals)}


def _flow_stats() -> dict[str, dict]:
    """规模 / 今日成交额 / 各窗口日均成交额，单位元。"""
    codes = [c for c, _, _ in ETFS]
    snap = _etf_snapshot(codes)
    with ThreadPoolExecutor(max_workers=8) as pool:
        stats = dict(zip(codes, pool.map(_amt_stats, codes)))
    out: dict[str, dict] = {}
    for c in codes:
        s = stats.get(c) or {}
        out[c] = {"aum": (snap.get(c) or {}).get("aum"),
                  "amt": (snap.get(c) or {}).get("amt"),
                  "amt5": s.get("amt5"), "amt20": s.get("amt20"),
                  "amt60": s.get("amt60"), "amt250": s.get("amt250"),
                  "pos": s.get("pos"), "span": s.get("span")}
    return out


_QFQ_PAGE = 780            # 腾讯前复权单页硬顶（实测 800 可用，取 780 留余量）
_QFQ_PAGES = 12            # 6000 根 ≈ 8 页，留足余量


def _trim(bars: list[dict]) -> list[dict]:
    """从最新往回保留连续的一段：切掉源站早期脏数据造出的假跳空。

    场内 ETF 单日最大涨跌幅受交易所限制（主板 10%、创业板/科创板 20%），
    前复权序列里出现 ±23% 以上的单日跳变只可能是数据问题：
    - 腾讯早期年份会混入不同基准的脏页（价格能到 0.007 元）；
    - 部分高分红 ETF 的「前复权」是减法口径，年份越早累计分红越接近价格本身，
      序列趋近 0、日涨跌幅被放大到几十个点（实测 510880 在 2009 年单日 64%）。
    这类历史宁可不要，也不让假波段进统计。
    """
    if not bars:
        return []
    keep = [bars[-1]]
    for b in reversed(bars[:-1]):
        last = keep[-1]
        if b["c"] <= 0 or b["h"] <= 0 or b["l"] <= 0:
            break
        if not (0.78 <= last["c"] / b["c"] <= 1.23):
            break
        keep.append(b)
    keep.reverse()
    return keep


def _fetch_qfq(code: str, want: int) -> list[dict]:
    """前复权日线（qfq）：腾讯单页有硬顶，按日期往回翻页、用重叠日重定基。

    为什么不用后复权：含「份额折算 + 现金分红」的 ETF 上，源站 hfq 是**仿射**
    关系而不是比例关系（实测 512690 为 hfq = 2×裸价 + 0.70），任何「乘单一
    系数」换算都会把历史价位压低、把日涨跌幅等比例压缩（512690 的 hfq 日涨跌
    只有真实的 0.61 倍）。前复权序列没有这个问题。

    翻页时每页基准可能不同：用新旧两页共有的交易日算比例，把旧页整体缩放
    到新页口径，再合并。
    """
    held: dict[str, dict] = {}
    end: str | None = None
    for _ in range(_QFQ_PAGES):
        try:
            raw = sources.fetch_kline_tx(code, _QFQ_PAGE, "qfq", end=end)
        except Exception:
            break
        page = sorted((_as_bar(r) for r in raw if r.get("t")), key=lambda b: b["t"])
        if not page:
            break
        factor = 1.0
        for b in page:
            old = held.get(b["t"])
            if old and old["c"] > 0 and b["c"] > 0:
                factor = old["c"] / b["c"]
                break
        for b in page:
            if b["t"] in held:
                continue
            held[b["t"]] = b if factor == 1.0 else {
                **b, "o": b["o"] * factor, "h": b["h"] * factor,
                "l": b["l"] * factor, "c": b["c"] * factor}
        if len(held) >= want:
            break
        end = page[0]["t"]
    return [held[t] for t in sorted(held)]


def _hfq_ok(code: str, bars: list[dict]) -> bool:
    """后复权是否可信：与裸价的日涨跌幅比值中位数应≈1（仿射复权会明显偏离）。"""
    try:
        raw = sources.fetch_kline_tx(code, 400, "")
    except Exception:
        return True
    rmap = {r["t"]: float(r.get("c") or 0) for r in raw if r.get("t")}
    ratios: list[float] = []
    for i in range(1, len(bars)):
        a, b = bars[i - 1], bars[i]
        pa, pb = rmap.get(a["t"]), rmap.get(b["t"])
        if not pa or not pb or pa <= 0 or pb <= 0:
            continue
        dr = pb / pa - 1
        if abs(dr) > 0.004:
            ratios.append((b["c"] / a["c"] - 1) / dr)
    if not ratios:
        return True
    ratios.sort()
    return abs(ratios[len(ratios) // 2] - 1) <= 0.03


def _fetch_bars(code: str) -> tuple[list[dict], str]:
    """日线：优先前复权（正确），再退后复权（与裸价成比例才用），最后裸价。

    前复权逐页重定基见 `_fetch_qfq`。裸价仅用于源站没有复权序列的 26 只
    （如 159952/159949/588060/159338/512880/562500，qfq 与 hfq 均返回空、
    只有 day 裸价），日线涨跌幅只有分红除权的 1~3% 缺口，对 10% 阈值影响
    有限，页面上标「不复权」。
    """
    bars = _trim(_fetch_qfq(code, 6000))
    if len(bars) >= 200:
        return bars, "qfq"
    for fqt, adj in (("hfq", "hfq"), ("", "raw")):
        try:
            raw = sources.fetch_kline_tx(code, 6000, fqt)
        except Exception as exc:
            logger.warning("[ETF] %s(%s) 拉取失败：%s: %s", code, adj or "raw",
                           type(exc).__name__, str(exc)[:120])
            continue
        rows = [_as_bar(r) for r in raw if r.get("t")]
        if rows and adj == "hfq" and not _hfq_ok(code, rows):
            logger.warning("[ETF] %s 后复权与裸价不成比例（仿权失真），改用裸价", code)
            continue
        if rows:
            return rows, adj
    return [], "none"


def _fetch_quotes(codes: list[str]) -> tuple[dict, dict]:
    """qt 快照 → ({代码: 元组}, {代码: 快照归属日})；归属日用于判断是否要补今天这根 K。"""
    try:
        snap = sources.fetch_qt_snapshot(codes, with_date=True)
    except Exception as exc:
        logger.warning("[ETF] 快照拉取失败：%s: %s", type(exc).__name__, str(exc)[:120])
        return {}, {}
    out, dates = {}, {}
    for full, t in snap.items():
        code = full.split(".")[0]
        out[code] = t
        if len(t) > 23 and t[-1]:
            dates[code] = str(t[-1])[:10]
    return out, dates


def load(refresh: bool = False, with_quotes: bool = True) -> dict:
    """读缓存 → 必要时补日线 / 报价 → 返回整页数据。"""
    global _mem
    now = time.time()
    with _lock:
        cache = _mem or _load_cache() or {}
        bars_map = cache.get("bars") or {}
        adj_map = cache.get("adj") or {}
        quote_dates = cache.get("quote_dates") or {}
        index_data = []
        for gkey, glabel, icode in _INDEX_GROUPS:
            members, rows = _index_snapshot(icode, glabel, gkey, force=refresh)
            index_data.append((gkey, glabel, members, rows))
        index_items = [it for _, _, _, rows in index_data for it in rows]
        index_codes = [c for _, _, m, _ in index_data for c, _, _ in m]
        groups_all = (*GROUPS, *((gkey, glabel, members)
                                 for gkey, glabel, members, _ in index_data))
        items = cache.get("items") or []
        sectors = cache.get("sectors") or {}
        sectors_at = float(cache.get("sectors_at") or 0)
        flows = cache.get("flows") or {}
        flow_at = float(cache.get("flow_at") or 0)
        bars_at = float(cache.get("bars_at") or 0)
        quote_at = float(cache.get("quote_at") or 0)
        need_bars = refresh or not bars_map or (now - bars_at) > _BARS_TTL
        if not need_bars and any(c not in bars_map for c, _, _ in ETFS):
            need_bars = True              # 名单新增了代码：旧缓存缺日线，强制补齐
        cached_quotes = cache.get("quotes") or {}
        need_quote = with_quotes and (refresh or not items or not cached_quotes
                                      or (now - quote_at) > _QUOTE_TTL
                                      or any(c not in cached_quotes for c, _, _ in ETFS)
                                      or any(c not in cached_quotes for c in index_codes))

        if need_bars:
            codes = [c for c, _, _ in ETFS]
            t0 = time.time()
            with ThreadPoolExecutor(max_workers=10) as pool:
                fetched = dict(zip(codes, pool.map(_fetch_bars, codes)))
            bars_map = {k: v[0] for k, v in fetched.items() if v[0]}
            adj_map = {k: v[1] for k, v in fetched.items() if v[0]}
            if not bars_map:
                cached_items = items
                return {"as_of": None, "items": cached_items, "stale": True,
                        "message": "行情源暂时取不到 ETF 日线，请稍后重试"}
            bars_at = now
            logger.info("[ETF] 日线刷新完成：%d 只有数据，%.1fs",
                        len(bars_map), time.time() - t0)

        if need_quote:
            quotes, quote_dates = _fetch_quotes([c for c, _, _ in ETFS] + index_codes)
            quote_at = now
        else:
            quotes = cached_quotes

        # 指数 tab 的行已在刷新时算好，这里只覆盖实时价（波段统计以最近收盘为准）。
        # 腾讯快照元组 = (名称, 现价, 涨跌额, 涨跌幅, ...)，取 1/2/3。
        for item in index_items:
            q = quotes.get(item["code"])
            if q:
                item["price"], item["chg"], item["chg_pct"] = q[1], q[2], q[3]

        if refresh or not sectors or (now - sectors_at) > _BARS_TTL:
            sectors = _sector_drawdowns()
            sectors_at = now if sectors else sectors_at

        if refresh or not flows or (now - flow_at) > _BARS_TTL:
            got = _flow_stats()
            if got:
                flows = got
                flow_at = now

        items = []
        for gkey, _glabel, members in GROUPS:
            for code, short, full in members:
                bars = bars_map.get(code) or []
                if not bars:
                    items.append({"code": code, "name": short, "full_name": full,
                                  "group": gkey, "sector": SECTOR_MAP.get(code),
                                  "sectorDD": None, "dd": None,
                                  "price": None, "chg": None, "chg_pct": None,
                                  "data_from": None, "data_to": None, "bars": 0,
                                  "upN": 0, "downN": 0, "upPct": 0.0, "upAvg": 0.0,
                                  "downAvg": 0.0, "maxUp": None, "maxDn": None,
                                  "lastSeg": None, "run": None,
                                  "dkx": None, "macd": None, "kdj": None, "missing": True})
                    continue
                item = analyse(code, short, full, bars,
                               quotes.get(code), adj_map.get(code, "qfq"),
                               quote_dates.get(code),
                               sectors.get(SECTOR_MAP.get(code) or ""))
                item["group"] = gkey
                item["flow"] = flows.get(code)
                items.append(item)
        items.extend(index_items)

        groups = [{"key": gkey, "label": glabel, "count": len(members),
                   "summary": _summary([i for i in items if i.get("group") == gkey])}
                  for gkey, glabel, members in groups_all]
        payload = {"as_of": max((i["data_to"] or "") for i in items) or None,
                   "built_at": datetime.now().isoformat(timespec="seconds"),
                   "bars_at": bars_at, "quote_at": quote_at,
                   "sectors_at": sectors_at, "flow_at": flow_at,
                   "items": items, "groups": groups, "bars": bars_map, "adj": adj_map,
                   "sectors": sectors, "flows": flows,
                   "quotes": quotes, "quote_dates": quote_dates}
        _mem = payload
        if need_bars or need_quote:
            _save_cache({k: payload[k] for k in ("as_of", "built_at", "bars_at",
                                                 "quote_at", "items", "bars", "adj",
                                                 "sectors_at", "sectors", "flow_at", "flows",
                                                 "quote_dates", "quotes")})
        out = dict(payload)
        out.pop("bars", None)
        out.pop("quotes", None)
        out.pop("sectors", None)
        out.pop("flows", None)
        out["summary"] = _summary(items)
        out["stale"] = False
        return out


def _cached_bars(code: str) -> list[dict]:
    data = _mem or _load_cache() or {}
    return (data.get("bars") or {}).get(code) or []


def bars_snapshot(refresh: bool = False) -> dict[str, list[dict]]:
    """全部 ETF 日线（前复权优先，源站无复权序列退回裸价），供策略回测使用。

    只拉日线，不拉报价/成交额/板块（回测用不到而且慢），复用列表页缓存；
    新数据只进内存，不写磁盘，避免半个 payload 覆盖列表页缓存。
    """
    global _mem
    codes = [c for c, _, _ in ETFS]
    with _lock:
        cache = _mem or _load_cache() or {}
        bars = cache.get("bars") or {}
        bars_at = float(cache.get("bars_at") or 0)
        need = (refresh or not bars or (time.time() - bars_at) > _BARS_TTL
                or any(c not in bars for c in codes))
    if need:
        with ThreadPoolExecutor(max_workers=10) as pool:
            fetched = list(zip(codes, pool.map(_fetch_bars, codes)))
        got = {c: v[0] for c, v in fetched if v[0]}
        if got:
            with _lock:
                merged = dict(_mem or cache)
                merged.update({"bars": got,
                               "adj": {c: v[1] for c, v in fetched if v[0]},
                               "bars_at": time.time()})
                _mem = merged
                bars = got
    return {k: list(v) for k, v in bars.items()}


def chart_kline(code: str, adjust: str = "qfq", limit: int = 5000) -> dict:
    """行情页 K 线兜底：ETF 不在 DuckDB，用本模块缓存的前复权日线，按最新价对齐。

    - 序列形状 = 前复权（无分红/折算缺口，日涨跌幅真实）；整体乘以「实时价 /
      最后收盘」，让图上末价与顶部报价一致（正常情况系数≈1）。
    - 成交量取腾讯原始股数；涨跌幅按对齐后的收盘价现算。
    """
    data = load()                            # 保证缓存/报价值与列表页一致
    item = next((i for i in data["items"] if i["code"] == code), None)
    bars = _cached_bars(code)
    if not bars:
        raise ValueError(f"ETF 日线缓存缺失：{code}")
    bars = bars[-max(1, min(limit, 5000)):]
    t = ((_mem or {}).get("quotes") or {}).get(code)
    last = bars[-1]
    new_day = bool(item and item.get("data_to") and item["data_to"] > last["t"])
    # 对齐比例：序列收盘 / 同一交易日的裸价（新交易日用快照昨收；当天用现价）。
    raw_ref = (t[7] if new_day and t and t[7] else (t[1] if t else None))
    factor = raw_ref / last["c"] if raw_ref and last["c"] > 0 else 1.0
    out: list[dict] = []
    prev: float | None = None
    for b in bars:
        close = b["c"] * factor
        out.append({
            "date": b["t"],
            "open": round(b["o"] * factor, 4),
            "high": round(b["h"] * factor, 4),
            "low": round(b["l"] * factor, 4),
            "close": round(close, 4),
            "volume": b.get("v") or 0,
            "amount": None,
            "pct_chg": round((close / prev - 1) * 100, 2) if prev else None,
            "turnover_rate": None,
            "live": None,
        })
        prev = close
    if new_day and t and item.get("price"):
        # 补今天的盘中 bar：日期用快照归属日，OHLC/量用腾讯实时快照（已经是裸价）
        out.append({
            "date": item["data_to"],
            "open": round(t[4] or item["price"], 4),
            "high": round(t[5] or item["price"], 4),
            "low": round(t[6] or item["price"], 4),
            "close": round(item["price"], 4),
            "volume": float(t[10] or 0) * 100.0,
            "amount": None,
            "pct_chg": item.get("chg_pct"),
            "turnover_rate": None,
            "live": True,
        })
    return {"symbol": code, "name": (item or {}).get("full_name") or code,
            "period": "day", "adjust": adjust, "bars": out}


def chart_quote(code: str) -> dict:
    """行情页快照兜底：ETF 名称 / 实时价 / 今日 OHLC / 涨跌幅，来源同列表页。"""
    data = load()
    item = next((i for i in data["items"] if i["code"] == code), None)
    bars = _cached_bars(code)
    if not item or not bars:
        raise ValueError(f"ETF 快照缺失：{code}")
    last = bars[-1]
    t = ((_mem or {}).get("quotes") or {}).get(code)
    q = {
        "symbol": code,
        "name": item.get("full_name") or code,
        "market": "sh" if code.startswith("5") else "sz",
        "date": item.get("data_to") or last["t"],
        "open": last["o"], "high": last["h"], "low": last["l"],
        "close": item.get("price") or last["c"],
        "pct_chg": item.get("chg_pct"),
        "volume": 0.0, "amount": 0.0,
        "rt_price": item.get("price"),
        "rt_time": None,
        "rt_date": item.get("data_to"),
        "rt_live": bool(item.get("run")),
        "rt_prev_close": None,
    }
    if t:
        q.update({
            "open": t[4] or last["o"], "high": t[5] or last["h"],
            "low": t[6] or last["l"],
            "volume": float(t[10] or 0) * 100.0,     # 腾讯快照成交量单位 = 手
            "amount": float(t[11] or 0),
            "rt_prev_close": t[7],
        })
    return q


def _summary(items: list[dict]) -> dict:
    have = [i for i in items if not i.get("missing")]
    live = [i for i in have if i.get("run")]
    up = [i for i in live if i["run"]["dir"] == 1]
    down = [i for i in live if i["run"]["dir"] == -1]
    today_up = [i for i in have if (i.get("chg_pct") or 0) > 0]
    today_down = [i for i in have if (i.get("chg_pct") or 0) < 0]
    rated = [i for i in have if i.get("chg_pct") is not None]
    avg = sum(i["chg_pct"] for i in rated) / len(rated) if rated else 0.0
    return {
        "total": len(items), "covered": len(have), "missing": len(items) - len(have),
        "live": len(live),
        "logicUp": len(up), "logicDown": len(down),
        "undecided": len(have) - len(live),
        "todayUp": len(today_up), "todayDown": len(today_down),
        "todayFlat": len(have) - len(today_up) - len(today_down),
        "todayAvg": round(avg, 2),
        "validNow": len([i for i in live if i["run"]["confirmed"]]),
    }


if __name__ == "__main__":        # python -m app.foundation.etf_updown
    logging.basicConfig(level=logging.INFO)
    data = load(refresh=True)
    print("as_of:", data["as_of"], "| summary:", data["summary"])

    def num(v, fmt: str = "{:.2f}", suffix: str = "") -> str:
        return f"{v:{fmt}}{suffix}" if isinstance(v, (int, float)) else "-"

    for it in data["items"]:
        run = it.get("run") or {}
        logic = ("上涨" if run.get("dir") == 1 else
                 "下跌" if run.get("dir") == -1 else "待定")
        print(f"{it['code']} {it['name']:<6} {(it.get('full_name') or '')[:12]:<12} "
              f"价 {num(it.get('price'), '.3f')} 今 {num(it.get('chg_pct'), '+.2f', '%')} "
              f"逻辑 {logic} "
              f"段内 {num(run.get('ext_pct'), '+.2f', '%')} "
              f"现 {num(run.get('cur_pct'), '+.2f', '%')} "
              f"回撤 {num(run.get('against_pct'), '.2f', '%')} "
              f"次数 {it['upN']}/{it['downN']} "
              f"极值 {num((it.get('maxUp') or {}).get('pct'), '+.2f', '%')}/"
              f"{num((it.get('maxDn') or {}).get('pct'), '+.2f', '%')} "
              f"{'' if not it.get('missing') else '（无数据）'}")

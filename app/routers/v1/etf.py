"""ETF 涨跌逻辑端点：GET /etf/updown —— 饭钱/菜钱/酒钱 + 央企100/中证央企成分股的 10% 有效波段量化。

口径与行情页右列「涨跌统计」卡一致（frontend/src/updown-stats.ts）：
低点→高点涨 >10% 才算有效上涨段；回撤/反弹不足 10% 不否定原趋势。
数据缓存见 app/foundation/etf_updown.py，不写 DuckDB、不影响 stock_universe。

GET /etf/backtest —— 小概率回撤策略回测（100 万单账户 · 最多同时 2 只），
规则与假设见 app/foundation/etf_backtest.py。
"""
from fastapi import APIRouter, Query

from ...foundation import etf_backtest, etf_updown

router = APIRouter(tags=["etf"])


@router.get("/etf/updown", summary="ETF 涨跌逻辑量化（饭钱/菜钱/酒钱 + 央企100/中证央企成分股 · 10% 有效波段）")
def updown(
    refresh: bool = Query(default=False, description="忽略缓存，重取日线与报价"),
    quotes: bool = Query(default=True, description="是否带实时报价（false = 只用日线收盘）"),
):
    return etf_updown.load(refresh=refresh, with_quotes=quotes)


@router.get("/etf/backtest", summary="ETF 小概率回撤策略回测（100 万 · 最多 2 只）")
def backtest(
    refresh: bool = Query(default=False, description="忽略回测缓存，重新跑一遍"),
):
    try:
        return etf_backtest.run(refresh=refresh)
    except ValueError as exc:
        return {"error": str(exc), "summary": {}, "rounds": [], "trades": [],
                "etfs": [], "equity": [], "params": {}, "benchmark": None,
                "coverage": {}, "skipped": 0}


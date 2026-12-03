"""Lớp dữ liệu CEX (ccxt, chỉ đọc dữ liệu công khai). Giai đoạn 2: thêm CoinglassProvider."""
from __future__ import annotations

import asyncio
import logging
import re
import time
from abc import ABC, abstractmethod

import numpy as np
import pandas as pd

log = logging.getLogger("data")

TF_MS = {"5m": 300_000, "15m": 900_000, "1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000}
_BASE_RE = re.compile(r"^(1000000|100000|10000|1000|1M)")


def normalize_base(base: str) -> str:
    """1000PEPE -> PEPE để gộp cùng một coin giữa các sàn."""
    return _BASE_RE.sub("", base.upper())


class DataProvider(ABC):
    name: str

    @abstractmethod
    async def load(self) -> None: ...

    @abstractmethod
    async def top_symbols(self, n: int, min_quote_volume: float) -> list[tuple[str, float]]: ...

    async def market_snapshot(self, n: int, min_quote_volume: float) -> list[tuple[str, float, float]]:
        """Cheap universe snapshot: (symbol, quote volume 24h, 24h price change)."""
        return [(s, qv, 0.0) for s, qv in await self.top_symbols(n, min_quote_volume)]

    @abstractmethod
    async def ohlcv(self, symbol: str, timeframe: str, limit: int) -> pd.DataFrame | None:
        """Chỉ trả về các nến ĐÃ ĐÓNG. Cột: ts, open, high, low, close, volume."""

    @abstractmethod
    async def funding(self, symbol: str) -> float | None: ...

    @abstractmethod
    async def open_interest(self, symbol: str, timeframe: str, limit: int = 10) -> pd.Series | None: ...

    @abstractmethod
    async def last_price(self, symbol: str) -> float | None: ...

    async def taker_flow(self, symbol: str, limit: int = 100) -> dict | None:
        return None

    async def orderbook_imbalance(self, symbol: str, depth_pct: float = 0.01) -> dict | None:
        return None

    async def spot_context(self, base: str) -> dict | None:
        return None

    async def flush_snapshot(self, min_quote_volume: float) -> list[tuple[str, float, float, float, float]]:
        """5.1: [(symbol, quote volume 24h, giá cuối, cao 24h, thấp 24h)] — lọc rẻ ứng viên cú xả/squeeze. [] = không hỗ trợ."""
        return []

    async def oi_series(self, symbol: str, timeframe: str, limit: int = 30):
        """5.9: -> (chuỗi OI, 'amount' | 'value'). 'amount' = số hợp đồng/coin (không dính biến động giá) — dùng để đọc DÒNG TIỀN;
        'value' = USD theo giá từng thời điểm (giá tăng thì OI cũng tăng dù không ai mở thêm vị thế)."""
        s = await self.open_interest(symbol, timeframe, limit)
        return (s, "value") if s is not None else (None, None)

    async def funding_8h(self, symbol: str) -> float | None:
        """5.9: funding quy về chu kỳ 8 giờ (nhiều coin trả mỗi 4h/1h: 0,03%/4h = 0,06%/8h)."""
        return await self.funding(symbol)

    async def movers_snapshot(self) -> list[tuple[str, str, float, float, float]]:
        """5.6: [(symbol, base gốc của sàn, quote volume 24h, giá cuối, % thay đổi 24h dạng 0.05)] của mọi perp USDT."""
        return []

    def market_meta(self, symbol: str) -> dict:
        """5.6: thông tin thị trường của sàn cho một symbol (để nhận diện stock/ETF và ngành)."""
        return {}

    async def funding_history(self, symbol: str, limit: int = 10) -> list[tuple[int, float]] | None:
        return None

    def symbol_for(self, base: str) -> str | None:
        """Ký hiệu perpetual USDT của một coin (đã chuẩn hóa) trên sàn này, None nếu không niêm yết."""
        return None

    @abstractmethod
    def base_of(self, symbol: str) -> str: ...

    @abstractmethod
    async def close(self) -> None: ...


CCXT_ALIASES = {"gateio": "gate"}                         # id ccxt cũ -> id chuẩn
SPOT_CLASS = {"binanceusdm": "binance", "binancecoinm": "binance"}   # lớp ccxt futures không có thị trường spot


def _ccxt_class(ccxt, exchange_id: str):
    return getattr(ccxt, CCXT_ALIASES.get(exchange_id, exchange_id), None) or getattr(ccxt, exchange_id)


class ExchangeProvider(DataProvider):
    def __init__(self, exchange_id: str):
        import ccxt.async_support as ccxt

        self.name = exchange_id
        self.ex = _ccxt_class(ccxt, exchange_id)(
            {"enableRateLimit": True, "timeout": 20000, "options": {"defaultType": "swap"}}
        )
        self._symbols: set[str] = set()
        self._spot_ex = None                               # chỉ được gán SAU KHI load_markets thành công
        self._spot_map: dict[str, str] = {}                # BASE -> ký hiệu spot USDT
        self._spot_task = None
        self._spot_retry_at = 0.0

    async def load(self) -> None:
        await self.ex.load_markets()
        self._symbols = {
            s
            for s, m in self.ex.markets.items()
            if m.get("swap") and m.get("linear") and m.get("quote") == "USDT" and m.get("active") is not False
        }
        self._by_base = {}
        for sym in sorted(self._symbols, key=len):                 # ưu tiên ký hiệu ngắn nhất (vd. PEPE thay vì 1000PEPE nếu có cả hai)
            self._by_base.setdefault(self.base_of(sym), sym)
        log.info("%s: %d cặp USDT perpetual", self.name, len(self._symbols))

    def symbol_for(self, base):
        return getattr(self, "_by_base", {}).get(base)

    async def flush_snapshot(self, min_quote_volume):
        try:
            tickers = await self.ex.fetch_tickers()
        except Exception as e:
            log.warning("%s fetch_tickers lỗi: %s", self.name, e)
            return []
        rows = []
        for s, t in tickers.items():
            if s not in self._symbols:
                continue
            try:
                qv = swap_quote_volume(self.name, t, self.ex.markets.get(s))
                last, hi, lo = float(t.get("last") or 0), float(t.get("high") or 0), float(t.get("low") or 0)
            except (TypeError, ValueError):
                continue
            if qv and float(qv) >= min_quote_volume and last > 0 and hi >= last >= lo > 0:
                rows.append((s, float(qv), last, hi, lo))
        return rows

    async def movers_snapshot(self):
        tickers = await self.ex.fetch_tickers()
        rows = []
        for s, t in tickers.items():
            if s not in self._symbols:
                continue
            try:
                last = float(t.get("last") or 0)
                qv = swap_quote_volume(self.name, t, self.ex.markets.get(s))
                change = t.get("percentage")
                if change is None and t.get("open") and last:
                    change = (last / float(t["open"]) - 1) * 100
                qv, change = float(qv or 0), float(change or 0.0) / 100.0
            except (TypeError, ValueError):
                continue
            if last > 0 and qv > 0 and np.isfinite(change):
                rows.append((s, str(self.ex.markets[s].get("base") or ""), qv, last, change))
        return rows

    def market_meta(self, symbol):
        return self.ex.markets.get(symbol) or {}

    async def top_symbols(self, n, min_quote_volume):
        try:
            tickers = await self.ex.fetch_tickers()
        except Exception as e:
            log.warning("%s fetch_tickers lỗi: %s", self.name, e)
            return []
        rows = []
        for s, t in tickers.items():
            if s not in self._symbols:
                continue
            qv = swap_quote_volume(self.name, t, self.ex.markets.get(s))
            if qv and qv >= min_quote_volume:
                rows.append((s, float(qv)))
        rows.sort(key=lambda x: -x[1])
        return rows if n <= 0 else rows[:n]

    async def market_snapshot(self, n, min_quote_volume):
        try:
            tickers = await self.ex.fetch_tickers()
        except Exception as e:
            log.warning("%s fetch_tickers lỗi: %s", self.name, e)
            return []
        rows = []
        for s, t in tickers.items():
            if s not in self._symbols:
                continue
            qv = swap_quote_volume(self.name, t, self.ex.markets.get(s))
            change = t.get("percentage")
            if change is None and t.get("open") and t.get("last"):
                change = (float(t["last"]) / float(t["open"]) - 1) * 100
            if qv and qv >= min_quote_volume:
                rows.append((s, float(qv), float(change or 0.0) / 100.0))
        rows.sort(key=lambda x: -x[1])
        return rows if n <= 0 else rows[:n]

    async def ohlcv(self, symbol, timeframe, limit):
        try:
            raw = await self.ex.fetch_ohlcv(symbol, timeframe, limit=limit)
        except Exception as e:
            log.debug("%s ohlcv %s %s lỗi: %s", self.name, symbol, timeframe, e)
            return None
        if not raw:
            return None
        df = pd.DataFrame(raw, columns=["ts", "open", "high", "low", "close", "volume"])
        now_ms = int(time.time() * 1000)
        return df[df.ts + TF_MS[timeframe] <= now_ms].reset_index(drop=True)

    async def funding(self, symbol):
        try:
            r = await self.ex.fetch_funding_rate(symbol)
            v = r.get("fundingRate")
            return float(v) if v is not None else None
        except Exception as e:
            log.debug("%s funding %s lỗi: %s", self.name, symbol, e)
            return None

    async def open_interest(self, symbol, timeframe, limit=10):
        """Chuỗi OI quy về USD. Sàn chỉ trả số lượng coin -> nhân với giá hiện tại; không có giá thì trả None
        (không cộng lẫn đơn vị: aggregate_oi_change cộng các chuỗi USD nên mọi chuỗi phải cùng đơn vị)."""
        if not self.ex.has.get("fetchOpenInterestHistory"):
            return None
        try:
            rows = await self.ex.fetch_open_interest_history(symbol, timeframe, limit=limit)
            px = None
            if any(r.get("openInterestValue") is None for r in rows):
                px = await self.last_price(symbol)
            vals, idx = [], []
            for r in rows:
                v = r.get("openInterestValue")
                if v is None:
                    a_ = r.get("openInterestAmount")
                    v = float(a_) * px if (a_ is not None and px) else None
                if v is not None and float(v) > 0 and np.isfinite(float(v)):
                    vals.append(float(v))
                    idx.append(int(r.get("timestamp") or 0))
            if len(vals) < 5:
                return None
            # 5.2.1: giữ mốc thời gian (ms) làm index -> luật kích nổ so OI đúng mốc như kiểm định; code cũ dùng .iloc vẫn đúng
            return pd.Series(vals, index=idx if all(idx) else None)
        except Exception as e:
            log.debug("%s OI %s lỗi: %s", self.name, symbol, e)
            return None

    async def oi_series(self, symbol, timeframe, limit=30):
        if not self.ex.has.get("fetchOpenInterestHistory"):
            return None, None
        try:
            rows = await self.ex.fetch_open_interest_history(symbol, timeframe, limit=limit)
        except Exception as e:
            log.debug("%s OI %s lỗi: %s", self.name, symbol, e)
            return None, None
        for field, kind in (("openInterestAmount", "amount"), ("openInterestValue", "value")):
            vals, idx = [], []
            for r in rows or []:
                try:
                    v = float(r.get(field))
                except (TypeError, ValueError):
                    continue
                if v > 0 and np.isfinite(v):
                    vals.append(v)
                    idx.append(int(r.get("timestamp") or 0))
            if len(vals) >= 5 and len(vals) >= 0.8 * len(rows):
                return pd.Series(vals, index=idx if all(idx) else None), kind
        return None, None

    async def funding_8h(self, symbol):
        try:
            r = await self.ex.fetch_funding_rate(symbol)
            v = r.get("fundingRate")
            if v is None:
                return None
            hours = interval_hours(r.get("interval"))
            return float(v) * 8.0 / hours if hours else float(v)
        except Exception as e:
            log.debug("%s funding %s lỗi: %s", self.name, symbol, e)
            return None

    async def funding_history(self, symbol, limit=10):
        """[(ms, funding đã chốt)] gần nhất — luật kích nổ dùng TB 3 kỳ đã chốt như kiểm định. None nếu sàn không hỗ trợ."""
        if not self.ex.has.get("fetchFundingRateHistory"):
            return None
        try:
            rows = await self.ex.fetch_funding_rate_history(symbol, limit=limit)
            out = []
            for r in rows or []:
                t, f = r.get("timestamp"), r.get("fundingRate")
                if t is not None and f is not None and np.isfinite(float(f)):
                    out.append((int(t), float(f)))
            return sorted(out) or None
        except Exception as e:
            log.debug("%s funding history %s lỗi: %s", self.name, symbol, e)
            return None

    async def taker_flow(self, symbol, limit=100):
        try:
            trades = await self.ex.fetch_trades(symbol, limit=limit)
        except Exception as e:
            log.debug("%s trades %s lỗi: %s", self.name, symbol, e)
            return None
        try:
            return taker_from_trades(trades)
        except Exception as e:                                   # 5.0.6: dữ liệu lạ -> bỏ nguồn, không ném lỗi
            log.debug("%s trades %s dữ liệu lạ: %s", self.name, symbol, e)
            return None

    async def orderbook_imbalance(self, symbol, depth_pct=0.01):
        try:
            ob = await self.ex.fetch_order_book(symbol, limit=50)
        except Exception as e:
            log.debug("%s orderbook %s lỗi: %s", self.name, symbol, e)
            return None
        try:
            return book_imbalance(ob, depth_pct)
        except Exception as e:
            log.debug("%s orderbook %s dữ liệu lạ: %s", self.name, symbol, e)
            return None

    async def _init_spot(self):
        import ccxt.async_support as ccxt

        cls_id = SPOT_CLASS.get(self.name, CCXT_ALIASES.get(self.name, self.name))
        ex = getattr(ccxt, cls_id)({"enableRateLimit": True, "timeout": 15000, "options": {"defaultType": "spot"}})
        try:
            await ex.load_markets()
        except BaseException:
            try:
                await ex.close()
            except Exception:
                pass
            raise
        m = {}
        for s, mk in ex.markets.items():
            if mk.get("spot") and mk.get("quote") == "USDT" and mk.get("active") is not False:
                m.setdefault(str(mk.get("base", "")).upper(), s)
        self._spot_map, self._spot_ex = m, ex              # gán sau cùng: không bao giờ để client dở dang

    async def spot_context(self, base):
        """Spot lazy. Việc khởi tạo chạy trong task riêng (shield) nên timeout của người gọi không làm hỏng client;
        lỗi khởi tạo -> thử lại sau 5 phút."""
        try:
            if self._spot_ex is None:
                if time.time() < self._spot_retry_at:
                    return None
                if self._spot_task is None:
                    self._spot_task = asyncio.ensure_future(self._init_spot())
                    self._spot_task.add_done_callback(lambda t: t.cancelled() or t.exception())   # tránh cảnh báo 'never retrieved'
                try:
                    await asyncio.shield(self._spot_task)
                except asyncio.CancelledError:
                    raise                                   # người gọi bị hủy (timeout): task khởi tạo vẫn chạy tiếp ở nền
                except Exception:
                    self._spot_task, self._spot_retry_at = None, time.time() + 300
                    raise
                self._spot_task = None
            sym = self._spot_map.get(base.upper())
            if not sym:
                return None
            t = await self._spot_ex.fetch_ticker(sym)
            qv, last = t.get("quoteVolume"), t.get("last")
            return {"available": True, "symbol": sym, "quote_volume": float(qv) if qv else None, "last": float(last) if last else None}
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.debug("%s spot %s lỗi: %s", self.name, base, e)
            return None

    async def last_price(self, symbol):
        try:
            t = await self.ex.fetch_ticker(symbol)
            v = t.get("last")
            return float(v) if v is not None else None
        except Exception as e:
            log.debug("%s last_price %s lỗi: %s", self.name, symbol, e)
            return None

    def base_of(self, symbol):
        return normalize_base(self.ex.markets[symbol]["base"])

    def contract_sizes(self):
        """{id gốc: kích thước hợp đồng (đơn vị coin)} cho các hợp đồng USDT tuyến tính — OKX báo thanh lý theo số hợp đồng."""
        out = {}
        for s in self._symbols:
            m = self.ex.markets[s]
            if m.get("contractSize"):
                out[m["id"]] = float(m["contractSize"])
        return out

    def native_id(self, symbol):
        """Id gốc của sàn (vd 'BTCUSDT', 'BTC-USDT-SWAP') dùng cho kênh WebSocket."""
        return self.ex.markets[symbol]["id"]

    async def close(self):
        await self.ex.close()
        if self._spot_ex is not None:
            await self._spot_ex.close()


# Giai đoạn 2 (khi có API key): triển khai CoinglassProvider(DataProvider) trả về
# funding / OI / thanh lý / long-short đã tổng hợp nhiều sàn, rồi bổ sung vào scanner.


# ---------------------------------------------------------------- 5.0.6: parser chịu lỗi cho dòng lệnh / sổ lệnh
def _num(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v == v and v not in (float("inf"), float("-inf")) else None


def swap_quote_volume(exchange_id: str, t: dict, market: dict | None) -> float | None:
    """5.9.1: volume 24h quy ra USDT của một hợp đồng perp, đúng ĐƠN VỊ trên từng sàn.
    Lỗi cũ: OKX không trả quoteVolume cho hợp đồng, còn baseVolume của nó là SỐ HỢP ĐỒNG (1 hợp đồng BTC = 0,01 BTC, DOGE = 1000 DOGE)
    -> "baseVolume × giá" thổi volume BTC lên 100 lần, ép DOGE xuống 1000 lần. OKX: lấy volCcy24h (số coin) × giá;
    thiếu trường đó thì số hợp đồng × cỡ hợp đồng × giá. Sàn khác: quoteVolume của sàn; thiếu thì baseVolume × giá."""
    last = _num(t.get("last"))
    info = t.get("info") if isinstance(t.get("info"), dict) else {}
    if str(exchange_id).lower().startswith("okx"):
        vc = _num(info.get("volCcy24h"))                           # hợp đồng: tính bằng coin gốc
        if vc is not None and last:
            return vc * last
        bv, cs = _num(t.get("baseVolume")), _num((market or {}).get("contractSize"))
        return bv * cs * last if bv is not None and cs and last else None
    qv = _num(t.get("quoteVolume"))
    if qv is not None:
        return qv
    bv = _num(t.get("baseVolume"))
    return bv * last if bv is not None and last else None


def interval_hours(x) -> float | None:
    """'8h' -> 8, '4h' -> 4, '60m' -> 1, 8 -> 8. Không đọc được -> None."""
    if x is None:
        return None
    s = str(x).strip().lower()
    try:
        if s.endswith("h"):
            v = float(s[:-1])
        elif s.endswith("m"):
            v = float(s[:-1]) / 60
        else:
            v = float(s)
    except ValueError:
        return None
    return v if 0.25 <= v <= 24 else None


def taker_from_trades(trades):
    buy = sell = 0.0
    n = 0
    ts = [_num(t.get("timestamp")) for t in trades or [] if isinstance(t, dict)]
    ts = [x for x in ts if x]
    for t in trades or []:
        if not isinstance(t, dict):
            continue
        side = str(t.get("side") or "").lower()
        if side not in ("buy", "sell"):
            continue
        cost = _num(t.get("cost"))
        if cost is None:
            a, p = _num(t.get("amount")), _num(t.get("price"))
            cost = a * p if a is not None and p is not None else None
        if not cost or cost <= 0:
            continue
        if side == "buy":
            buy += cost
        else:
            sell += cost
        n += 1
    total = buy + sell
    if total <= 0 or n == 0:
        return None
    return {"buy_usd": buy, "sell_usd": sell, "imbalance": (buy - sell) / total, "trades": n,
            "span_s": (max(ts) - min(ts)) / 1000.0 if len(ts) >= 2 else None}       # 5.9: các lệnh này trải trong bao lâu


def _levels(rows):
    out = []
    for lv in rows or []:
        if not isinstance(lv, (list, tuple)) or len(lv) < 2:      # một số sàn trả [giá, khối lượng, số lệnh, ...]
            continue
        px, sz = _num(lv[0]), _num(lv[1])
        if px and sz and px > 0 and sz > 0:
            out.append((px, sz))
    return out


def book_imbalance(ob, depth_pct=0.01):
    if not isinstance(ob, dict):
        return None
    bids, asks = _levels(ob.get("bids")), _levels(ob.get("asks"))
    if not bids or not asks:
        return None
    mid = (max(p for p, _ in bids) + min(p for p, _ in asks)) / 2
    lo, hi = mid * (1 - depth_pct), mid * (1 + depth_pct)
    bid_usd = sum(p * s for p, s in bids if p >= lo)
    ask_usd = sum(p * s for p, s in asks if p <= hi)
    total = bid_usd + ask_usd
    if total <= 0:
        return None
    return {"bid_usd": bid_usd, "ask_usd": ask_usd, "imbalance": (bid_usd - ask_usd) / total, "mid": mid}

"""Symbol classification helpers, extracted VERBATIM from signal-bot v5.9.3 `movers.py`
(lines 27-159, the constant tables plus sector_name/_meta_text/stock_ticker/crypto_sector/stock_group/classify).

Pre-hackathon code: written before 1 Dec 2026 for the author's private Telegram signal bot. Labels are Vietnamese
because that bot is Vietnamese; the hackathon code maps them to English where they are shown.
"""
from __future__ import annotations

STABLE = {"USDC", "FDUSD", "TUSD", "USDE", "DAI", "USDP", "BUSD", "PYUSD", "USD1", "EUR", "EURC", "USTC", "SUSD", "USDD"}

STOCK_GROUPS = {
    "Chip/AI": "NVDA AMD TSM AVGO MU INTC SMCI ARM ASML QCOM MRVL AMAT LRCX STM SITM ANET DELL SNDK SKHYNIX SKHY SAMSUNG CRWV NBIS AXTI WDC",
    "Big Tech/Phần mềm": "AAPL MSFT GOOGL GOOG AMZN META NFLX ORCL PLTR CRM ADBE SNOW PATH TTWO UBER SHOP APP",
    "Xe điện": "TSLA RIVN NIO LCID XPEV LI",
    "Cổ phiếu crypto": "COIN MSTR HOOD CRCL MARA RIOT GLXY BMNR SBET CLSK IREN BLSH",
    "ETF/Chỉ số": "SPY QQQ IWM DIA VOO TQQQ SQQQ EWY EIDO EWJ FXI SOXL SOXS SOXX ARKK KORU MUU SNXX NVDL TSLL US500 US100 US30 NAS100 SPX500 NDX",
    "Hàng hóa": "XAU XAG XPT XPD GLD SLV PAXG XAUT USO WTI BRENT UKOIL USOIL NATGAS COPPER CL BZ",
    "Y tế": "LLY MRK MRNA UNH PFE NVO TEM JNJ ABBV",
    "Tài chính": "JPM BAC GS MS BRK WFC PYPL SOFI",
    "Trung Quốc": "BABA PDD JD BIDU",
    "Năng lượng/Lượng tử": "IONQ RGTI QBTS SMR OKLO CEG XOM EQT",
}
STOCK_GROUP = {t: g for g, ts in STOCK_GROUPS.items() for t in ts.split()}
# Mã trùng tên với coin đang có perp (hoặc quá ngắn): CHỈ coi là stock khi sàn tự gắn nhãn TradFi/Stock hoặc có hậu tố.
AMBIGUOUS = {"META", "GS", "MS", "LI", "APP", "ARM", "MU", "TEM", "PATH", "STM", "SMR", "NDX", "DELL", "V", "MA", "DIA", "JD", "CL", "BZ"}
NAME_ALIASES = {"NVIDIA": "NVDA", "TESLA": "TSLA", "SILVER": "XAG", "MICROSOFT": "MSFT", "AMAZON": "AMZN", "ALPHABET": "GOOGL",
                "NETFLIX": "NFLX", "COINBASE": "COIN", "MICROSTRATEGY": "MSTR", "PALANTIR": "PLTR", "ROBINHOOD": "HOOD"}   # MEXC: tên công ty
ETF_PREFIXES = ("CSOP",)                       # CSOPSK2LHKD, CSOPSAMSUNG2L...: ETF đòn bẩy CSOP (Bitget không gắn nhãn TradFi)
STOCK_SUFFIXES = ("STOCK", "X", "ON")          # NVDASTOCK (MEXC), TSLAX (xStocks), TSLAON (Ondo)
META_KEYS = ("type", "category", "sub", "tag", "sector", "group", "zone")
META_WORDS = ("TRADFI", "TRADIFI", "STOCK", "EQUIT", "COMMODIT", "METAL", "FOREX", "ETF")

CRYPTO_SECTORS = {
    "AI": "FET TAO RENDER WLD AIXBT VIRTUAL AI16Z ARKM GRT IO KAITO NEAR ICP AKT GRASS COOKIE SAHARA ZEREBRO PROMPT",
    "Meme": "DOGE SHIB PEPE WIF BONK FLOKI FARTCOIN PENGU TRUMP POPCAT MEW BRETT MOODENG PNUT TURBO NEIRO BOME MEME DOGS "
            "PUMP PUMPFUN SPX GOAT GIGA MOG BABYDOGE USELESS",
    "Layer-1": "BTC ETH SOL BNB ADA AVAX SUI APT TON TRX DOT ATOM SEI INJ HBAR ALGO KAS XLM XRP LTC BCH ETC S FTM BERA HYPE "
               "MON IP TIA EGLD FLOW ICX WAVES",
    "Layer-2": "ARB OP POL MATIC STRK ZK MNT IMX METIS MANTA BLAST LINEA SCR TAIKO ZRO",
    "DeFi": "UNI AAVE LINK MKR CRV LDO PENDLE ENA JUP RAY DYDX GMX SNX COMP CAKE SUSHI 1INCH ONDO MORPHO EIGEN ETHFI JTO "
            "RUNE ZRX BAL AERO ORCA SKY",
    "Game/Metaverse": "AXS SAND MANA GALA APE YGG PIXEL RON BEAM ILV MAGIC NOT HMSTR CATI",
    "Hạ tầng/DePIN": "FIL AR STX THETA HNT IOTX PYTH W API3 BAND ANKR LPT RLC AXL ZETA DYM ALT OMNI",
    "Riêng tư": "XMR ZEC DASH ZEN ROSE SCRT",
    "Coin sàn": "OKB BGB GT MX CRO KCS LEO",
}
CRYPTO_SECTOR = {t: g for g, ts in CRYPTO_SECTORS.items() for t in ts.split()}
SECTOR_VI = {"Layer-1": "Layer-1", "Layer-2": "Layer-2", "Infrastructure": "Hạ tầng/DePIN", "DePIN": "Hạ tầng/DePIN",
             "Payment": "Thanh toán", "Storage": "Lưu trữ", "Privacy": "Riêng tư", "Metaverse": "Game/Metaverse",
             "Gaming": "Game/Metaverse", "NFT": "NFT", "Meme": "Meme", "AI": "AI", "DeFi": "DeFi", "RWA": "RWA", "PoW": "PoW"}
OTHER = "Khác"
_SECTOR_ALIASES = {"alpha": "Binance Alpha", "layer1": "Layer-1", "l1": "Layer-1", "layer2": "Layer-2", "l2": "Layer-2", "meme": "Meme", "memes": "Meme",
                   "ai": "AI", "aiagent": "AI", "aiagents": "AI", "defi": "DeFi", "infrastructure": "Hạ tầng/DePIN",
                   "infra": "Hạ tầng/DePIN", "depin": "Hạ tầng/DePIN", "storage": "Hạ tầng/DePIN", "oracle": "Hạ tầng/DePIN",
                   "gaming": "Game/Metaverse", "gamefi": "Game/Metaverse", "metaverse": "Game/Metaverse", "nft": "Game/Metaverse",
                   "privacy": "Riêng tư", "payment": "Thanh toán", "payments": "Thanh toán", "rwa": "RWA", "pow": "PoW"}


_NOT_A_SECTOR = {"crypto", "cryptocurrency", "coin", "coins", "token", "tokens", "altcoin", "altcoins", "other", "others", "none", "na",
                 "usdt", "perpetual", "perp", "futures", "swap", "default", "normal", "common"}


def sector_name(raw) -> str:
    """Tên ngành do sàn gắn (Binance: 'Layer-1', 'Layer 1', 'AI Agent'...) -> tên chuẩn dùng chung với bảng có sẵn."""
    s = str(raw or "").strip()
    key = "".join(ch for ch in s.lower() if ch.isalnum())
    if key in _NOT_A_SECTOR:                                         # "Crypto", "Coin"...: nhãn chung chung của sàn, không phải mảng
        return OTHER
    return _SECTOR_ALIASES.get(key) or SECTOR_VI.get(s) or s or OTHER


def _meta_text(market: dict) -> str:
    info = (market or {}).get("info") or {}
    out = []
    if isinstance(info, dict):
        for k, v in info.items():
            if any(w in str(k).lower() for w in META_KEYS) and isinstance(v, (str, list, tuple)):
                out.append(" ".join(map(str, v)) if isinstance(v, (list, tuple)) else v)
    return " ".join(out).upper()


def stock_ticker(raw_base: str, extra=()) -> str | None:
    """Mã cổ phiếu/ETF/hàng hóa chuẩn nếu nhận ra qua TÊN (hậu tố hoặc danh sách không trùng coin), ngược lại None."""
    b = str(raw_base or "").upper()
    known = set(STOCK_GROUP) | {x.upper() for x in extra}
    if b.endswith("STOCK") and len(b) > 5:
        return b[:-5]
    if b.startswith(ETF_PREFIXES) and len(b) >= 7:
        return b
    if b in NAME_ALIASES:
        return NAME_ALIASES[b]
    for suf in ("X", "ON"):
        stem = b[:-len(suf)]                                         # MUX, LION... là coin: gốc trùng tên coin thì không tách hậu tố
        if b.endswith(suf) and stem in known and stem not in AMBIGUOUS and len(stem) >= 3:
            return b[:-len(suf)]
    if b in known and b not in AMBIGUOUS:
        return b
    return None


LOW_INFO_TAGS = {"pow", "pos", "alpha"}        # nhãn của sàn nói về cơ chế/nơi niêm yết, không phải câu chuyện của coin


def crypto_sector(base: str, tags=None) -> str:
    """5.9.2: mảng của một token KHÔNG được phụ thuộc sàn nào đang thanh khoản nhất.
    Dữ liệu thật: BTC là 'Layer-1' khi OKX dẫn đầu nhưng thành 'PoW' khi Binance dẫn đầu; XMR/ZEC/DASH từ 'Riêng tư' thành 'PoW'.
    Thứ tự: bảng có sẵn -> nhãn có nghĩa đầu tiên của sàn (Binance) -> nhãn ít thông tin (PoW, Alpha) -> 'Khác'."""
    if base in CRYPTO_SECTOR:
        return CRYPTO_SECTOR[base]
    low = None
    for raw in (tags if isinstance(tags, (list, tuple)) else ()):
        name = sector_name(raw)
        if name == OTHER:
            continue
        if "".join(ch for ch in str(raw).lower() if ch.isalnum()) in LOW_INFO_TAGS:
            low = low or name
            continue
        return name
    return low or OTHER


def stock_group(t: str) -> str:
    return STOCK_GROUP.get(t) or ("ETF/Chỉ số" if t.startswith(ETF_PREFIXES) else "Cổ phiếu khác")


def classify(raw_base: str, market: dict | None = None, extra_stocks=(), not_stocks=()) -> tuple[str, str, str]:
    """-> (loại 'stock'|'crypto', mã chuẩn, mảng). Thứ tự: danh sách loại trừ của người dùng, nhãn của sàn, tên mã."""
    b = str(raw_base or "").upper()
    deny = {x.upper() for x in not_stocks}
    text = _meta_text(market or {})
    tick = stock_ticker(b, extra_stocks)
    if b not in deny and (tick is None or tick not in deny):
        if any(w in text for w in META_WORDS):                       # sàn tự gắn nhãn TradFi/Stock
            t = tick or b
            return "stock", t, stock_group(t)
        if tick is not None:
            return "stock", tick, stock_group(tick)
    sub = ((market or {}).get("info") or {}).get("underlyingSubType") if isinstance((market or {}).get("info"), dict) else None
    return "crypto", b, crypto_sector(b, sub)



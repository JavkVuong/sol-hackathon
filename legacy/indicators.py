import pandas as pd


def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False).mean()


def extension(df: pd.DataFrame, n: int = 20) -> float:
    return float(df.close.iloc[-1] / ema(df.close, n).iloc[-1] - 1)


def swings(df: pd.DataFrame, k: int = 3):
    """Swing high/low dạng fractal: k nến mỗi bên, chỉ được xác nhận sau k nến (nến cuối không thể là swing)."""
    hi, lo = df.high.values, df.low.values
    sh, sl = [], []
    for i in range(k, len(df) - k):
        if hi[i] > hi[i - k:i].max() and hi[i] >= hi[i + 1:i + k + 1].max():
            sh.append((i, float(hi[i])))
        if lo[i] < lo[i - k:i].min() and lo[i] <= lo[i + 1:i + k + 1].min():
            sl.append((i, float(lo[i])))
    return sh, sl


def smc_features(df: pd.DataFrame, swing: int = 3) -> dict:
    """SMC dạng luật cứng trên nến đã đóng (xấp xỉ có thể lập trình, KHÔNG phải đọc dòng lệnh thực).

    - BOS: nến vừa đóng là nến ĐẦU TIÊN đóng cửa vượt swing high/low gần nhất (đã xác nhận).
    - CHoCH: BOS ngược xu hướng trước đó (xu hướng suy ra từ 2 swing gần nhất).
    - Sweep: râu nến quét qua swing rồi đóng cửa quay lại, nến hiện tại xác nhận.
    - FVG: khoảng trống nến i-2 / i (>= 0.2 ATR) trong 2 nến gần nhất.
    - Order block: nến thân lớn + volume cao cùng hướng, ngay sau một nến ngược màu gần đây.
    Điểm mỗi hướng: BOS 35 + CHoCH 20 + FVG 20 + Sweep 20 + OB 5 (tối đa 100).
    """
    keys = ("bos", "choch", "fvg", "sweep", "order_block")
    out = {f"{k}_{d}": 0.0 for k in keys for d in ("long", "short")}
    out.update(score_long=0.0, score_short=0.0, score=0.0, trend="range", fvg_zone_long=None, fvg_zone_short=None)
    n = len(df)
    if n < 6 * swing + 10:
        return out
    sh, sl = swings(df, swing)
    if len(sh) < 2 or len(sl) < 2:
        return out
    (i_h, lvl_h), (i_l, lvl_l) = sh[-1], sl[-1]
    trend = ("bull" if lvl_h > sh[-2][1] and lvl_l > sl[-2][1]
             else "bear" if lvl_h < sh[-2][1] and lvl_l < sl[-2][1] else "range")
    o, h, l, c = df.open.values, df.high.values, df.low.values, df.close.values
    v = df.volume.values

    bos_l = float(c[-1] > lvl_h and bool((c[i_h + 1:-1] <= lvl_h).all()))
    bos_s = float(c[-1] < lvl_l and bool((c[i_l + 1:-1] >= lvl_l).all()))
    choch_l, choch_s = float(bos_l and trend == "bear"), float(bos_s and trend == "bull")
    sweep_l = sweep_s = 0.0
    for j in (n - 1, n - 2):
        if l[j] < lvl_l and c[j] > lvl_l and c[-1] > lvl_l and c[-1] > o[-1]:
            sweep_l = 1.0
        if h[j] > lvl_h and c[j] < lvl_h and c[-1] < lvl_h and c[-1] < o[-1]:
            sweep_s = 1.0
    atr = float((h - l)[-14:].mean())
    fvg_l = fvg_s = 0.0
    z_l = z_s = None
    for j in (n - 1, n - 2):
        if l[j] - h[j - 2] >= 0.2 * atr:
            fvg_l, z_l = 1.0, (float(h[j - 2]), float(l[j]))
        if l[j - 2] - h[j] >= 0.2 * atr:
            fvg_s, z_s = 1.0, (float(h[j]), float(l[j - 2]))
    body, rng = abs(c[-1] - o[-1]), max(h[-1] - l[-1], 1e-12)
    vbase = v[-21:-1].mean() if n > 21 else v[:-1].mean()
    strong = body / rng >= 0.6 and vbase > 0 and v[-1] / vbase >= 1.5
    prior_bear = any(c[j] < o[j] for j in range(n - 2, max(n - 9, 0), -1))
    prior_bull = any(c[j] > o[j] for j in range(n - 2, max(n - 9, 0), -1))
    ob_l = float(strong and c[-1] > o[-1] and prior_bear)    # nến xanh mạnh sau nến đỏ
    ob_s = float(strong and c[-1] < o[-1] and prior_bull)    # nến đỏ mạnh sau nến xanh

    out.update(bos_long=bos_l, bos_short=bos_s, choch_long=choch_l, choch_short=choch_s, fvg_long=fvg_l, fvg_short=fvg_s,
               sweep_long=sweep_l, sweep_short=sweep_s, order_block_long=ob_l, order_block_short=ob_s,
               fvg_zone_long=z_l, fvg_zone_short=z_s, trend=trend)
    out["score_long"] = 35 * bos_l + 20 * choch_l + 20 * fvg_l + 20 * sweep_l + 5 * ob_l
    out["score_short"] = 35 * bos_s + 20 * choch_s + 20 * fvg_s + 20 * sweep_s + 5 * ob_s
    out["score"] = max(out["score_long"], out["score_short"])
    return out


def recent_volume_ratio(df: pd.DataFrame, lookback: int, k: int = 12) -> float:
    """Tỷ lệ volume/TB lớn nhất trong k nến đã đóng gần nhất (spike có thể nằm ở nến BOS/SOS/spring, không nhất thiết là nến cuối)."""
    v = df.volume.values
    best = 0.0
    for t in range(max(1, len(v) - k), len(v)):
        base = v[max(0, t - lookback):t].mean()
        if base > 0:
            best = max(best, float(v[t] / base))
    return best

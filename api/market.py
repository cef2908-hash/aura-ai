from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, urlencode
from datetime import datetime
import urllib.request
import json
import os
import math

# Supported intervals for each provider.
TWELVE_INTERVALS = {
    "1m": "1min", "3m": "3min", "5m": "5min",
    "15m": "15min", "30m": "30min", "1h": "1h",
    "4h": "4h", "1d": "1day",
}
BINANCE_INTERVALS = {"1m", "3m", "5m", "15m", "30m", "1h", "4h", "1d"}
KRAKEN_INTERVALS = {
    "1m": 1, "5m": 5, "15m": 15, "30m": 30,
    "1h": 60, "4h": 240, "1d": 1440,
}
CRYPTO_BINANCE = {
    "BTC/USD": "BTCUSDT", "ETH/USD": "ETHUSDT",
    "BNB/USD": "BNBUSDT", "SOL/USD": "SOLUSDT",
}
CRYPTO_KRAKEN = {
    "BTC/USD": "XBTUSD", "ETH/USD": "ETHUSD",
    "BNB/USD": "BNBUSD", "SOL/USD": "SOLUSD",
}
FOREX_ALIASES = {
    "EURUSD": "EUR/USD", "GBPUSD": "GBP/USD",
    "USDJPY": "USD/JPY", "USDCHF": "USD/CHF",
    "USDCAD": "USD/CAD", "AUDUSD": "AUD/USD",
    "NZDUSD": "NZD/USD", "EURGBP": "EUR/GBP",
    "EURJPY": "EUR/JPY", "GBPJPY": "GBP/JPY",
    "AUDJPY": "AUD/JPY", "XAUUSD": "XAU/USD",
    "XAGUSD": "XAG/USD",
}

def normalize_pair(raw):
    pair = (raw or "").strip().upper().replace(" ", "")
    # Remove common broker suffixes, but never guess an unknown instrument.
    for suffix in (".R", "C", "M", ".A", "_PRO"):
        if pair.endswith(suffix) and len(pair) > len(suffix):
            candidate = pair[:-len(suffix)]
            if candidate in FOREX_ALIASES or candidate in CRYPTO_BINANCE:
                pair = candidate
                break
    if pair in FOREX_ALIASES:
        return FOREX_ALIASES[pair]
    if "/" not in pair and len(pair) == 6 and pair.isalpha():
        return pair[:3] + "/" + pair[3:]
    if pair in CRYPTO_BINANCE:
        return pair
    if "/" in pair and len(pair.split("/")) == 2:
        return pair
    raise ValueError("Pair tidak valid. Gunakan format EUR/USD, XAU/USD, BTC/USD, dan sebagainya.")

def fetch_json(url):
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "AURA-AI/2.0", "Accept": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        body = resp.read().decode("utf-8")
        return json.loads(body)

def validate_rows(rows, source):
    if not isinstance(rows, list) or len(rows) < 55:
        raise RuntimeError(f"{source}: candle tidak cukup (minimal 55 candle).")
    clean = []
    for row in rows:
        try:
            clean.append({
                "time": row.get("time"),
                "open": float(row["open"]),
                "high": float(row["high"]),
                "low": float(row["low"]),
                "close": float(row["close"]),
                "volume": float(row.get("volume") or 0),
            })
        except (KeyError, TypeError, ValueError):
            continue
    clean.sort(key=lambda x: str(x["time"] or ""))
    if len(clean) < 55:
        raise RuntimeError(f"{source}: data candle valid kurang dari 55.")
    for c in clean:
        if not all(math.isfinite(c[k]) for k in ("open", "high", "low", "close", "volume")):
            raise RuntimeError(f"{source}: ditemukan nilai candle tidak valid.")
        if c["high"] < max(c["open"], c["close"], c["low"]) or c["low"] > min(c["open"], c["close"], c["high"]):
            raise RuntimeError(f"{source}: struktur OHLC tidak valid.")
    return clean[-200:]

def fetch_twelvedata(pair, tf):
    api_key = os.environ.get("TWELVEDATA_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("TWELVEDATA_API_KEY belum dipasang di Vercel Environment Variables.")
    interval = TWELVE_INTERVALS.get(tf)
    if not interval:
        raise ValueError(f"Timeframe {tf} tidak didukung.")
    params = urlencode({
        "symbol": pair,
        "interval": interval,
        "outputsize": 200,
        "order": "ASC",
        "apikey": api_key,
    })
    data = fetch_json("https://api.twelvedata.com/time_series?" + params)
    if data.get("status") == "error" or data.get("code"):
        raise RuntimeError("Twelve Data: " + str(data.get("message", data.get("code", "permintaan gagal"))))
    vals = data.get("values")
    if not vals:
        raise RuntimeError("Twelve Data tidak mengembalikan candle untuk pair/timeframe ini.")
    rows = [{
        "time": v.get("datetime"),
        "open": v.get("open"), "high": v.get("high"),
        "low": v.get("low"), "close": v.get("close"),
        "volume": v.get("volume", 0),
    } for v in vals]
    return validate_rows(rows, "Twelve Data"), "twelvedata"

def fetch_binance(pair, tf):
    symbol = CRYPTO_BINANCE.get(pair)
    if not symbol:
        raise RuntimeError("Pair bukan aset crypto yang didukung Binance.")
    if tf not in BINANCE_INTERVALS:
        raise ValueError(f"Binance tidak mendukung timeframe {tf}.")
    params = urlencode({"symbol": symbol, "interval": tf, "limit": 200})
    raw = fetch_json("https://api.binance.com/api/v3/klines?" + params)
    if not isinstance(raw, list) or (raw and isinstance(raw[0], dict) and raw[0].get("code")):
        raise RuntimeError("Binance mengembalikan respons tidak valid.")
    rows = [{
        "time": str(c[0]),
        "open": c[1], "high": c[2], "low": c[3],
        "close": c[4], "volume": c[5],
    } for c in raw]
    return validate_rows(rows, "Binance"), "binance:" + symbol

def fetch_kraken(pair, tf):
    symbol = CRYPTO_KRAKEN.get(pair)
    if not symbol:
        raise RuntimeError("Pair bukan aset crypto yang didukung Kraken.")
    interval = KRAKEN_INTERVALS.get(tf)
    if not interval:
        raise ValueError(f"Kraken tidak mendukung timeframe {tf}.")
    params = urlencode({"pair": symbol, "interval": interval})
    data = fetch_json("https://api.kraken.com/0/public/OHLC?" + params)
    if data.get("error"):
        raise RuntimeError("Kraken: " + str(data["error"]))
    result = data.get("result", {})
    key = next((k for k in result if k != "last"), None)
    if not key:
        raise RuntimeError("Kraken tidak mengembalikan candle.")
    rows = [{
        "time": str(r[0]), "open": r[1], "high": r[2],
        "low": r[3], "close": r[4], "volume": r[6],
    } for r in result[key]]
    return validate_rows(rows, "Kraken"), "kraken:" + symbol

def fetch_market(pair, tf):
    # Forex/metals must use an actual FX/metals feed. Never substitute crypto prices.
    is_crypto = pair in CRYPTO_BINANCE
    if not is_crypto:
        return fetch_twelvedata(pair, tf)
    errors = []
    for fn in (fetch_binance, fetch_kraken):
        try:
            return fn(pair, tf)
        except Exception as exc:
            errors.append(str(exc))
    raise RuntimeError("Semua sumber crypto gagal: " + " | ".join(errors))

def ema(values, period):
    if len(values) < period:
        raise ValueError("Data EMA tidak cukup.")
    alpha = 2.0 / (period + 1)
    result = sum(values[:period]) / period
    for value in values[period:]:
        result = alpha * value + (1 - alpha) * result
    return result

def rsi(values, period=14):
    if len(values) <= period:
        raise ValueError("Data RSI tidak cukup.")
    changes = [values[i] - values[i-1] for i in range(1, len(values))]
    gains = [max(x, 0.0) for x in changes]
    losses = [max(-x, 0.0) for x in changes]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))

def atr(candles, period=14):
    trs = []
    for i in range(1, len(candles)):
        c, prev = candles[i], candles[i-1]
        trs.append(max(
            c["high"] - c["low"],
            abs(c["high"] - prev["close"]),
            abs(c["low"] - prev["close"])
        ))
    if len(trs) < period:
        raise ValueError("Data ATR tidak cukup.")
    return sum(trs[-period:]) / period

def price_round(value, pair):
    decimals = 3 if pair.endswith("/JPY") else (2 if pair in ("XAU/USD", "XAG/USD") else 5)
    if pair in CRYPTO_BINANCE:
        decimals = 2
    return round(float(value), decimals)

def analyze(candles, pair):
    closes = [c["close"] for c in candles]
    price = closes[-1]
    e20, e50 = ema(closes, 20), ema(closes, 50)
    rsi14, atr14 = rsi(closes, 14), atr(candles, 14)

    prior = candles[-21:-1]
    swing_high = max(c["high"] for c in prior)
    swing_low = min(c["low"] for c in prior)
    last = candles[-1]
    prev = candles[-2]

    score = 50
    reasons = []
    if e20 > e50:
        score += 15; reasons.append("EMA20 di atas EMA50: bias bullish.")
    elif e20 < e50:
        score -= 15; reasons.append("EMA20 di bawah EMA50: bias bearish.")
    if rsi14 < 35:
        score += 8; reasons.append(f"RSI {rsi14:.1f}: area oversold; bukan sinyal beli tunggal.")
    elif rsi14 > 65:
        score -= 8; reasons.append(f"RSI {rsi14:.1f}: area overbought; bukan sinyal jual tunggal.")

    bos = "NONE"
    if last["close"] > swing_high and prev["close"] <= swing_high:
        bos = "BULLISH"; score += 20; reasons.append("Bullish BOS: candle terakhir menutup di atas swing high sebelumnya.")
    elif last["close"] < swing_low and prev["close"] >= swing_low:
        bos = "BEARISH"; score -= 20; reasons.append("Bearish BOS: candle terakhir menutup di bawah swing low sebelumnya.")

    # Basic three-candle FVG detection on the latest completed candles.
    fvg = None
    a, b, c = candles[-3], candles[-2], candles[-1]
    if c["low"] > a["high"]:
        fvg = {"type": "BULLISH", "low": price_round(a["high"], pair), "high": price_round(c["low"], pair)}
        reasons.append("Bullish FVG terdeteksi pada tiga candle terakhir.")
    elif c["high"] < a["low"]:
        fvg = {"type": "BEARISH", "low": price_round(c["high"], pair), "high": price_round(a["low"], pair)}
        reasons.append("Bearish FVG terdeteksi pada tiga candle terakhir.")

    # Simple liquidity sweep: wick crosses previous range then closes back inside.
    liquidity = None
    if last["high"] > swing_high and last["close"] < swing_high:
        liquidity = "BUY-SIDE SWEEP"; score -= 8
        reasons.append("Buy-side liquidity sweep: wick menembus high lalu close kembali di bawahnya.")
    elif last["low"] < swing_low and last["close"] > swing_low:
        liquidity = "SELL-SIDE SWEEP"; score += 8
        reasons.append("Sell-side liquidity sweep: wick menembus low lalu close kembali di atasnya.")

    # Basic order block proxy: last opposite candle within the 10 bars before BOS.
    order_block = None
    if bos == "BULLISH":
        for candle in reversed(candles[-12:-1]):
            if candle["close"] < candle["open"]:
                order_block = {"type":"BULLISH", "low":price_round(candle["low"],pair), "high":price_round(candle["high"],pair)}
                break
    elif bos == "BEARISH":
        for candle in reversed(candles[-12:-1]):
            if candle["close"] > candle["open"]:
                order_block = {"type":"BEARISH", "low":price_round(candle["low"],pair), "high":price_round(candle["high"],pair)}
                break
    if order_block:
        reasons.append("Kandidat Order Block ditemukan: candle berlawanan terakhir sebelum pergerakan BOS; perlu validasi retest.")

    score = max(0, min(100, score))
    signal = "BUY" if score >= 68 else ("SELL" if score <= 32 else "WAIT")
    if signal == "BUY":
        sl = price - 1.5 * atr14
        tp1, tp2, tp3 = price + 1.5*atr14, price + 2.5*atr14, price + 3.5*atr14
    elif signal == "SELL":
        sl = price + 1.5 * atr14
        tp1, tp2, tp3 = price - 1.5*atr14, price - 2.5*atr14, price - 3.5*atr14
    else:
        sl = tp1 = tp2 = tp3 = None

    # Confidence is a rule-score strength, not a statistical win probability.
    confidence = min(100, abs(score - 50) * 2)
    return {
        "price": price_round(price, pair),
        "signal": signal,
        "score": score,
        "confidence_score_not_win_probability": confidence,
        "entry": price_round(price, pair),
        "sl": price_round(sl, pair) if sl is not None else None,
        "tp1": price_round(tp1, pair) if tp1 is not None else None,
        "tp2": price_round(tp2, pair) if tp2 is not None else None,
        "tp3": price_round(tp3, pair) if tp3 is not None else None,
        "ema20": price_round(e20, pair),
        "ema50": price_round(e50, pair),
        "rsi14": round(rsi14, 2),
        "atr14": price_round(atr14, pair),
        "structure": {"bos": bos, "swing_high": price_round(swing_high,pair), "swing_low": price_round(swing_low,pair)},
        "fvg": fvg,
        "order_block_candidate": order_block,
        "liquidity_sweep": liquidity,
        "reasons": reasons,
        "candle_count": len(candles),
        "last_candle_time": candles[-1]["time"],
    }

class handler(BaseHTTPRequestHandler):
    def _send(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self._send(204, {})

    def do_GET(self):
        qs = parse_qs(urlparse(self.path).query)
        try:
            pair = normalize_pair(qs.get("pair", ["EUR/USD"])[0])
            tf = qs.get("tf", ["5m"])[0].lower()
            if tf not in TWELVE_INTERVALS:
                raise ValueError("Timeframe tidak didukung. Pilih 1m, 3m, 5m, 15m, 30m, 1h, 4h, atau 1d.")
            candles, source = fetch_market(pair, tf)
            result = analyze(candles, pair)
            result.update({
                "ok": True, "pair": pair, "source": source,
                "timeframe": tf,
                "market_data_note": "Data eksternal; harga dapat berbeda dari broker Exness.",
                "signal_note": "WAIT/BUY/SELL adalah hasil aturan teknikal sederhana, bukan rekomendasi atau probabilitas profit.",
            })
            self._send(200, result)
        except ValueError as exc:
            self._send(400, {"ok": False, "error": str(exc)})
        except Exception as exc:
            self._send(502, {"ok": False, "error": str(exc)})

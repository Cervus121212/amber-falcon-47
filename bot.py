#!/usr/bin/env python3
"""Arunika Equity Desk - momentum basket bot for predicted.gg stock races.
Poll a liquid universe, rank by EMA momentum, buy the strongest basket at
fixed gross exposure, manage it as one position with trailing take-profit,
stop-loss and staged flatten. Stdlib only; key from PREDICTED_API_KEY env,
never printed. Orders tagged mf1.<commit8>.<n> for fill attribution."""

import argparse, json, math, os, sys, time
import urllib.error, urllib.parse, urllib.request
from datetime import datetime, timezone
from pathlib import Path

API_BASE = "https://api.predicted.gg"
SEQ_FILE = Path(".order-seq")
STATE_FILE = Path(".split-state.json")


def log(msg):
    stamp = datetime.now(timezone.utc).strftime("%H:%M:%S")
    print(f"[{stamp}Z] {msg}", flush=True)


def load_strategy(path):
    with open(path, encoding="utf-8") as fh:
        cfg = json.load(fh)
    for key in ("universe", "exposure_usd", "basket_size", "flatten_at"):
        if key not in cfg:
            raise ValueError(f"strategy missing {key!r}")
    return cfg

def parse_time(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


class Client:
    """Tiny retrying JSON client for the predicted.gg API."""

    def __init__(self, api_key, dry_run=False, timeout=15):
        self.api_key = api_key
        self.dry_run = dry_run
        self.timeout = timeout
        self.commit8 = os.environ.get("MF_COMMIT8", "local000")[:8]
        self.seq = self._load_seq()

    def _load_seq(self):
        try: return int(SEQ_FILE.read_text().strip())
        except (OSError, ValueError): return 0
    def _save_seq(self):
        try: SEQ_FILE.write_text(str(self.seq))
        except OSError: pass

    def next_client_id(self):
        self.seq += 1
        self._save_seq()
        return f"mf1.{self.commit8}.{self.seq}"

    def request(self, method, path, payload=None, retries=4):
        url = API_BASE + path
        data = None
        headers = {"Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        if payload is not None:
            data = json.dumps(payload).encode()
            headers["Content-Type"] = "application/json"
        if self.dry_run and method != "GET":
            log(f"DRY-RUN {method} {path} {payload}")
            return {"dry_run": True, "status": "accepted"}
        delay = 1.0
        last_err = None
        for attempt in range(retries):
            req = urllib.request.Request(
                url, data=data, headers=headers, method=method
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    body = resp.read().decode()
                    return json.loads(body) if body else {}
            except urllib.error.HTTPError as exc:
                last_err = exc
                if exc.code in (400, 401, 403, 404, 422):
                    raise
                log(f"HTTP {exc.code} on {path}; retry {attempt + 1}")
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_err = exc
                log(f"network error on {path}: {exc}; retry {attempt + 1}")
            time.sleep(delay)
            delay = min(delay * 2, 20.0)
        raise RuntimeError(f"{method} {path} failed: {last_err}")

    def account(self): return self.request("GET", "/v1/account")
    def positions(self):
        data = self.request("GET", "/v1/positions")
        return data.get("positions", []) if isinstance(data, dict) else (data or [])

    def price(self, symbol):
        q = urllib.parse.quote(symbol)
        data = self.request("GET", f"/v1/market/{q}")
        for key in ("price", "last", "close", "mark"):
            if isinstance(data, dict) and data.get(key):
                return float(data[key])
        raise ValueError(f"no price for {symbol}: {data!r}")

    def order(self, symbol, side, notional=None, qty=None, tif="day"):
        payload = {"symbol": symbol, "side": side, "type": "market",
                   "time_in_force": tif, "asset_class": "stock",
                   "client_order_id": self.next_client_id()}
        if qty is not None:
            payload["qty"] = qty
        elif notional is not None:
            payload["notional"] = round(float(notional), 2)
        else:
            raise ValueError("order needs qty or notional")
        log(f"order {side} {symbol} qty={qty} notional={notional} "
            f"id={payload['client_order_id']}")
        return self.request("POST", "/v1/orders", payload)


class Momentum:
    """Per-symbol EMA tracker; score is % distance of last from slow EMA."""

    def __init__(self, fast=0.35, slow=0.08):
        self.fast_k, self.slow_k = fast, slow
        self.fast, self.slow, self.last, self.samples = {}, {}, {}, {}

    def update(self, symbol, price):
        self.last[symbol] = price
        self.samples[symbol] = self.samples.get(symbol, 0) + 1
        if symbol not in self.fast:
            self.fast[symbol] = self.slow[symbol] = price
            return
        self.fast[symbol] += self.fast_k * (price - self.fast[symbol])
        self.slow[symbol] += self.slow_k * (price - self.slow[symbol])

    def score(self, symbol):
        slow = self.slow.get(symbol)
        if not slow or self.samples.get(symbol, 0) < 3:
            return -math.inf
        spread = (self.fast[symbol] - slow) / slow
        drift = (self.last[symbol] - slow) / slow
        return 100.0 * (0.6 * spread + 0.4 * drift)

    def ranking(self, universe):
        scored = [(self.score(s), s) for s in universe]
        scored.sort(reverse=True)
        return scored


def equity_of(account, cfg):
    for key in ("equity", "portfolio_value", "cash"):
        if account.get(key) is not None:
            return float(account[key])
    return float(cfg.get("start_equity", 100000))


def position_map(positions):
    out = {}
    for pos in positions:
        symbol, qty = pos.get("symbol"), float(pos.get("qty", 0) or 0)
        if symbol and qty:
            out[symbol] = {"qty": qty,
                           "avg": float(pos.get("avg_entry_price", 0) or 0),
                           "value": float(pos.get("market_value", 0) or 0),
                           "pl": float(pos.get("unrealized_pl", 0) or 0)}
    return out


def flatten(client, held, fraction=1.0, tif="day"):
    """Sell `fraction` of every held position (staged flatten support)."""
    sold = []
    for symbol, pos in sorted(held.items()):
        qty = pos["qty"] if fraction >= 1.0 else pos["qty"] * fraction
        if qty <= 0:
            continue
        try:
            client.order(symbol, "sell", qty=round(qty, 6), tif=tif)
            sold.append(symbol)
        except Exception as exc:  # keep flattening the rest
            log(f"flatten {symbol} failed: {exc}")
    return sold


def churn_round_trip(client, cfg, prices):
    """One small buy-then-sell round trip in a liquid churn symbol."""
    symbols = cfg.get("churn_symbols", ["SPY", "QQQ", "NVDA"])
    symbol = symbols[int(time.time() // 60) % len(symbols)]
    price = prices.get(symbol)
    if not price:
        return
    notional = min(250.0, price * 2)
    tif = cfg.get("time_in_force", "day")
    try:
        client.order(symbol, "buy", notional=notional, tif=tif)
        time.sleep(2)
        qty = round(notional / price, 6)
        client.order(symbol, "sell", qty=qty, tif=tif)
        log(f"churn round-trip done: {symbol} ${notional:.0f}")
    except Exception as exc:
        log(f"churn {symbol} failed: {exc}")


def save_state(state):
    try: STATE_FILE.write_text(json.dumps(state))
    except OSError: pass


def run(cfg, client, max_cycles=None):
    universe, tif = cfg["universe"], cfg.get("time_in_force", "day")
    basket_size = int(cfg.get("basket_size", 6))
    exposure, poll = float(cfg.get("exposure_usd", 70000)), float(cfg.get("poll_sec", 20))
    flatten_at = parse_time(cfg["flatten_at"])
    target, accept = float(cfg.get("target_profit", 45)), float(cfg.get("accept_profit", 28))
    trail_arm, trail_drop = float(cfg.get("trail_arm", 15)), float(cfg.get("trail_drop", 14))
    stop_loss, max_loss = float(cfg.get("stop_loss", 170)), float(cfg.get("max_loss", 650))
    start_equity = float(cfg.get("start_equity", 100000))
    tracker, peak_pl = Momentum(), -math.inf
    armed = entered = False
    stage = cycle = 0
    log(f"race={cfg.get('race')} basket={basket_size} exposure=${exposure:,.0f} "
        f"flatten_at={cfg['flatten_at']} dry_run={client.dry_run}")
    while True:
        cycle += 1
        now = datetime.now(timezone.utc)
        try:
            account = client.account()
            held = position_map(client.positions())
        except Exception as exc:
            log(f"poll failed: {exc}")
            time.sleep(poll)
            continue
        equity = equity_of(account, cfg)
        session_pl = equity - start_equity
        held_pl = sum(p["pl"] for p in held.values())
        prices = {}
        for symbol in universe:
            try:
                prices[symbol] = client.price(symbol)
                tracker.update(symbol, prices[symbol])
            except Exception as exc:
                log(f"price {symbol} failed: {exc}")
        ranked = tracker.ranking(universe)
        top = [s for score, s in ranked if score > -math.inf][:basket_size]
        log(f"cycle={cycle} equity=${equity:,.2f} session_pl=${session_pl:+.2f} "
            f"held={sorted(held)} held_pl=${held_pl:+.2f} top={top}")
        peak_pl = max(peak_pl, held_pl)
        if held and held_pl >= trail_arm:
            armed = True
        # --- exit rules, checked before any new entry -------------------
        reason = None
        if session_pl <= -max_loss:
            reason = f"max_loss {session_pl:+.2f}"
        elif held and held_pl <= -stop_loss:
            reason = f"stop_loss {held_pl:+.2f}"
        elif held and held_pl >= target:
            reason = f"target_profit {held_pl:+.2f}"
        elif held and armed and peak_pl - held_pl >= trail_drop \
                and held_pl >= accept:
            reason = f"trailing_exit peak={peak_pl:+.2f} now={held_pl:+.2f}"
        if reason:
            log(f"exit: {reason}; flattening")
            flatten(client, held, 1.0, tif)
            save_state({"exit": reason, "equity": equity, "at": now.isoformat()})
            return 0
        # --- staged flatten into the deadline ---------------------------
        minutes_left = (flatten_at - now).total_seconds() / 60.0
        if minutes_left <= 0:
            if held:
                log("flatten_at reached; selling everything")
                flatten(client, held, 1.0, tif)
            return 0
        if held and minutes_left <= 10 and stage < 1:
            stage = 1
            log("staged flatten 1/3: selling half")
            flatten(client, held, 0.5, tif)
        elif held and minutes_left <= 5 and stage < 2:
            stage = 2
            log("staged flatten 2/3: selling half of remainder")
            flatten(client, held, 0.5, tif)
        # --- entry: build the basket once momentum is observable --------
        if not entered and not held and len(top) >= basket_size \
                and minutes_left > 15:
            per_name = exposure / basket_size
            log(f"entering basket {top} at ${per_name:,.0f} each")
            for symbol in top:
                try:
                    client.order(symbol, "buy", notional=per_name, tif=tif)
                except Exception as exc:
                    log(f"buy {symbol} failed: {exc}")
            entered = True
            save_state({"entered": top, "equity": equity, "at": now.isoformat()})
        elif entered and held and cycle % 15 == 0 and minutes_left > 20:
            # No churn near the flatten window: staged exits own that time.
            churn_round_trip(client, cfg, prices)
        if max_cycles and cycle >= max_cycles:
            log("max_cycles reached; stopping")
            return 0
        time.sleep(poll)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--strategy", default="strategy.json")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--max-cycles", type=int, default=None)
    args = parser.parse_args(argv)
    cfg = load_strategy(args.strategy)
    api_key = os.environ.get("PREDICTED_API_KEY", "")
    if not api_key and not args.dry_run:
        print("PREDICTED_API_KEY is not set", file=sys.stderr)
        return 2
    client = Client(api_key, dry_run=args.dry_run)
    try:
        return run(cfg, client, max_cycles=args.max_cycles)
    except KeyboardInterrupt:
        log("interrupted; leaving positions as-is")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())

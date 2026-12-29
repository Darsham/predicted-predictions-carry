"""Near-certain favourite carry bot for predicted.gg (stdlib only)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_FLOOR
import json
import os
import sys
import time
from typing import Any, Iterator
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

API_URL = (
    os.environ.get("PREDICTED_API_URL", "").strip()
    or os.environ.get("CT_API_URL", "").strip()
    or "https://api.predicted.gg"
).rstrip("/")
USER_AGENT = "meridian-oracle-bot"
API_TIMEOUT = 30
MIN_PRICE = Decimal(os.environ.get("MIN_PRICE", "0.955"))
MAX_PRICE = Decimal(os.environ.get("MAX_PRICE", "0.992"))
SLIPPAGE = Decimal(os.environ.get("SLIPPAGE", "0.02"))
TICKET_FRAC = Decimal(os.environ.get("TICKET_FRAC", "0.03"))
DEPLOY_FRAC = Decimal(os.environ.get("DEPLOY_FRAC", "0.60"))
MAX_POSITIONS = int(os.environ.get("MAX_POSITIONS", "14"))
POLL_SEC = int(os.environ.get("POLL_SEC", "1800"))
ONCE = os.environ.get("ONCE", "0") == "1"
QTY_PLACES = Decimal("0.01")


def parse_timestamp(value: str) -> datetime:
    """Parse an ISO-8601 timestamp and normalize it to UTC."""
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


END_BEFORE = parse_timestamp(os.environ.get("END_BEFORE", "2027-01-01T05:00:00Z"))


@dataclass(frozen=True)
class Candidate:
    symbol: str
    event_id: str
    buy_price: Decimal
    min_qty: Decimal
    qty_increment: Decimal
    price_increment: Decimal
    held_notional: Decimal = Decimal("0")


class ApiHttpError(RuntimeError):
    """An HTTP error with the response body retained for diagnostics."""

    def __init__(self, status: int, body: str) -> None:
        super().__init__(f"HTTP {status}: {body}")
        self.status = status
        self.body = body


class ClientOrderIds:
    """Generate monotonically numbered IDs beginning at Unix seconds."""

    def __init__(self, commit8: str) -> None:
        self.prefix = f"mf1.{commit8}"
        self.next_number = int(time.time())

    def next(self) -> str:
        number = self.next_number
        self.next_number += 1
        return f"{self.prefix}.{number}"


def log(message: str) -> None:
    timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    print(f"{timestamp} {message}", flush=True)


def api_json(path: str, api_key: str, payload: dict[str, str] | None = None) -> dict[str, Any]:
    """Call the JSON API with authentication and the required user agent."""
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = Request(
        f"{API_URL}{path}",
        data=data,
        method="GET" if payload is None else "POST",
        headers={
            "Accept": "application/json",
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        },
    )
    try:
        with urlopen(request, timeout=API_TIMEOUT) as response:
            result = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise ApiHttpError(exc.code, body) from exc
    if not isinstance(result, dict):
        raise ValueError(f"Expected a JSON object from {path}")
    return result


def read_portfolio(api_key: str) -> tuple[Decimal, Decimal, list[dict[str, Any]]]:
    """Return equity, positive deployed market value, and open positions."""
    account = api_json("/v1/account", api_key)
    position_data = api_json("/v1/positions", api_key)
    equity = Decimal(str(account["equity"]))
    raw_positions = position_data.get("items", [])
    if not isinstance(raw_positions, list):
        raise ValueError("Expected positions.items to be a list")
    positions = [item for item in raw_positions if isinstance(item, dict)]

    deployed = Decimal("0")
    for position in positions:
        try:
            market_value = Decimal(str(position.get("market_value") or "0"))
        except InvalidOperation:
            continue
        if market_value.is_finite() and market_value > 0:
            deployed += market_value
    return equity, deployed, positions


def open_instruments(api_key: str) -> Iterator[dict[str, Any]]:
    """Yield every open prediction instrument, following all cursors."""
    cursor: str | None = None
    seen_cursors: set[str] = set()
    while True:
        query = {"asset_class": "prediction", "resolution_status": "open"}
        if cursor:
            query["cursor"] = cursor
        page = api_json(f"/v1/instruments?{urlencode(query)}", api_key)
        items = page.get("items", [])
        if not isinstance(items, list):
            raise ValueError("Expected instruments.items to be a list")
        for item in items:
            if isinstance(item, dict):
                yield item
        if not page.get("has_more"):
            return
        cursor = str(page.get("next_cursor") or "")
        if not cursor or cursor in seen_cursors:
            raise ValueError("Instrument pagination returned an invalid cursor")
        seen_cursors.add(cursor)


def instrument_decimal(instrument: dict[str, Any], field: str, default: str) -> Decimal:
    value = Decimal(str(instrument.get(field) or default))
    if not value.is_finite() or value <= 0:
        raise ValueError(f"Invalid {field}")
    return value


def build_candidates(
    api_key: str, held_notionals: dict[str, Decimal]
) -> list[Candidate]:
    """Fetch quotes and retain eligible near-certain favourites."""
    candidates: list[Candidate] = []
    for instrument in open_instruments(api_key):
        symbol = str(instrument.get("symbol") or "")
        if not symbol or not instrument.get("tradable"):
            continue
        market_path = f"/v1/assets/prediction/{quote(symbol, safe='')}/market"
        market = api_json(market_path, api_key)
        try:
            ends_at = parse_timestamp(str(market.get("ends_at") or ""))
        except ValueError:
            continue
        if ends_at > END_BEFORE:
            continue

        outcome_side = instrument.get("outcome_side")
        if outcome_side == "yes":
            raw_price = market.get("ask")
        elif outcome_side == "no":
            raw_price = market.get("bid")
        else:
            continue
        if raw_price is None or raw_price == "":
            continue
        try:
            buy_price = Decimal(str(raw_price))
            if outcome_side == "no":
                buy_price = Decimal("1") - buy_price
            min_qty = instrument_decimal(instrument, "min_qty", "5")
            qty_increment = instrument_decimal(instrument, "qty_increment", "0.01")
            price_increment = instrument_decimal(instrument, "price_increment", "0.001")
            if not buy_price.is_finite() or not MIN_PRICE <= buy_price <= MAX_PRICE:
                continue
            if buy_price % price_increment != 0:
                continue
        except (InvalidOperation, ValueError):
            continue

        event_id = str(instrument.get("event_id") or f"symbol:{symbol}")
        candidates.append(
            Candidate(
                symbol,
                event_id,
                buy_price,
                min_qty,
                qty_increment,
                price_increment,
                held_notionals.get(symbol, Decimal("0")),
            )
        )
    candidates.sort(key=lambda candidate: candidate.buy_price, reverse=True)
    return candidates


def select_candidates(
    candidates: list[Candidate], held_events: set[str], equity: Decimal
) -> list[Candidate]:
    """Select at most one new contract per event and top up held positions."""
    picks: list[Candidate] = []
    used_events = set(held_events)
    ticket = TICKET_FRAC * equity
    for candidate in candidates:
        if candidate.held_notional >= ticket:
            continue
        is_held = candidate.held_notional > 0
        if not is_held and candidate.event_id in used_events:
            continue
        picks.append(candidate)
        if not is_held:
            used_events.add(candidate.event_id)
        if len(picks) >= MAX_POSITIONS:
            break
    return picks


def format_price(price: Decimal, increment: Decimal) -> str:
    exponent = increment.as_tuple().exponent
    places = max(0, -exponent) if isinstance(exponent, int) else 0
    return f"{price:.{places}f}"


def order_qty(notional: Decimal, candidate: Candidate) -> Decimal:
    units = (notional / candidate.buy_price / candidate.qty_increment).to_integral_value(
        rounding=ROUND_FLOOR
    )
    return (units * candidate.qty_increment).quantize(QTY_PLACES)


def place_orders(
    picks: list[Candidate],
    equity: Decimal,
    deployed: Decimal,
    api_key: str,
    order_ids: ClientOrderIds,
) -> int:
    """Place marketable limit buys without allowing one rejection to stop a cycle."""
    ticket = TICKET_FRAC * equity
    room = DEPLOY_FRAC * equity - deployed
    orders_placed = 0
    attempted_order = False

    for candidate in picks:
        if room <= 0:
            break
        notional = min(ticket - candidate.held_notional, room)
        if notional <= 0:
            continue
        qty = order_qty(notional, candidate)
        if qty < candidate.min_qty:
            continue
        if attempted_order:
            time.sleep(1)
        attempted_order = True

        client_order_id = order_ids.next()
        buffered_price = min(candidate.buy_price + SLIPPAGE, Decimal("0.999"))
        limit_units = (buffered_price / candidate.price_increment).to_integral_value(
            rounding=ROUND_FLOOR
        )
        limit_price = format_price(
            limit_units * candidate.price_increment, candidate.price_increment
        )
        payload = {
            "client_order_id": client_order_id,
            "symbol": candidate.symbol,
            "asset_class": "prediction",
            "side": "buy",
            "type": "limit",
            "time_in_force": "gtc",
            "limit_price": limit_price,
            "qty": f"{qty:.2f}",
        }
        try:
            api_json("/v1/orders", api_key, payload)
        except ApiHttpError as exc:
            log(
                f"order rejected symbol={candidate.symbol} status={exc.status} "
                f"body={exc.body}"
            )
            continue
        room -= qty * candidate.buy_price
        orders_placed += 1
        log(
            f"order placed symbol={candidate.symbol} qty={qty:.2f} "
            f"limit_price={limit_price} client_order_id={client_order_id}"
        )
    return orders_placed


def run_cycle(api_key: str, order_ids: ClientOrderIds) -> None:
    equity, deployed, positions = read_portfolio(api_key)
    held_notionals = {
        str(item.get("symbol") or ""): Decimal(str(item.get("market_value") or "0"))
        for item in positions
    }
    held_events = {
        str(item["event_id"]) for item in positions if item.get("event_id") is not None
    }
    candidates = build_candidates(api_key, held_notionals)
    picks = select_candidates(candidates, held_events, equity)
    orders_placed = place_orders(picks, equity, deployed, api_key, order_ids)
    log(
        f"cycle summary equity={equity:.2f} deployed={deployed:.2f} "
        f"positions={len(positions)} orders={orders_placed}"
    )


def main() -> int:
    api_key = os.environ.get("CT_API_KEY", "").strip()
    commit8 = os.environ.get("RACE_COMMIT8", "").strip()
    if not api_key:
        print("Missing required environment variable: CT_API_KEY", file=sys.stderr)
        return 1
    if not commit8:
        print("Missing required environment variable: RACE_COMMIT8", file=sys.stderr)
        return 1

    order_ids = ClientOrderIds(commit8)
    while True:
        try:
            run_cycle(api_key, order_ids)
        except Exception as exc:
            log(f"cycle failed: {exc}")
        if ONCE:
            return 0
        time.sleep(POLL_SEC)


if __name__ == "__main__":
    raise SystemExit(main())

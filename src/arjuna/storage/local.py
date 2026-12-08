"""The runner's records as JSON files, for local runs (ADR 0017).

Layout under ``root`` (one root per environment, e.g. ``data/state/paper``)::

    expected.json
    plans/2026-12-08.json
    orders/2026-12-08.json
    fills/2026-12-08.json

Every write goes to a temporary file of its own in the same directory and is then renamed over
the target, so a reader never sees half a file and two writers can't clobber each other's
temporary file.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from arjuna.execution.broker import Fill, Order, Side
from arjuna.storage.base import ExpectedPositions, OrderBatch, PlanRecord, StoreError

DEFAULT_STATE_DIR = Path("data/state")


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())  # on disk before the rename: a write-ahead record must be
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _read_json(path: Path) -> Any:
    """The parsed file, or None if it doesn't exist."""
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise StoreError(f"cannot read {path}: {exc}") from exc


def _order_to_json(order: Order) -> dict[str, Any]:
    return {
        "client_order_id": order.client_order_id,
        "symbol": order.symbol,
        "side": order.side.value,
        "notional": order.notional,
        "qty": order.qty,
    }


def _order_from_json(raw: dict[str, Any]) -> Order:
    return Order(
        raw["client_order_id"],
        raw["symbol"],
        Side(raw["side"]),
        notional=raw["notional"],
        qty=raw["qty"],
    )


def _fill_to_json(fill: Fill) -> dict[str, Any]:
    return {
        "client_order_id": fill.client_order_id,
        "symbol": fill.symbol,
        "side": fill.side.value,
        "qty": fill.qty,
        "price": fill.price,
        "filled_at": fill.filled_at.isoformat(),
    }


def _fill_from_json(raw: dict[str, Any]) -> Fill:
    return Fill(
        client_order_id=str(raw["client_order_id"]),
        symbol=str(raw["symbol"]),
        side=Side(raw["side"]),
        qty=float(raw["qty"]),
        price=float(raw["price"]),
        filled_at=dt.datetime.fromisoformat(raw["filled_at"]),
    )


class LocalRunStore:
    def __init__(self, root: Path) -> None:
        self.root = root

    def _plan_path(self, trade_date: dt.date) -> Path:
        return self.root / "plans" / f"{trade_date.isoformat()}.json"

    def _batch_path(self, trade_date: dt.date) -> Path:
        return self.root / "orders" / f"{trade_date.isoformat()}.json"

    def load_plan(self, trade_date: dt.date) -> PlanRecord | None:
        path = self._plan_path(trade_date)
        raw = _read_json(path)
        if raw is None:
            return None
        try:
            return PlanRecord(
                decision_date=dt.date.fromisoformat(raw["decision_date"]),
                trade_date=dt.date.fromisoformat(raw["trade_date"]),
                targets={str(s): float(w) for s, w in raw["targets"].items()},
                trade=tuple(str(s) for s in raw["trade"]),
                config_hash=str(raw["config_hash"]),
                run_id=str(raw["run_id"]),
                created_at=dt.datetime.fromisoformat(raw["created_at"]),
            )
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise StoreError(f"malformed plan {path}: {exc!r}") from exc

    def save_plan(self, plan: PlanRecord) -> None:
        _write_json(
            self._plan_path(plan.trade_date),
            {
                "decision_date": plan.decision_date.isoformat(),
                "trade_date": plan.trade_date.isoformat(),
                "targets": dict(plan.targets),
                "trade": list(plan.trade),
                "config_hash": plan.config_hash,
                "run_id": plan.run_id,
                "created_at": plan.created_at.isoformat(),
            },
        )

    def load_batches(self) -> list[OrderBatch]:
        folder = self.root / "orders"
        if not folder.exists():
            return []
        batches = []
        for path in sorted(folder.glob("*.json")):
            raw = _read_json(path)
            try:
                batches.append(
                    OrderBatch(
                        trade_date=dt.date.fromisoformat(raw["trade_date"]),
                        orders=tuple(_order_from_json(o) for o in raw["orders"]),
                    )
                )
            except (KeyError, TypeError, ValueError, AttributeError) as exc:
                raise StoreError(f"malformed order batch {path}: {exc!r}") from exc
        return sorted(batches, key=lambda b: b.trade_date)

    def save_batch(self, batch: OrderBatch) -> None:
        _write_json(
            self._batch_path(batch.trade_date),
            {
                "trade_date": batch.trade_date.isoformat(),
                "orders": [_order_to_json(o) for o in batch.orders],
            },
        )

    def load_expected(self) -> ExpectedPositions | None:
        path = self.root / "expected.json"
        raw = _read_json(path)
        if raw is None:
            return None
        try:
            return ExpectedPositions(
                positions={str(s): float(q) for s, q in raw["positions"].items()},
                applied=tuple(sorted(dt.date.fromisoformat(d) for d in raw["applied"])),
                updated_at=dt.datetime.fromisoformat(raw["updated_at"]),
                note=str(raw["note"]),
            )
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise StoreError(f"malformed expected positions {path}: {exc!r}") from exc

    def load_fills(self) -> dict[dt.date, list[Fill]]:
        folder = self.root / "fills"
        if not folder.exists():
            return {}
        out: dict[dt.date, list[Fill]] = {}
        for path in sorted(folder.glob("*.json")):
            raw = _read_json(path)
            try:
                trade_date = dt.date.fromisoformat(raw["trade_date"])
                out[trade_date] = [_fill_from_json(f) for f in raw["fills"]]
            except (KeyError, TypeError, ValueError, AttributeError) as exc:
                raise StoreError(f"malformed fills {path}: {exc!r}") from exc
        return {d: out[d] for d in sorted(out)}

    def save_fills(self, trade_date: dt.date, fills: list[Fill]) -> None:
        _write_json(
            self.root / "fills" / f"{trade_date.isoformat()}.json",
            {"trade_date": trade_date.isoformat(), "fills": [_fill_to_json(f) for f in fills]},
        )

    def save_expected(self, expected: ExpectedPositions) -> None:
        _write_json(
            self.root / "expected.json",
            {
                "positions": dict(expected.positions),
                "applied": [d.isoformat() for d in expected.applied],
                "updated_at": expected.updated_at.isoformat(),
                "note": expected.note,
            },
        )

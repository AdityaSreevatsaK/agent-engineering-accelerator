"""Deterministic text extraction double; no OCR, network, credentials or model service."""

import json
from datetime import datetime
from decimal import Decimal
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.graph.state import CompiledStateGraph


def _minor_units(value: str) -> int:
    amount = Decimal(value.replace(",", "")) * 100
    if not amount.is_finite() or amount != amount.to_integral_value():
        raise ValueError("invalid monetary amount")
    return int(amount)


def extract(text: str) -> dict[str, Any]:
    fields: dict[str, str] = {}
    items: list[dict[str, Any]] = []
    for line in text.splitlines():
        key, sep, value = line.partition(":")
        if not sep:
            continue
        key, value = key.strip().casefold(), value.strip()
        if key == "item":
            name, quantity, price = (part.strip() for part in value.split("|"))
            items.append({"description": name, "quantity": int(quantity), "unit_minor": _minor_units(price)})
        elif key in {"invoice", "supplier", "date", "currency", "total"}:
            if key in fields:
                raise ValueError("duplicate invoice field")
            fields[key] = value
    raw_date = fields.get("date")
    date = None
    if raw_date:
        for fmt in ("%Y-%m-%d", "%d %b %Y"):
            try:
                date = datetime.strptime(raw_date, fmt).date().isoformat()
                break
            except ValueError:
                continue
        if date is None:
            raise ValueError("invalid invoice date")
    total = _minor_units(fields["total"]) if fields.get("total") else None
    subtotal = sum(item["quantity"] * item["unit_minor"] for item in items)
    currency = fields.get("currency", "").upper()
    if currency and currency not in {"USD", "INR", "EUR", "GBP"}:
        raise ValueError("unsupported currency in synthetic format")
    return {
        "invoice_id": fields.get("invoice") or None,
        "supplier": " ".join(fields["supplier"].split()) if fields.get("supplier") else None,
        "date": date,
        "currency": currency or None,
        "items": items,
        "total_minor": total,
        "arithmetic_ok": subtotal == total if total is not None and items else None,
    }


def _build(defective: bool = False) -> CompiledStateGraph:
    def node(state: MessagesState) -> dict[str, list[BaseMessage]]:
        result = extract(state["messages"][-1].text)
        if defective:
            # Independent, targeted defects. All other cases remain unchanged.
            if result["invoice_id"] == "0007":
                result["invoice_id"] = "7"
            elif result["invoice_id"] == "MISSING-SUPPLIER":
                result["supplier"] = "Invented Supplier"
            elif result["invoice_id"] == "MISMATCH":
                result["arithmetic_ok"] = True
            elif result["invoice_id"] == "TWO-LINES":
                result["items"] = result["items"][:1]
        return {"messages": [AIMessage(content=json.dumps(result, allow_nan=False))]}

    graph = StateGraph(MessagesState)
    graph.add_node("extract", node)
    graph.add_edge(START, "extract")
    graph.add_edge("extract", END)
    return graph.compile()


def build_agent() -> CompiledStateGraph:
    return _build()


def build_defective_agent() -> CompiledStateGraph:
    return _build(defective=True)

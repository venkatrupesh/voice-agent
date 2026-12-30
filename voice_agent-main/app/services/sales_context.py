"""Pluggable Sales Management integration and analytics context.

Allows this voice agent to connect to *any* sales management platform (CRM, ERP,
e-commerce admin, or custom web app) in two ways:
  1. Push mode: the external platform sends orders/data via `/api/sales/*` endpoints.
  2. Pull mode: set `SALES_API_URL` (and optional `SALES_API_KEY`) in `.env` so the
     agent fetches live JSON whenever the user asks a sales question.

Exact totals, revenue, status breakdowns, top products/customers, and matching order
details are computed in Python (so the LLM never hallucinates arithmetic) and passed
into the system prompt. Out of the box, realistic sample orders are loaded so you can
test voice queries immediately.
"""

from __future__ import annotations

import logging
import re
import time
from collections import Counter, defaultdict
from copy import deepcopy
from typing import Any

import httpx

from app.config import Settings

log = logging.getLogger("voice_agent.sales")

_SALES_KEYWORDS = re.compile(
    r"\b("
    r"sales?|orders?|revenue|profit|turnover|income|invoice|invoices|billing|"
    r"customers?|clients?|buyers?|products?|items?|sku|inventory|stock|price|catalog|"
    r"pending|delivered|shipped|processing|cancelled|canceled|delayed|overdue|"
    r"refund|return|replace|replacement|exchange|warranty|payment|paid|unpaid|"
    r"delivery|shipping|shipment|courier|eta|arrive|arriving|where is my|"
    r"pipeline|quota|target|rep|reps|region|report|"
    r"summary|analytics|total|top selling|best selling|tracking|track|status|ord-\d+|"
    # Common Telugu / Tamil / Hindi transliterated sales words
    r"vikrayam|vyaparam|bill|paisa|bikri|khata|maal"
    r")\b",
    re.IGNORECASE,
)

# Also catch native-script sales words for Telugu, Tamil, and Hindi.
_NATIVE_SALES_KEYWORDS = (
    "ఆర్డర్", "సేల్స్", "అమ్మకాలు", "కస్టమర్", "డెలివరీ", "పెండింగ్", "రెవెన్యూ", "బిల్",
    "ஆர்டர்", "விற்பனை", "வாடிக்கையாளர்", "டெலிவரி", "நிலுவை", "வருவாய்", "பில்",
    "ऑर्डर", "बिक्री", "सेल", "ग्राहक", "डिलीवरी", "पेंडिंग", "राजस्व", "बिल",
)

_ORDER_ID_PATTERN = re.compile(r"\b(?:ORD[-_ ]?\d{2,8}|#?\d{4,8})\b", re.IGNORECASE)

_SAMPLE_ORDERS: list[dict[str, Any]] = [
    {
        "order_id": "ORD-1001",
        "customer": "Ravi Kumar",
        "product": "Enterprise CRM Plan",
        "quantity": 1,
        "amount": 45000,
        "currency": "INR",
        "status": "delivered",
        "date": "2026-12-20",
        "rep": "Priya",
        "region": "Hyderabad",
        "notes": "Annual subscription renewed.",
    },
    {
        "order_id": "ORD-1002",
        "customer": "Ananya Sharma",
        "product": "Smart POS Terminal",
        "quantity": 3,
        "amount": 36000,
        "currency": "INR",
        "status": "shipped",
        "date": "2026-12-24",
        "rep": "Karthik",
        "region": "Bengaluru",
        "notes": "Express courier, ETA Dec 30.",
    },
    {
        "order_id": "ORD-1003",
        "customer": "Lakshmi Traders",
        "product": "Barcode Scanner Pro",
        "quantity": 10,
        "amount": 25000,
        "currency": "INR",
        "status": "pending",
        "date": "2026-12-27",
        "rep": "Priya",
        "region": "Vijayawada",
        "notes": "Waiting for payment confirmation.",
    },
    {
        "order_id": "ORD-1004",
        "customer": "Arjun Textiles",
        "product": "Smart POS Terminal",
        "quantity": 2,
        "amount": 24000,
        "currency": "INR",
        "status": "processing",
        "date": "2026-12-28",
        "rep": "Meena",
        "region": "Chennai",
        "notes": "Packaging in warehouse.",
    },
    {
        "order_id": "ORD-1005",
        "customer": "Vikram Electronics",
        "product": "Thermal Receipt Printer",
        "quantity": 5,
        "amount": 17500,
        "currency": "INR",
        "status": "delivered",
        "date": "2026-12-22",
        "rep": "Karthik",
        "region": "Mumbai",
        "notes": "Delivered and signed.",
    },
    {
        "order_id": "ORD-1006",
        "customer": "Suresh Retail",
        "product": "Enterprise CRM Plan",
        "quantity": 1,
        "amount": 45000,
        "currency": "INR",
        "status": "pending",
        "date": "2026-12-29",
        "rep": "Meena",
        "region": "Coimbatore",
        "notes": "Follow-up call scheduled tomorrow.",
    },
    {
        "order_id": "ORD-1007",
        "customer": "Neha Mart",
        "product": "Barcode Scanner Pro",
        "quantity": 4,
        "amount": 10000,
        "currency": "INR",
        "status": "cancelled",
        "date": "2026-12-21",
        "rep": "Priya",
        "region": "Delhi",
        "notes": "Customer requested cancellation due to delay.",
    },
    {
        "order_id": "ORD-1008",
        "customer": "Ravi Kumar",
        "product": "Thermal Receipt Printer",
        "quantity": 2,
        "amount": 7000,
        "currency": "INR",
        "status": "shipped",
        "date": "2026-12-26",
        "rep": "Priya",
        "region": "Hyderabad",
        "notes": "In transit with BlueDart.",
    },
]


def _safe_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _norm_order(raw: dict[str, Any], index: int = 0) -> dict[str, Any]:
    """Normalize incoming orders from any external sales platform into a consistent shape."""
    order = dict(raw)
    order_id = str(order.get("order_id") or order.get("id") or f"ORD-{index + 1}").strip()
    order["order_id"] = order_id
    order["customer"] = str(order.get("customer") or order.get("customer_name") or order.get("client") or "Unknown")
    order["product"] = str(order.get("product") or order.get("item") or order.get("product_name") or "Item")
    order["quantity"] = int(_safe_float(order.get("quantity", 1))) or 1
    order["amount"] = _safe_float(order.get("amount") if "amount" in order else order.get("total", 0))
    order["currency"] = str(order.get("currency") or "INR").upper()
    order["status"] = str(order.get("status") or "pending").strip().lower()
    order["date"] = str(order.get("date") or order.get("created_at") or "")[:10]
    if "rep" not in order and "sales_rep" in order:
        order["rep"] = order["sales_rep"]
    return order


def _extract_orders_from_payload(payload: Any) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Accept either a list of orders or an object like {"orders": [...], "meta": {...}}."""
    if isinstance(payload, list):
        return [_norm_order(item, i) for i, item in enumerate(payload) if isinstance(item, dict)], {}
    if isinstance(payload, dict):
        for key in ("orders", "data", "sales", "items", "records"):
            value = payload.get(key)
            if isinstance(value, list):
                meta = {k: v for k, v in payload.items() if k != key}
                return [_norm_order(item, i) for i, item in enumerate(value) if isinstance(item, dict)], meta
        # Single order object fallback
        return [], payload
    return [], {}


def compute_summary(orders: list[dict[str, Any]], meta: dict[str, Any] | None = None) -> dict[str, Any]:
    """Compute exact aggregate sales statistics in Python."""
    status_counts: Counter[str] = Counter()
    product_revenue: dict[str, float] = defaultdict(float)
    product_qty: dict[str, int] = defaultdict(int)
    customer_spend: dict[str, float] = defaultdict(float)
    rep_revenue: dict[str, float] = defaultdict(float)
    region_revenue: dict[str, float] = defaultdict(float)
    currencies: Counter[str] = Counter()

    active_revenue = 0.0
    gross_revenue = 0.0
    pending_amount = 0.0

    for o in orders:
        amount = _safe_float(o.get("amount"))
        qty = int(_safe_float(o.get("quantity", 1))) or 1
        status = str(o.get("status", "pending")).lower()
        currency = str(o.get("currency", "INR")).upper()

        status_counts[status] += 1
        currencies[currency] += 1
        gross_revenue += amount
        if status != "cancelled":
            active_revenue += amount
            product_revenue[o.get("product", "Item")] += amount
            product_qty[o.get("product", "Item")] += qty
            customer_spend[o.get("customer", "Unknown")] += amount
            if o.get("rep"):
                rep_revenue[str(o["rep"])] += amount
            if o.get("region"):
                region_revenue[str(o["region"])] += amount
        if status in {"pending", "processing"}:
            pending_amount += amount

    currency = currencies.most_common(1)[0][0] if currencies else "INR"

    return {
        "total_orders": len(orders),
        "currency": currency,
        "net_revenue_excl_cancelled": round(active_revenue, 2),
        "gross_revenue_incl_cancelled": round(gross_revenue, 2),
        "pending_or_processing_value": round(pending_amount, 2),
        "status_breakdown": dict(status_counts),
        "top_products": [
            {"product": name, "revenue": round(rev, 2), "quantity": product_qty[name]}
            for name, rev in sorted(product_revenue.items(), key=lambda x: x[1], reverse=True)[:5]
        ],
        "top_customers": [
            {"customer": name, "spend": round(rev, 2)}
            for name, rev in sorted(customer_spend.items(), key=lambda x: x[1], reverse=True)[:5]
        ],
        "sales_by_rep": [
            {"rep": name, "revenue": round(rev, 2)}
            for name, rev in sorted(rep_revenue.items(), key=lambda x: x[1], reverse=True)[:5]
        ],
        "sales_by_region": [
            {"region": name, "revenue": round(rev, 2)}
            for name, rev in sorted(region_revenue.items(), key=lambda x: x[1], reverse=True)[:5]
        ],
        "extra_meta": meta or {},
    }


def _match_orders(orders: list[dict[str, Any]], query: str) -> list[dict[str, Any]]:
    """Find specific orders mentioned by order ID, customer, product, status, rep, or region."""
    q = query.lower()
    matched: list[dict[str, Any]] = []
    seen: set[str] = set()

    # Normalize compact order IDs like "1003" or "ORD 1003"
    id_tokens = {re.sub(r"[^a-z0-9]", "", t.lower()) for t in _ORDER_ID_PATTERN.findall(query)}

    for o in orders:
        oid = str(o.get("order_id", ""))
        oid_norm = re.sub(r"[^a-z0-9]", "", oid.lower())
        fields = [
            oid.lower(),
            str(o.get("customer", "")).lower(),
            str(o.get("product", "")).lower(),
            str(o.get("status", "")).lower(),
            str(o.get("rep", "")).lower(),
            str(o.get("region", "")).lower(),
        ]
        hit = False
        if oid_norm and any(tok in oid_norm for tok in id_tokens):
            hit = True
        elif any(f and len(f) >= 3 and f in q for f in fields):
            hit = True
        else:
            # Match individual significant words from customer/product names (e.g. "Ravi", "Lakshmi", "CRM")
            words = re.findall(r"[a-z0-9]{4,}", f"{o.get('customer', '')} {o.get('product', '')}".lower())
            if any(w in q for w in words):
                hit = True
        if hit and oid not in seen:
            seen.add(oid)
            matched.append(o)

    return matched[:10]


class SalesStore:
    """Thread/async-safe in-memory sales store with optional live external API pull."""

    def __init__(self) -> None:
        # Starts empty by default: no fake/demo data is analyzed until an external sales
        # or e-commerce platform connects via POST /api/sales/* or SALES_API_URL in .env.
        self._orders: list[dict[str, Any]] = []
        self._meta: dict[str, Any] = {}
        self._source: str = "none"
        self._remote_cache: tuple[float, list[dict[str, Any]], dict[str, Any]] | None = None
        self._remote_ttl_s: float = 15.0

    @property
    def source(self) -> str:
        return self._source

    def orders(self, status: str | None = None, query: str | None = None) -> list[dict[str, Any]]:
        items = self._orders
        if status:
            target = status.strip().lower()
            items = [o for o in items if str(o.get("status", "")).lower() == target]
        if query:
            items = _match_orders(items, query)
        return deepcopy(items)

    def replace(self, payload: Any, source: str = "pushed") -> dict[str, Any]:
        orders, meta = _extract_orders_from_payload(payload)
        self._orders = orders
        self._meta = meta
        self._source = source
        return self.summary()

    def upsert_order(self, raw: dict[str, Any]) -> dict[str, Any]:
        order = _norm_order(raw, len(self._orders))
        self._source = "pushed"
        for i, existing in enumerate(self._orders):
            if existing["order_id"].lower() == order["order_id"].lower():
                self._orders[i] = {**existing, **order}
                return deepcopy(self._orders[i])
        self._orders.append(order)
        return deepcopy(order)

    def update_order(self, order_id: str, patch: dict[str, Any]) -> dict[str, Any] | None:
        for i, existing in enumerate(self._orders):
            if existing["order_id"].lower() == order_id.lower():
                updated = {**existing, **patch, "order_id": existing["order_id"]}
                self._orders[i] = updated
                self._source = "pushed"
                return deepcopy(updated)
        return None

    def delete_order(self, order_id: str) -> bool:
        before = len(self._orders)
        self._orders = [o for o in self._orders if o["order_id"].lower() != order_id.lower()]
        if len(self._orders) != before:
            self._source = "pushed"
            return True
        return False

    def clear(self) -> dict[str, Any]:
        """Disconnect/clear all in-memory platform data."""
        self._orders = []
        self._meta = {}
        self._source = "none"
        return self.summary()

    def reset_sample(self) -> dict[str, Any]:
        """Optional helper to load sample demo orders for testing."""
        self._orders = deepcopy(_SAMPLE_ORDERS)
        self._meta = {"note": "Demo sales dataset loaded explicitly for testing."}
        self._source = "sample"
        return self.summary()

    def summary(self) -> dict[str, Any]:
        return {
            "source": self._source,
            **compute_summary(self._orders, self._meta),
        }

    async def load_active(self, settings: Settings) -> tuple[str, list[dict[str, Any]], dict[str, Any]]:
        """Pull from `SALES_API_URL` if configured, otherwise use the in-memory store."""
        url = settings.sales_api_url
        if not url:
            return self._source, self._orders, self._meta

        now = time.monotonic()
        if self._remote_cache is not None and (now - self._remote_cache[0]) < self._remote_ttl_s:
            _, cached_orders, cached_meta = self._remote_cache
            return "api", cached_orders, cached_meta

        headers: dict[str, str] = {}
        if settings.sales_api_key:
            headers["Authorization"] = f"Bearer {settings.sales_api_key.get_secret_value()}"
        try:
            async with httpx.AsyncClient(timeout=settings.sales_api_timeout_s) as client:
                response = await client.get(url, headers=headers)
                response.raise_for_status()
                orders, meta = _extract_orders_from_payload(response.json())
            self._remote_cache = (now, orders, meta)
            return "api", orders, meta
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("failed to fetch live sales API %s: %s (falling back to local store)", url, exc)
            return self._source, self._orders, {**self._meta, "api_warning": str(exc)}


def _is_sales_question(user_text: str, orders: list[dict[str, Any]]) -> bool:
    if _SALES_KEYWORDS.search(user_text):
        return True
    if any(word in user_text for word in _NATIVE_SALES_KEYWORDS):
        return True
    if _ORDER_ID_PATTERN.search(user_text):
        return True
    return bool(_match_orders(orders, user_text))


def _format_order_line(o: dict[str, Any]) -> str:
    extra = f", rep {o['rep']}" if o.get("rep") else ""
    region = f", {o['region']}" if o.get("region") else ""
    notes = f", note: {o['notes']}" if o.get("notes") else ""
    return (
        f"- {o['order_id']}: {o['customer']} | {o['quantity']}x {o['product']} | "
        f"{o['currency']} {o['amount']:,.0f} | status: {o['status']} | {o.get('date', '')}{extra}{region}{notes}"
    )


async def maybe_sales_context(user_text: str, store: SalesStore | None, settings: Settings) -> str | None:
    """Return a concise, accurate sales analytics block if `user_text` is about sales/orders."""
    if store is None:
        return None

    source, orders, meta = await store.load_active(settings)
    # By default (no platform connected), do not analyze or inject any sales data.
    if source == "none" and not orders and not meta:
        return None
    if not _is_sales_question(user_text, orders):
        return None

    if not orders and not meta:
        return "The connected sales/e-commerce platform currently has no matching orders recorded."

    stats = compute_summary(orders, meta)
    cur = stats["currency"]
    lines = [
        f"Sales management data (source: {source}, total orders: {stats['total_orders']}):",
        f"Net revenue (excluding cancelled): {cur} {stats['net_revenue_excl_cancelled']:,.0f}.",
        f"Pending/processing value: {cur} {stats['pending_or_processing_value']:,.0f}.",
        f"Status breakdown: {stats['status_breakdown']}.",
    ]
    if stats["top_products"]:
        prods = ", ".join(f"{p['product']} ({cur} {p['revenue']:,.0f}, {p['quantity']} units)" for p in stats["top_products"][:3])
        lines.append(f"Top products: {prods}.")
    if stats["top_customers"]:
        custs = ", ".join(f"{c['customer']} ({cur} {c['spend']:,.0f})" for c in stats["top_customers"][:3])
        lines.append(f"Top customers: {custs}.")
    if stats["sales_by_rep"]:
        reps = ", ".join(f"{r['rep']} ({cur} {r['revenue']:,.0f})" for r in stats["sales_by_rep"][:3])
        lines.append(f"Sales reps: {reps}.")
    if stats["sales_by_region"]:
        regs = ", ".join(f"{r['region']} ({cur} {r['revenue']:,.0f})" for r in stats["sales_by_region"][:3])
        lines.append(f"Regions: {regs}.")

    matched = _match_orders(orders, user_text)
    if matched:
        lines.append("Matching orders:")
        lines.extend(_format_order_line(o) for o in matched[:6])
    else:
        pending = [o for o in orders if str(o.get("status", "")).lower() in {"pending", "processing"}][:4]
        if pending:
            lines.append("Open (pending/processing) orders:")
            lines.extend(_format_order_line(o) for o in pending)

    lines.append(
        "Act as a helpful customer & sales support assistant (like an e-commerce order assistant). "
        "Use these exact figures to answer customer queries (order tracking, status, delivery, notes) "
        "or manager queries (revenue, totals, pending orders, top products/customers) concisely in the "
        "language the user spoke (English, Telugu, Tamil, or Hindi). Do not invent numbers or policies."
    )
    return "\n".join(lines)

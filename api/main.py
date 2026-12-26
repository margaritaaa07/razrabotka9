import json
import logging
import sys
import time
import uuid
from datetime import datetime, timezone

from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, Field
from prometheus_client import (
    Counter, Gauge, Histogram,
    CONTENT_TYPE_LATEST, generate_latest,
)


# JSON-логирование 
class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "event": record.getMessage(),
        }
        extra_fields = getattr(record, "extra_fields", None)
        if isinstance(extra_fields, dict):
            payload.update(extra_fields)
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def setup_logger(name: str = "app") -> logging.Logger:
    logger = logging.getLogger(name)
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    logger.addHandler(handler)
    logger.propagate = False
    return logger


logger = setup_logger("app")


# Приложение и метрики 
app = FastAPI(title="Coffee Orders Service")

HTTP_REQUESTS_TOTAL = Counter(
    "http_requests_total",
    "Total number of HTTP requests",
    ["method", "path", "status"],
)
HTTP_REQUEST_DURATION = Histogram(
    "http_request_duration_seconds",
    "HTTP request latency in seconds",
    ["method", "path"],
    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
)
ORDERS_CREATED_TOTAL = Counter(
    "orders_created_total",
    "Total coffee orders created",
    ["drink"],
)
ORDERS_IN_PROGRESS = Gauge(
    "orders_in_progress",
    "Current number of orders in progress",
)
ORDERS_COMPLETED_TOTAL = Counter(
    "coffee_orders_completed_total",
    "Total coffee orders completed",
)
PAYMENT_FAILED_TOTAL = Counter(
    "coffee_payment_failed_total",
    "Total failed payments",
)

EXCLUDED_PATHS = {"/metrics", "/health"}


@app.middleware("http")
async def metrics_middleware(request: Request, call_next):
    if request.url.path in EXCLUDED_PATHS:
        return await call_next(request)

    start = time.perf_counter()
    status_code = 500
    try:
        response = await call_next(request)
        status_code = response.status_code
        return response
    finally:
        duration = time.perf_counter() - start
        route = request.scope.get("route")
        path_label = route.path if route is not None else "unmatched"
        HTTP_REQUESTS_TOTAL.labels(
            method=request.method,
            path=path_label,
            status=str(status_code),
        ).inc()
        HTTP_REQUEST_DURATION.labels(
            method=request.method,
            path=path_label,
        ).observe(duration)


# Хранилище заказов в памяти 
ORDERS: dict[str, dict] = {}

PRICE_PER_UNIT = {
    "espresso": 150,
    "cappuccino": 220,
    "tea": 120,
}

PAYMENT_DELAY_SECONDS = 0.2
PAYMENT_ALWAYS_SUCCESS = True


def process_payment(amount: int) -> bool:
    """Имитация оплаты: 200 мс. Возвращает True (успех) или False (отказ)."""
    time.sleep(PAYMENT_DELAY_SECONDS)
    if PAYMENT_ALWAYS_SUCCESS:
        return True
    return amount <= 10_000


class OrderIn(BaseModel):
    drink: str
    quantity: int = Field(ge=1, le=10)


class OrderOut(BaseModel):
    id: str
    drink: str
    quantity: int
    total: int
    status: str


# Эндпоинты
@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/metrics")
def metrics() -> Response:
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.post("/orders", response_model=OrderOut, status_code=201)
def create_order(order: OrderIn):
    price = PRICE_PER_UNIT.get(order.drink.lower())
    if price is None:
        raise HTTPException(status_code=400, detail=f"unknown drink: {order.drink}")

    order_id = str(uuid.uuid4())
    total = price * order.quantity

    paid = process_payment(total)
    if not paid:
        PAYMENT_FAILED_TOTAL.inc()
        logger.error(
            "payment_failed",
            extra={"extra_fields": {
                "order_id": order_id,
                "drink": order.drink,
                "quantity": order.quantity,
                "total": total,
            }},
        )
        raise HTTPException(status_code=402, detail="payment failed")

    record = {
        "id": order_id,
        "drink": order.drink,
        "quantity": order.quantity,
        "total": total,
        "status": "in_progress",
    }
    ORDERS[order_id] = record
    ORDERS_CREATED_TOTAL.labels(drink=order.drink.lower()).inc()
    ORDERS_IN_PROGRESS.inc()
    logger.info(
        "order_created",
        extra={"extra_fields": {
            "order_id": order_id,
            "drink": order.drink,
            "quantity": order.quantity,
            "total": total,
            "status": "in_progress",
        }},
    )
    return record


@app.post("/orders/{order_id}/complete", response_model=OrderOut)
def complete_order(order_id: str):
    record = ORDERS.get(order_id)
    if record is None:
        logger.warning(
            "order_not_found",
            extra={"extra_fields": {"order_id": order_id}},
        )
        raise HTTPException(status_code=404, detail="order not found")
    if record["status"] == "completed":
        logger.warning(
            "order_already_completed",
            extra={"extra_fields": {"order_id": order_id}},
        )
        raise HTTPException(status_code=409, detail="order already completed")
    record["status"] = "completed"
    ORDERS_COMPLETED_TOTAL.inc()
    ORDERS_IN_PROGRESS.dec()
    logger.info(
        "order_completed",
        extra={"extra_fields": {"order_id": order_id}},
    )
    return record
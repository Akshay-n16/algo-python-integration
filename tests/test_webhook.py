from __future__ import annotations


def valid_payload(**overrides):
    payload = {
        "secret": "test-secret",
        "strategy": "MACD_SILVER_MICRO",
        "symbol": "SILVERMIC",
        "exchange": "MCX",
        "action": "BUY",
        "quantity": 1,
        "price": 101.25,
        "time": "2026-05-15T10:15:00+05:30",
        "alert_id": "alert-001",
    }
    payload.update(overrides)
    return payload


def test_valid_webhook(client):
    response = client.post("/webhook/tradingview", json=valid_payload())
    assert response.status_code == 201
    data = response.json()
    assert data["success"] is True
    assert data["status"] == "FILLED"


def test_invalid_secret(client):
    response = client.post("/webhook/tradingview", json=valid_payload(secret="wrong-secret"))
    assert response.status_code == 400
    assert response.json()["detail"] == "Invalid webhook secret"


def test_duplicate_alert(client):
    first = client.post("/webhook/tradingview", json=valid_payload(alert_id="dup-001"))
    second = client.post("/webhook/tradingview", json=valid_payload(alert_id="dup-001"))
    assert first.status_code == 201
    assert second.status_code == 409
    assert second.json()["detail"] == "Duplicate alert_id detected"


def test_invalid_symbol(client):
    response = client.post("/webhook/tradingview", json=valid_payload(symbol="GOLDM"))
    assert response.status_code == 409
    assert response.json()["detail"] == "Symbol is not allowed"


def test_paper_order_placement(client):
    response = client.post("/webhook/tradingview", json=valid_payload(alert_id="paper-001"))
    assert response.status_code == 201
    order_id = response.json()["order_id"]
    orders_response = client.get("/orders")
    assert orders_response.status_code == 200
    orders = orders_response.json()
    assert any(order["id"] == order_id and order["mode"] == "paper" and order["status"] == "FILLED" for order in orders)


def test_risk_rejection_open_positions_limit(client):
    first = client.post("/webhook/tradingview", json=valid_payload(alert_id="risk-001"))
    second = client.post("/webhook/tradingview", json=valid_payload(alert_id="risk-002"))
    assert first.status_code == 201
    assert second.status_code == 409
    assert second.json()["detail"] == "Max open positions per symbol reached"

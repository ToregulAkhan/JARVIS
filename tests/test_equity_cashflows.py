from datetime import datetime, timedelta
import pytest
from app.equity import balance_drawdown
from app.models import BalanceTransaction, Trade


@pytest.mark.parametrize("flow,amount", [("WITHDRAWAL", 800), ("DEPOSIT", 800)])
def test_cash_flows_do_not_inflate_percentage_drawdown(db_session, flow, amount):
    start = datetime.now() - timedelta(days=5)
    db_session.add_all([
        BalanceTransaction(asset="XAUUSD", type="DEPOSIT", amount=1000, created_at=start),
        Trade(asset="XAUUSD", direction="BUY", entry_price=100, status="CLOSED", result_amount=-100, closed_at=start+timedelta(days=1)),
        BalanceTransaction(asset="XAUUSD", type=flow, amount=amount, created_at=start+timedelta(days=2)),
        Trade(asset="XAUUSD", direction="BUY", entry_price=100, status="CLOSED", result_amount=0, closed_at=start+timedelta(days=3)),
    ])
    db_session.commit()
    result = balance_drawdown(db_session, "XAUUSD")
    assert result["max_drawdown_pct"] == 10
    assert result["max_drawdown_amount"] == 100

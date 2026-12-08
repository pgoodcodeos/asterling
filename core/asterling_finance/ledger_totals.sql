BEGIN IMMEDIATE;

DROP TRIGGER IF EXISTS ledger_totals_insert;
DROP TRIGGER IF EXISTS ledger_totals_delete;
DROP TRIGGER IF EXISTS ledger_totals_update;
DROP TABLE IF EXISTS ledger_monthly_totals;

-- Keep the billion-cent quotient and remainder separate so balances can exceed SQLite's integer range.
CREATE TABLE ledger_monthly_totals (
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    month TEXT NOT NULL,
    ledger_high INTEGER NOT NULL CHECK(typeof(ledger_high) = 'integer'),
    ledger_low INTEGER NOT NULL CHECK(typeof(ledger_low) = 'integer'),
    posted_high INTEGER NOT NULL CHECK(typeof(posted_high) = 'integer'),
    posted_low INTEGER NOT NULL CHECK(typeof(posted_low) = 'integer'),
    PRIMARY KEY(account_id, month)
) WITHOUT ROWID;

INSERT INTO ledger_monthly_totals(account_id, month, ledger_high, ledger_low, posted_high, posted_low)
SELECT t.account_id, substr(t.transaction_date, 1, 7),
       SUM(t.amount / 1000000000), SUM(t.amount % 1000000000),
       SUM(CASE WHEN t.transaction_state = 'posted' THEN t.amount / 1000000000 ELSE 0 END),
       SUM(CASE WHEN t.transaction_state = 'posted' THEN t.amount % 1000000000 ELSE 0 END)
FROM transactions t JOIN accounts a ON a.id = t.account_id
WHERE t.transaction_state != 'voided'
GROUP BY t.account_id, substr(t.transaction_date, 1, 7);

CREATE TRIGGER ledger_totals_insert
AFTER INSERT ON transactions WHEN NEW.transaction_state != 'voided'
BEGIN
    INSERT INTO ledger_monthly_totals(account_id, month, ledger_high, ledger_low, posted_high, posted_low)
    VALUES (NEW.account_id, substr(NEW.transaction_date, 1, 7), NEW.amount / 1000000000, NEW.amount % 1000000000,
            CASE WHEN NEW.transaction_state = 'posted' THEN NEW.amount / 1000000000 ELSE 0 END,
            CASE WHEN NEW.transaction_state = 'posted' THEN NEW.amount % 1000000000 ELSE 0 END)
    ON CONFLICT(account_id, month) DO UPDATE SET
        ledger_high = ledger_high + excluded.ledger_high,
        ledger_low = ledger_low + excluded.ledger_low,
        posted_high = posted_high + excluded.posted_high,
        posted_low = posted_low + excluded.posted_low;
END;

CREATE TRIGGER ledger_totals_delete
AFTER DELETE ON transactions WHEN OLD.transaction_state != 'voided'
BEGIN
    UPDATE ledger_monthly_totals
    SET ledger_high = ledger_high - (OLD.amount / 1000000000),
        ledger_low = ledger_low - (OLD.amount % 1000000000),
        posted_high = posted_high - (CASE WHEN OLD.transaction_state = 'posted' THEN OLD.amount / 1000000000 ELSE 0 END),
        posted_low = posted_low - (CASE WHEN OLD.transaction_state = 'posted' THEN OLD.amount % 1000000000 ELSE 0 END)
    WHERE account_id = OLD.account_id AND month = substr(OLD.transaction_date, 1, 7);
END;

CREATE TRIGGER ledger_totals_update
AFTER UPDATE OF account_id, transaction_date, amount, transaction_state ON transactions
WHEN NEW.amount != OLD.amount OR NEW.account_id != OLD.account_id
     OR NEW.transaction_state != OLD.transaction_state
     OR substr(NEW.transaction_date, 1, 7) != substr(OLD.transaction_date, 1, 7)
BEGIN
    UPDATE ledger_monthly_totals
    SET ledger_high = ledger_high - (OLD.amount / 1000000000),
        ledger_low = ledger_low - (OLD.amount % 1000000000),
        posted_high = posted_high - (CASE WHEN OLD.transaction_state = 'posted' THEN OLD.amount / 1000000000 ELSE 0 END),
        posted_low = posted_low - (CASE WHEN OLD.transaction_state = 'posted' THEN OLD.amount % 1000000000 ELSE 0 END)
    WHERE OLD.transaction_state != 'voided'
      AND account_id = OLD.account_id AND month = substr(OLD.transaction_date, 1, 7);

    INSERT INTO ledger_monthly_totals(account_id, month, ledger_high, ledger_low, posted_high, posted_low)
    SELECT NEW.account_id, substr(NEW.transaction_date, 1, 7), NEW.amount / 1000000000, NEW.amount % 1000000000,
            CASE WHEN NEW.transaction_state = 'posted' THEN NEW.amount / 1000000000 ELSE 0 END,
            CASE WHEN NEW.transaction_state = 'posted' THEN NEW.amount % 1000000000 ELSE 0 END
    WHERE NEW.transaction_state != 'voided'
    ON CONFLICT(account_id, month) DO UPDATE SET
        ledger_high = ledger_high + excluded.ledger_high,
        ledger_low = ledger_low + excluded.ledger_low,
        posted_high = posted_high + excluded.posted_high,
        posted_low = posted_low + excluded.posted_low;
END;

COMMIT;

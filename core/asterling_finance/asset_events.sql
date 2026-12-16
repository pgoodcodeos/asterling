CREATE TABLE asset_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id INTEGER NOT NULL REFERENCES tracked_assets(id) ON DELETE RESTRICT,
    day TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('acquisition','depreciation','impairment','improvement','repair',
        'refund','transfer','note','settlement','trade_allowance','sale','scrap','loss','donation','trade_in',
        'return','owner_draw','other')),
    amount INTEGER NOT NULL CHECK(typeof(amount) = 'integer' AND amount >= 0),
    account_id INTEGER REFERENCES accounts(id) ON DELETE RESTRICT,
    transaction_id INTEGER REFERENCES transactions(id) ON DELETE RESTRICT,
    split_index INTEGER CHECK(split_index IS NULL OR
        (transaction_id IS NOT NULL AND typeof(split_index) = 'integer' AND split_index >= 0)),
    proceeds INTEGER CHECK(proceeds IS NULL OR (typeof(proceeds) = 'integer' AND proceeds >= 0)),
    fees INTEGER NOT NULL DEFAULT 0 CHECK(typeof(fees) = 'integer' AND fees >= 0),
    memo TEXT NOT NULL DEFAULT '',
    FOREIGN KEY(transaction_id, split_index) REFERENCES transaction_splits(transaction_id, position) ON DELETE RESTRICT
);
CREATE INDEX asset_events_asset_day ON asset_events(asset_id, day, id);
CREATE INDEX asset_events_transaction ON asset_events(transaction_id);
CREATE INDEX asset_events_account ON asset_events(account_id);
CREATE UNIQUE INDEX one_property_disposal ON asset_events(asset_id)
    WHERE kind IN ('sale','scrap','loss','donation','trade_in','return','owner_draw','other');

-- Keep the ledger authoritative even when a statement import or bulk edit bypasses a form.
CREATE VIEW property_postings AS
    SELECT transaction_id AS id FROM asset_events
    UNION ALL
    SELECT peer.id FROM transactions peer JOIN transactions t ON t.transfer_group = peer.transfer_group
        JOIN asset_events e ON e.transaction_id = t.id
    UNION ALL
    SELECT link.transaction_id FROM split_transfer_links link JOIN asset_events e ON e.transaction_id = link.counterpart_id
    UNION ALL
    SELECT link.counterpart_id FROM split_transfer_links link JOIN asset_events e ON e.transaction_id = link.transaction_id;

CREATE TRIGGER property_posting_insert BEFORE INSERT ON transactions
WHEN EXISTS (SELECT 1 FROM property_postings WHERE id = NEW.id)
    OR (NEW.transfer_group IS NOT NULL AND EXISTS (
        SELECT 1 FROM transactions peer JOIN property_postings p ON p.id = peer.id
        WHERE peer.transfer_group = NEW.transfer_group
    ))
BEGIN
    SELECT RAISE(ABORT, 'Correct the linked asset activity before adding to this transfer.');
END;

CREATE TRIGGER property_posting_update BEFORE UPDATE OF
    transaction_date, amount, account_id, category_id, transfer_group, transaction_state ON transactions
WHEN ((NEW.transaction_date != OLD.transaction_date OR NEW.amount != OLD.amount OR NEW.account_id != OLD.account_id
    OR NEW.category_id != OLD.category_id OR NEW.transfer_group IS NOT OLD.transfer_group
    OR NEW.transaction_state != OLD.transaction_state)
    AND EXISTS (SELECT 1 FROM property_postings WHERE id = OLD.id))
    OR (NEW.transfer_group IS NOT OLD.transfer_group AND EXISTS (
        SELECT 1 FROM transactions peer JOIN property_postings p ON p.id = peer.id
        WHERE peer.transfer_group = NEW.transfer_group
    ))
BEGIN
    SELECT RAISE(ABORT, 'Correct the linked asset activity before changing this posting.');
END;

CREATE TRIGGER property_posting_delete BEFORE DELETE ON transactions
WHEN EXISTS (SELECT 1 FROM property_postings WHERE id = OLD.id)
BEGIN
    SELECT RAISE(ABORT, 'Correct the linked asset activity before deleting this posting.');
END;

CREATE TRIGGER property_account_update BEFORE UPDATE OF account_type, opening_date, opening_balance ON accounts
WHEN (NEW.account_type != OLD.account_type AND (
        EXISTS (SELECT 1 FROM asset_events WHERE account_id = OLD.id)
        OR EXISTS (SELECT 1 FROM transactions t JOIN property_postings p ON p.id=t.id WHERE t.account_id=OLD.id)
    ))
    OR ((NEW.opening_balance IS NOT OLD.opening_balance OR NEW.opening_date IS NOT OLD.opening_date)
        AND EXISTS (SELECT 1 FROM asset_events WHERE account_id = OLD.id AND kind = 'acquisition'
            AND transaction_id IS NULL))
BEGIN
    SELECT RAISE(ABORT, 'This account has tracked property. Keep its account type and allocated opening balance.');
END;

CREATE TRIGGER property_split_insert BEFORE INSERT ON transaction_splits
WHEN EXISTS (SELECT 1 FROM property_postings WHERE id = NEW.transaction_id)
BEGIN
    SELECT RAISE(ABORT, 'Correct the linked asset activity before changing these splits.');
END;

CREATE TRIGGER property_split_update BEFORE UPDATE ON transaction_splits
WHEN EXISTS (SELECT 1 FROM property_postings WHERE id IN (OLD.transaction_id, NEW.transaction_id))
BEGIN
    SELECT RAISE(ABORT, 'Correct the linked asset activity before changing these splits.');
END;

CREATE TRIGGER property_split_delete BEFORE DELETE ON transaction_splits
WHEN EXISTS (SELECT 1 FROM property_postings WHERE id = OLD.transaction_id)
BEGIN
    SELECT RAISE(ABORT, 'Correct the linked asset activity before changing these splits.');
END;

CREATE TRIGGER property_split_link_insert BEFORE INSERT ON split_transfer_links
WHEN EXISTS (SELECT 1 FROM property_postings WHERE id IN (NEW.transaction_id, NEW.counterpart_id))
BEGIN
    SELECT RAISE(ABORT, 'Correct the linked asset activity before changing these split transfer links.');
END;

CREATE TRIGGER property_split_link_update BEFORE UPDATE ON split_transfer_links
WHEN EXISTS (SELECT 1 FROM property_postings
    WHERE id IN (OLD.transaction_id, OLD.counterpart_id, NEW.transaction_id, NEW.counterpart_id))
BEGIN
    SELECT RAISE(ABORT, 'Correct the linked asset activity before changing these split transfer links.');
END;

CREATE TRIGGER property_split_link_delete BEFORE DELETE ON split_transfer_links
WHEN EXISTS (SELECT 1 FROM property_postings WHERE id IN (OLD.transaction_id, OLD.counterpart_id))
BEGIN
    SELECT RAISE(ABORT, 'Correct the linked asset activity before changing these split transfer links.');
END;

CREATE TRIGGER property_event_locked_insert BEFORE INSERT ON asset_events
WHEN NEW.kind != 'note' AND EXISTS (
    SELECT 1 FROM accounting_periods WHERE status = 'locked' AND NEW.day <= end_date
)
BEGIN
    SELECT RAISE(ABORT, 'Reopen the locked accounting period before recording this asset event.');
END;

CREATE TRIGGER property_event_locked_update BEFORE UPDATE ON asset_events
WHEN EXISTS (
    SELECT 1 FROM accounting_periods WHERE status = 'locked'
        AND ((OLD.kind != 'note' AND OLD.day <= end_date) OR (NEW.kind != 'note' AND NEW.day <= end_date))
)
BEGIN
    SELECT RAISE(ABORT, 'Reopen the locked accounting period before changing this asset event.');
END;

CREATE TRIGGER property_event_locked_delete BEFORE DELETE ON asset_events
WHEN OLD.kind != 'note' AND EXISTS (
    SELECT 1 FROM accounting_periods WHERE status = 'locked' AND OLD.day <= end_date
)
BEGIN
    SELECT RAISE(ABORT, 'Reopen the locked accounting period before removing this asset event.');
END;

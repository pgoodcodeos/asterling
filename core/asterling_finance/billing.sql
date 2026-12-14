CREATE TABLE IF NOT EXISTS sales_tax_tables (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL COLLATE NOCASE UNIQUE,
    rate TEXT NOT NULL,
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    is_archived INTEGER NOT NULL DEFAULT 0 CHECK (is_archived IN (0, 1))
);
CREATE TABLE IF NOT EXISTS billing_drafts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN ('invoice', 'bill')),
    document_number TEXT NOT NULL,
    party TEXT NOT NULL,
    issue_date TEXT NOT NULL,
    due_date TEXT NOT NULL,
    ledger_account_id INTEGER NOT NULL REFERENCES accounts(id),
    memo TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS billing_draft_lines (
    draft_id INTEGER NOT NULL REFERENCES billing_drafts(id) ON DELETE CASCADE,
    position INTEGER NOT NULL CHECK (position >= 0),
    description TEXT NOT NULL,
    quantity TEXT NOT NULL,
    unit_rate INTEGER NOT NULL CHECK (unit_rate >= 0),
    discount INTEGER NOT NULL CHECK (discount >= 0),
    subtotal INTEGER NOT NULL CHECK (subtotal >= 0),
    tax INTEGER NOT NULL CHECK (tax >= 0),
    total INTEGER NOT NULL CHECK (total = subtotal + tax),
    category_id INTEGER REFERENCES categories(id),
    category TEXT,
    asset_account_id INTEGER REFERENCES accounts(id),
    tax_table_id INTEGER REFERENCES sales_tax_tables(id),
    tax_name TEXT,
    tax_rate TEXT,
    tax_account_id INTEGER REFERENCES accounts(id),
    CHECK ((category_id IS NULL) != (asset_account_id IS NULL)),
    PRIMARY KEY (draft_id, position)
);
CREATE TABLE IF NOT EXISTS document_lines (
    document_id INTEGER NOT NULL REFERENCES documents(id) DEFERRABLE INITIALLY DEFERRED,
    position INTEGER NOT NULL CHECK (position >= 0),
    description TEXT NOT NULL,
    quantity TEXT NOT NULL,
    unit_rate INTEGER NOT NULL CHECK (unit_rate >= 0),
    discount INTEGER NOT NULL CHECK (discount >= 0),
    subtotal INTEGER NOT NULL CHECK (subtotal >= 0),
    tax INTEGER NOT NULL CHECK (tax >= 0),
    total INTEGER NOT NULL CHECK (total = subtotal + tax),
    category_id INTEGER REFERENCES categories(id),
    category TEXT,
    asset_account_id INTEGER REFERENCES accounts(id),
    tax_table_id INTEGER REFERENCES sales_tax_tables(id),
    tax_name TEXT,
    tax_rate TEXT,
    tax_account_id INTEGER REFERENCES accounts(id),
    asset_transaction_id INTEGER REFERENCES transactions(id),
    CHECK ((category_id IS NULL) != (asset_account_id IS NULL)),
    PRIMARY KEY (document_id, position)
);
CREATE TRIGGER IF NOT EXISTS protect_document_line_insert
BEFORE INSERT ON document_lines
WHEN EXISTS (SELECT 1 FROM documents WHERE id = NEW.document_id)
BEGIN
    SELECT RAISE(ABORT, 'Posted document lines cannot be edited.');
END;
CREATE TRIGGER IF NOT EXISTS protect_document_line_update
BEFORE UPDATE ON document_lines
BEGIN
    SELECT RAISE(ABORT, 'Posted document lines cannot be edited.');
END;
CREATE TRIGGER IF NOT EXISTS protect_document_line_delete
BEFORE DELETE ON document_lines
BEGIN
    SELECT RAISE(ABORT, 'Posted document lines cannot be deleted.');
END;
CREATE TRIGGER IF NOT EXISTS protect_document_transfer_update
BEFORE UPDATE OF account_id, transaction_date, payee_id, amount, category_id, memo, transfer_group, transaction_state ON transactions
WHEN OLD.transfer_group IS NOT NULL AND EXISTS (
    SELECT 1 FROM transactions origin JOIN documents d ON d.transaction_id = origin.id
    WHERE origin.transfer_group = OLD.transfer_group)
BEGIN
    SELECT RAISE(ABORT, 'Posted document transactions cannot be edited.');
END;
CREATE TRIGGER IF NOT EXISTS protect_document_transfer_delete
BEFORE DELETE ON transactions
WHEN OLD.transfer_group IS NOT NULL AND EXISTS (
    SELECT 1 FROM transactions origin JOIN documents d ON d.transaction_id = origin.id
    WHERE origin.transfer_group = OLD.transfer_group)
BEGIN
    SELECT RAISE(ABORT, 'Posted document transactions cannot be deleted.');
END;

CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('invoice', 'bill')),
    document_number TEXT NOT NULL,
    party TEXT NOT NULL,
    issue_date TEXT NOT NULL,
    due_date TEXT NOT NULL,
    amount INTEGER NOT NULL CHECK (amount > 0),
    ledger_account_id INTEGER NOT NULL REFERENCES accounts(id),
    tax_account_id INTEGER REFERENCES accounts(id),
    sales_tax INTEGER NOT NULL DEFAULT 0 CHECK(sales_tax >= 0 AND sales_tax < amount),
    category TEXT NOT NULL,
    transaction_id INTEGER NOT NULL REFERENCES transactions(id),
    memo TEXT NOT NULL DEFAULT '',
    CHECK ((tax_account_id IS NULL AND sales_tax = 0) OR (kind = 'invoice' AND sales_tax > 0 AND tax_account_id IS NOT NULL))
);
CREATE TABLE IF NOT EXISTS document_payments (
    id INTEGER PRIMARY KEY,
    document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    payment_date TEXT NOT NULL,
    amount INTEGER NOT NULL CHECK (amount > 0),
    activity TEXT NOT NULL DEFAULT 'payment' CHECK (activity IN ('payment', 'credit')),
    sales_tax INTEGER NOT NULL DEFAULT 0 CHECK(sales_tax >= 0 AND sales_tax <= amount),
    transfer_group TEXT,
    transaction_id INTEGER REFERENCES transactions(id),
    memo TEXT NOT NULL DEFAULT '',
    CHECK (transfer_group IS NOT NULL OR transaction_id IS NOT NULL)
);
CREATE UNIQUE INDEX IF NOT EXISTS invoice_numbers ON documents(document_number COLLATE NOCASE) WHERE kind='invoice';
CREATE UNIQUE INDEX IF NOT EXISTS bill_numbers ON documents(party COLLATE NOCASE,document_number COLLATE NOCASE) WHERE kind='bill';
CREATE INDEX IF NOT EXISTS documents_transaction_idx ON documents(transaction_id);
CREATE INDEX IF NOT EXISTS document_payments_transaction_idx ON document_payments(transaction_id);
CREATE INDEX IF NOT EXISTS document_payments_transfer_idx ON document_payments(transfer_group);
CREATE INDEX IF NOT EXISTS documents_due_idx ON documents(kind, due_date);
CREATE INDEX IF NOT EXISTS document_payments_document_idx ON document_payments(document_id, payment_date);
CREATE TRIGGER IF NOT EXISTS protect_document_transaction_update
BEFORE UPDATE OF account_id, transaction_date, payee_id, amount, category_id, memo, transfer_group, transaction_state ON transactions
WHEN EXISTS (SELECT 1 FROM documents WHERE transaction_id = OLD.id)
  OR EXISTS (SELECT 1 FROM split_transfer_links l WHERE l.counterpart_id=OLD.id AND (
      EXISTS (SELECT 1 FROM documents WHERE transaction_id=l.transaction_id)
      OR EXISTS (SELECT 1 FROM document_payments WHERE transaction_id=l.transaction_id)))
  OR EXISTS (SELECT 1 FROM document_payments WHERE transaction_id = OLD.id)
  OR (OLD.transfer_group IS NOT NULL AND EXISTS (
      SELECT 1 FROM document_payments WHERE transfer_group = OLD.transfer_group))
BEGIN
    SELECT RAISE(ABORT, 'Posted document transactions cannot be edited.');
END;
CREATE TRIGGER IF NOT EXISTS protect_document_transaction_delete
BEFORE DELETE ON transactions
WHEN EXISTS (SELECT 1 FROM documents WHERE transaction_id = OLD.id)
  OR EXISTS (SELECT 1 FROM split_transfer_links l WHERE l.counterpart_id=OLD.id AND (
      EXISTS (SELECT 1 FROM documents WHERE transaction_id=l.transaction_id)
      OR EXISTS (SELECT 1 FROM document_payments WHERE transaction_id=l.transaction_id)))
  OR EXISTS (SELECT 1 FROM document_payments WHERE transaction_id = OLD.id)
  OR (OLD.transfer_group IS NOT NULL AND EXISTS (
      SELECT 1 FROM document_payments WHERE transfer_group = OLD.transfer_group))
BEGIN
    SELECT RAISE(ABORT, 'Posted document transactions cannot be deleted.');
END;
CREATE TRIGGER IF NOT EXISTS protect_document_delete
BEFORE DELETE ON documents
BEGIN
    SELECT RAISE(ABORT, 'Posted documents cannot be deleted.');
END;
CREATE TRIGGER IF NOT EXISTS protect_document_payment_update
BEFORE UPDATE ON document_payments
BEGIN
    SELECT RAISE(ABORT, 'Posted document payments cannot be edited.');
END;
CREATE TRIGGER IF NOT EXISTS protect_document_payment_delete
BEFORE DELETE ON document_payments
BEGIN
    SELECT RAISE(ABORT, 'Posted document payments cannot be deleted.');
END;
CREATE TRIGGER IF NOT EXISTS protect_document_split_insert
BEFORE INSERT ON transaction_splits
WHEN EXISTS (SELECT 1 FROM documents WHERE transaction_id = NEW.transaction_id)
  OR EXISTS (SELECT 1 FROM document_payments WHERE transaction_id = NEW.transaction_id)
BEGIN
    SELECT RAISE(ABORT, 'Posted document transactions cannot be split.');
END;
CREATE TRIGGER IF NOT EXISTS protect_document_split_delete
BEFORE DELETE ON transaction_splits
WHEN EXISTS (SELECT 1 FROM documents WHERE transaction_id = OLD.transaction_id)
  OR EXISTS (SELECT 1 FROM document_payments WHERE transaction_id = OLD.transaction_id)
BEGIN
    SELECT RAISE(ABORT, 'Posted document transactions cannot be split.');
END;
CREATE TRIGGER IF NOT EXISTS protect_document_update
BEFORE UPDATE ON documents
BEGIN
    SELECT RAISE(ABORT, 'Posted documents cannot be edited.');
END;
CREATE TRIGGER IF NOT EXISTS protect_document_split_update
BEFORE UPDATE ON transaction_splits
WHEN EXISTS (SELECT 1 FROM documents WHERE transaction_id = OLD.transaction_id)
  OR EXISTS (SELECT 1 FROM document_payments WHERE transaction_id = OLD.transaction_id)
BEGIN
    SELECT RAISE(ABORT, 'Posted document transactions cannot be split.');
END;

BEGIN IMMEDIATE;

CREATE TABLE accounts (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL COLLATE NOCASE UNIQUE,
    account_type TEXT NOT NULL,
    opening_balance INTEGER NOT NULL DEFAULT 0,
    remote_provider TEXT,
    remote_account_id TEXT,
    is_archived INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    business_role TEXT CHECK (business_role IN ('owner_reimbursements', 'marketplace')),
    banking_id TEXT
);

CREATE TABLE categories (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL COLLATE NOCASE UNIQUE,
    is_system INTEGER NOT NULL DEFAULT 0,
    business_role TEXT CHECK (
        business_role IN ('income', 'sales_return', 'expense', 'owner_equity', 'non_operating', 'tax_review')
    )
);

CREATE TABLE payees (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL COLLATE NOCASE UNIQUE,
    default_debit_category_id INTEGER REFERENCES categories(id) ON DELETE SET NULL,
    default_credit_category_id INTEGER REFERENCES categories(id) ON DELETE SET NULL
);

CREATE TABLE import_batches (
    id INTEGER PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    source_name TEXT NOT NULL,
    source_format TEXT NOT NULL,
    source_hash TEXT NOT NULL,
    institution TEXT NOT NULL,
    source_account_key TEXT,
    source_account_mask TEXT,
    statement_balance INTEGER,
    statement_balance_date TEXT,
    imported_count INTEGER NOT NULL DEFAULT 0,
    duplicate_count INTEGER NOT NULL DEFAULT 0,
    adjustment_amount INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE import_opening_balances (
    batch_id INTEGER PRIMARY KEY REFERENCES import_batches(id) ON DELETE CASCADE,
    opening_before INTEGER NOT NULL,
    opening_inferred INTEGER NOT NULL
);

CREATE TABLE import_sources (
    institution TEXT NOT NULL,
    source_account_key TEXT NOT NULL,
    source_account_mask TEXT,
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    PRIMARY KEY(institution, source_account_key)
);

CREATE TABLE transactions (
    id INTEGER PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    transaction_date TEXT NOT NULL,
    payee_id INTEGER NOT NULL REFERENCES payees(id),
    amount INTEGER NOT NULL,
    category_id INTEGER NOT NULL REFERENCES categories(id),
    memo TEXT NOT NULL DEFAULT '',
    transfer_group TEXT,
    external_id TEXT,
    clearance TEXT NOT NULL DEFAULT ''
        CHECK(clearance IN ('', 'cleared', 'reconciled')),
    transaction_state TEXT NOT NULL DEFAULT 'posted'
        CHECK(transaction_state IN ('posted', 'pending', 'voided')),
    is_reviewed INTEGER NOT NULL DEFAULT 0,
    is_tax_related INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(account_id, external_id),
    UNIQUE(id, account_id)
);

CREATE TABLE transaction_external_ids (
    transaction_id INTEGER NOT NULL,
    account_id INTEGER NOT NULL,
    external_id TEXT NOT NULL,
    PRIMARY KEY(account_id, external_id),
    UNIQUE(transaction_id, external_id),
    FOREIGN KEY(transaction_id, account_id)
        REFERENCES transactions(id, account_id) ON DELETE CASCADE
);

CREATE TABLE imported_transactions (
    batch_id INTEGER NOT NULL REFERENCES import_batches(id) ON DELETE CASCADE,
    transaction_id INTEGER NOT NULL REFERENCES transactions(id) ON DELETE CASCADE,
    source_row INTEGER NOT NULL,
    PRIMARY KEY(batch_id, transaction_id)
);

CREATE TABLE reconciliations (
    id INTEGER PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    statement_date TEXT NOT NULL,
    opening_balance INTEGER NOT NULL,
    ending_balance INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE reconciliation_transactions (
    reconciliation_id INTEGER NOT NULL
        REFERENCES reconciliations(id) ON DELETE CASCADE,
    transaction_id INTEGER NOT NULL REFERENCES transactions(id) ON DELETE CASCADE,
    PRIMARY KEY(reconciliation_id, transaction_id)
);

CREATE TABLE transaction_rules (
    id INTEGER PRIMARY KEY,
    match_text TEXT NOT NULL COLLATE NOCASE UNIQUE,
    replacement_payee TEXT,
    category_id INTEGER REFERENCES categories(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE attachments (
    id INTEGER PRIMARY KEY,
    transaction_id INTEGER NOT NULL REFERENCES transactions(id) ON DELETE CASCADE,
    file_name TEXT NOT NULL,
    media_type TEXT NOT NULL DEFAULT 'application/octet-stream',
    content BLOB NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE duplicate_ignores (
    first_transaction_id INTEGER NOT NULL
        REFERENCES transactions(id) ON DELETE CASCADE,
    second_transaction_id INTEGER NOT NULL
        REFERENCES transactions(id) ON DELETE CASCADE,
    PRIMARY KEY(first_transaction_id, second_transaction_id),
    CHECK(first_transaction_id < second_transaction_id)
);

CREATE TABLE transfer_account_mappings (
    source_account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    identifier TEXT NOT NULL,
    destination_account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(source_account_id, identifier),
    CHECK(source_account_id != destination_account_id)
);

CREATE TABLE ignored_transfer_identifiers (
    source_account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    identifier TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(source_account_id, identifier)
);

CREATE TABLE labels (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL COLLATE NOCASE UNIQUE
);

CREATE TABLE transaction_labels (
    transaction_id INTEGER NOT NULL
        REFERENCES transactions(id) ON DELETE CASCADE,
    label_id INTEGER NOT NULL REFERENCES labels(id) ON DELETE CASCADE,
    PRIMARY KEY(transaction_id, label_id)
);

CREATE TABLE payee_default_labels (
    payee_id INTEGER NOT NULL REFERENCES payees(id) ON DELETE CASCADE,
    direction TEXT NOT NULL CHECK(direction IN ('debit', 'credit')),
    label_id INTEGER NOT NULL REFERENCES labels(id) ON DELETE CASCADE,
    PRIMARY KEY(payee_id, direction, label_id)
);

CREATE TABLE transaction_rule_labels (
    rule_id INTEGER NOT NULL
        REFERENCES transaction_rules(id) ON DELETE CASCADE,
    label_id INTEGER NOT NULL REFERENCES labels(id) ON DELETE CASCADE,
    action TEXT NOT NULL CHECK(action IN ('add', 'remove')),
    PRIMARY KEY(rule_id, label_id, action)
);

CREATE TABLE payee_match_decisions (
    incoming_key TEXT NOT NULL,
    incoming_name TEXT NOT NULL,
    candidate_payee_id INTEGER NOT NULL
        REFERENCES payees(id) ON DELETE CASCADE,
    is_match INTEGER NOT NULL CHECK(is_match IN (0, 1)),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(incoming_key, candidate_payee_id)
);

CREATE TABLE transaction_splits (
    transaction_id INTEGER NOT NULL REFERENCES transactions(id) ON DELETE CASCADE,
    position INTEGER NOT NULL CHECK(position >= 0),
    category_id INTEGER NOT NULL REFERENCES categories(id),
    amount INTEGER NOT NULL CHECK(typeof(amount) = 'integer' AND amount != 0),
    PRIMARY KEY(transaction_id, position)
);

CREATE TABLE split_transfer_links (
    transaction_id INTEGER NOT NULL,
    position INTEGER NOT NULL,
    counterpart_id INTEGER NOT NULL UNIQUE REFERENCES transactions(id) ON DELETE RESTRICT,
    PRIMARY KEY(transaction_id, position),
    FOREIGN KEY(transaction_id, position)
        REFERENCES transaction_splits(transaction_id, position) ON DELETE CASCADE
);

CREATE TRIGGER split_transfer_links_delete
AFTER DELETE ON split_transfer_links
BEGIN
    DELETE FROM transactions WHERE id = OLD.counterpart_id;
END;

CREATE TABLE business_settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    name TEXT NOT NULL CHECK (trim(name) != ''),
    default_report INTEGER NOT NULL DEFAULT 1 CHECK (default_report IN (0, 1))
);

CREATE INDEX ix_transactions_account_date
    ON transactions(account_id, transaction_date, id);

CREATE INDEX ix_transactions_transfer
    ON transactions(transfer_group) WHERE transfer_group IS NOT NULL;

CREATE INDEX ix_transactions_clearance
    ON transactions(account_id, clearance);

CREATE INDEX ix_transactions_reviewed
    ON transactions(account_id, is_reviewed);

CREATE INDEX ix_transactions_payee_amount
    ON transactions(payee_id, amount);

CREATE INDEX ix_transactions_account_amount_date
    ON transactions(account_id, amount, transaction_date);

CREATE INDEX ix_transaction_external_ids_transaction
    ON transaction_external_ids(transaction_id);

CREATE INDEX ix_imported_transactions_transaction
    ON imported_transactions(transaction_id);

CREATE INDEX ix_reconciliations_account_date
    ON reconciliations(account_id, statement_date);

CREATE INDEX ix_attachments_transaction ON attachments(transaction_id);

CREATE INDEX ix_transfer_account_mappings_destination
    ON transfer_account_mappings(destination_account_id);

CREATE INDEX ix_transaction_labels_label
    ON transaction_labels(label_id, transaction_id);

CREATE INDEX ix_payee_default_labels_label
    ON payee_default_labels(label_id, payee_id);

CREATE INDEX ix_import_batches_account_id
    ON import_batches(account_id, id);

CREATE UNIQUE INDEX ux_payee_match_decisions_confirmed
    ON payee_match_decisions(incoming_key)
    WHERE is_match = 1;

CREATE INDEX ix_payee_match_decisions_candidate
    ON payee_match_decisions(candidate_payee_id, is_match);

CREATE INDEX ix_transaction_splits_category
    ON transaction_splits(category_id, transaction_id);

CREATE UNIQUE INDEX ux_accounts_owner_reimbursements
    ON accounts(business_role) WHERE business_role = 'owner_reimbursements';

CREATE INDEX ix_reconciliation_transactions_transaction
    ON reconciliation_transactions(transaction_id);

CREATE TRIGGER labels_name_not_category_insert
BEFORE INSERT ON labels
WHEN EXISTS (
    SELECT 1 FROM categories WHERE name = NEW.name COLLATE NOCASE
)
BEGIN
    SELECT RAISE(ABORT, 'A label cannot have the same name as a category.');
END;

CREATE TRIGGER labels_name_not_category_update
BEFORE UPDATE OF name ON labels
WHEN EXISTS (
    SELECT 1 FROM categories WHERE name = NEW.name COLLATE NOCASE
)
BEGIN
    SELECT RAISE(ABORT, 'A label cannot have the same name as a category.');
END;

CREATE TRIGGER categories_name_not_label_insert
BEFORE INSERT ON categories
WHEN EXISTS (
    SELECT 1 FROM labels WHERE name = NEW.name COLLATE NOCASE
)
BEGIN
    SELECT RAISE(ABORT, 'A category cannot have the same name as a label.');
END;

CREATE TRIGGER categories_name_not_label_update
BEFORE UPDATE OF name ON categories
WHEN EXISTS (
    SELECT 1 FROM labels WHERE name = NEW.name COLLATE NOCASE
)
BEGIN
    SELECT RAISE(ABORT, 'A category cannot have the same name as a label.');
END;

CREATE TRIGGER transactions_transfer_category_insert
AFTER INSERT ON transactions
WHEN NEW.transfer_group IS NOT NULL
  AND NEW.category_id IS NOT (
      SELECT id FROM categories WHERE name = 'Transfer' COLLATE NOCASE
  )
BEGIN
    UPDATE transactions
    SET category_id = (
        SELECT id FROM categories WHERE name = 'Transfer' COLLATE NOCASE
    )
    WHERE id = NEW.id;
END;

CREATE TRIGGER transactions_transfer_category_update
AFTER UPDATE OF transfer_group, category_id ON transactions
WHEN NEW.transfer_group IS NOT NULL
  AND NEW.category_id IS NOT (
      SELECT id FROM categories WHERE name = 'Transfer' COLLATE NOCASE
  )
BEGIN
    UPDATE transactions
    SET category_id = (
        SELECT id FROM categories WHERE name = 'Transfer' COLLATE NOCASE
    )
    WHERE id = NEW.id;
END;

CREATE TRIGGER transactions_external_id_insert
AFTER INSERT ON transactions
WHEN NEW.external_id IS NOT NULL
BEGIN
    INSERT INTO transaction_external_ids(transaction_id, account_id, external_id)
    VALUES (NEW.id, NEW.account_id, NEW.external_id);
END;

CREATE TRIGGER transactions_external_id_update
AFTER UPDATE OF external_id ON transactions
WHEN NEW.external_id IS NOT NULL
  AND NEW.external_id IS NOT OLD.external_id
BEGIN
    INSERT OR IGNORE INTO transaction_external_ids(
        transaction_id, account_id, external_id
    )
    VALUES (NEW.id, NEW.account_id, NEW.external_id);
END;

CREATE TRIGGER transactions_preserve_split_amount
BEFORE UPDATE OF amount ON transactions
WHEN NEW.amount != OLD.amount AND EXISTS (
    SELECT 1 FROM transaction_splits WHERE transaction_id = OLD.id
)
BEGIN
    SELECT RAISE(ABORT, 'Remove the split before changing the transaction amount.');
END;

CREATE TRIGGER transactions_preserve_split_classification
BEFORE UPDATE OF transfer_group, category_id ON transactions
WHEN (NEW.transfer_group IS NOT NULL OR EXISTS (
    SELECT 1 FROM categories WHERE id = NEW.category_id AND is_system = 1
)) AND EXISTS (
    SELECT 1 FROM transaction_splits WHERE transaction_id = OLD.id
)
BEGIN
    SELECT RAISE(ABORT, 'Remove the split before using a system category or transfer.');
END;

CREATE TRIGGER accounts_assign_banking_id
AFTER INSERT ON accounts
WHEN NEW.banking_id IS NULL
BEGIN
    UPDATE accounts SET banking_id = lower(hex(randomblob(16))) WHERE id = NEW.id;
END;

INSERT INTO categories (id, name, is_system, business_role) VALUES
    (1, 'Transfer', 1, NULL),
    (2, 'Owner Contributions', 0, 'owner_equity'),
    (3, 'Owner Draws', 0, 'owner_equity');

PRAGMA user_version = 1;

COMMIT;

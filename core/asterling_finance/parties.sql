CREATE TABLE IF NOT EXISTS parties (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('customer', 'vendor')),
    name TEXT NOT NULL,
    address1 TEXT NOT NULL DEFAULT '',
    address2 TEXT NOT NULL DEFAULT '',
    city TEXT NOT NULL DEFAULT '',
    region TEXT NOT NULL DEFAULT '',
    postal_code TEXT NOT NULL DEFAULT '',
    country TEXT NOT NULL DEFAULT '',
    terms_days INTEGER NOT NULL DEFAULT 30 CHECK (terms_days BETWEEN 0 AND 36500),
    default_account_id INTEGER REFERENCES accounts(id),
    default_category TEXT NOT NULL DEFAULT '',
    UNIQUE(kind, name COLLATE NOCASE)
);
CREATE TABLE IF NOT EXISTS document_descriptions (
    document_id INTEGER PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE,
    description TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS documents_party_idx ON documents(kind, party COLLATE NOCASE, issue_date);
INSERT OR IGNORE INTO parties(kind, name)
SELECT CASE kind WHEN 'invoice' THEN 'customer' ELSE 'vendor' END, party FROM documents;

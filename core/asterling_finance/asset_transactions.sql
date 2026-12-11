CREATE TABLE asset_transactions (
    transaction_id INTEGER PRIMARY KEY REFERENCES transactions(id) ON DELETE CASCADE,
    activity TEXT NOT NULL CHECK (activity IN (
        'purchase', 'contribution', 'depreciation', 'amortization', 'sale', 'write_off', 'owner_draw'
    )),
    original_cost INTEGER CHECK (original_cost >= 0),
    tax_basis INTEGER CHECK (tax_basis >= 0),
    fair_market_value INTEGER CHECK (fair_market_value >= 0)
);

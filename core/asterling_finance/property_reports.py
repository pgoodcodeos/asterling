"""Dated property schedules. Financial totals come from the posted ledger."""

from collections import Counter
from datetime import date, timedelta

from . import business_reports
from .models import TANGIBLE_ASSET, ReportResult, cents_to_dollars


def _money(value):
    return "" if value is None else cents_to_dollars(value)


def register(finance, end: date, *, account_id=None, classification="", status=""):
    with finance.db.connection.read_snapshot():
        return _register(finance.property.snapshots(end), _accounts(finance),
            account_id=account_id, classification=classification, status=status)


def _accounts(finance):
    return dict(finance.db.connection.execute(
        "SELECT id, name FROM accounts WHERE account_type = ? ORDER BY name COLLATE NOCASE", (TANGIBLE_ASSET,)
    ))


def _register(snapshots, accounts, *, account_id=None, classification="", status=""):
    headers = ("ID", "Asset", "Classification", "Account", "Treatment", "Method", "Acquired", "In Service",
        "Status", "Acquisition Cost", "Adjusted Cost", "Accumulated Depreciation", "Impairment", "Book Value",
        "Disposal", "Disposed On", "Book Value Removed", "Gross Proceeds", "Selling Costs", "Book Gain or Loss")
    rows = []
    for snap in snapshots:
        asset = snap.asset
        if account_id is not None and snap.account_id != account_id:
            continue
        if classification and asset.classification.casefold() != classification.casefold():
            continue
        if status and snap.status != status:
            continue
        disposal = snap.disposal
        initial = sum(event.amount for event in snap.events if event.kind in {"acquisition", "trade_allowance"})
        rows.append((str(asset.id), asset.name, asset.classification, accounts.get(snap.account_id, ""),
            asset.treatment, asset.method, str(asset.acquired), str(asset.in_service or ""), snap.status,
            _money(initial), _money(snap.cost), _money(snap.depreciation), _money(snap.impairment),
            _money(snap.book_value), disposal.kind if disposal else "", str(disposal.day) if disposal else "",
            _money(disposal.amount) if disposal else "", _money(disposal.proceeds) if disposal else "",
            _money(disposal.fees) if disposal else "", _money(snap.gain)))
    return ReportResult(headers, tuple(rows), len(rows), 0, 0, 0)


def tax_schedule(finance, end: date):
    return _tax_schedule(finance.property.snapshots(end))


def _tax_schedule(snapshots):
    headers = ("ID", "Asset", "Classification", "Placed in Service", "Tax Basis", "Recorded Tax Depreciation",
        "Business Use", "Disposition", "Disposed On", "Gross Proceeds", "Missing Information")
    rows = []
    for snap in snapshots:
        asset = snap.asset
        missing = [label for label, value in (("tax basis", asset.tax_basis), ("in-service date", asset.in_service),
            ("business use", asset.business_use_bps), ("tax depreciation", asset.tax_depreciation)) if value is None]
        bps = asset.business_use_bps
        disposal = snap.disposal
        rows.append((str(asset.id), asset.name, asset.classification, str(asset.in_service or ""),
            _money(asset.tax_basis), _money(asset.tax_depreciation),
            "" if bps is None else f"{bps // 100}.{bps % 100:02d}%", disposal.kind if disposal else "",
            str(disposal.day) if disposal else "", _money(disposal.proceeds) if disposal else "", ", ".join(missing)))
    return ReportResult(headers, tuple(rows), len(rows), 0, 0, 0,
        warning="Tax fields show the latest information entered for these assets. No tax liability is calculated.")


def rollforward(finance, start: date, end: date):
    """Reconcile per-item net book movements and show residual balances by ledger account."""
    if end < start:
        raise ValueError("The end date must be on or after the start date.")
    with finance.db.connection.read_snapshot():
        return _rollforward(finance, start, end, finance.property.snapshots(end), _accounts(finance))


def accountant_schedules(finance, start: date, end: date):
    """Build the three export schedules from one consistent set of histories."""
    if end < start:
        raise ValueError("The end date must be on or after the start date.")
    with finance.db.connection.read_snapshot():
        snapshots = finance.property.snapshots(end)
        accounts = _accounts(finance)
        return {
            "asset_register.csv": _register(snapshots, accounts),
            "fixed_asset_rollforward.csv": _rollforward(finance, start, end, snapshots, accounts),
            "recorded_tax_assets.csv": _tax_schedule(snapshots),
        }


def _rollforward(finance, start, end, snapshots, accounts):
    headers = ("Asset", "Opening Account", "Closing Account", "Opening Book Value", "Additions", "Refunds",
        "Depreciation", "Impairment", "Disposals", "Unassigned Movement", "Closing Book Value")
    rows = []
    opening = Counter(business_reports.opening_balances(finance.business, start))
    closing = Counter(business_reports.posted_balances(finance.business, end))
    for item in snapshots:
        if item.asset.treatment != "capitalized":
            continue
        before = item.through(start - timedelta(days=1)) if item.events[0].day < start else None
        if before and before.disposal:
            continue
        initial = before.book_value if before else 0
        if before:
            opening[before.account_id] -= initial
        closing[item.account_id] -= item.book_value
        changes = Counter()
        for event in item.events:
            if event.day >= start:
                changes[event.kind] += event.amount
        removed = item.disposal.amount if item.disposal else 0
        amounts = (initial, changes["acquisition"] + changes["trade_allowance"] + changes["improvement"], -changes["refund"],
            -changes["depreciation"], -changes["impairment"], -removed, 0, item.book_value)
        rows.append((item.asset.name, accounts[before.account_id] if before else "", accounts[item.account_id],
            *map(_money, amounts)))
    for identity, name in accounts.items():
        initial, final = opening[identity], closing[identity]
        if initial or final:
            rows.append(("Unassigned balance", name, name, _money(initial), "", "", "", "",
                "", _money(final - initial), _money(final)))
    return ReportResult(headers, tuple(rows), len(rows), 0, 0, 0)

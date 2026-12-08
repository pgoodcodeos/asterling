from __future__ import annotations

import csv
import hashlib
import html
import io
import re
from dataclasses import dataclass, replace
from datetime import date, datetime
from pathlib import Path

from .models import alphabetize_labels, dollars_to_cents

MAX_IMPORT_FILE_SIZE = 50 * 1024 * 1024
TRANSACTION_FILE_SUFFIXES = frozenset({".csv", ".ofx", ".qbo", ".qfx"})
CSV_DATE_ORDERS = {"month_first": "Month first", "day_first": "Day first"}
CSV_YEAR_FIRST = re.compile(r"([0-9]{4})([-/])([0-9]{1,2})\2([0-9]{1,2})")
CSV_YEAR_LAST = re.compile(r"([0-9]{1,2})([-/])([0-9]{1,2})\2([0-9]{4}|[0-9]{2})")
OFX_TRANSACTION_LIST = re.compile(r"<(?:BANKTRANLIST|LOANTRANLIST|STMTTRN|LOANSTMTTRN)\b", re.IGNORECASE)
OFX_SOURCE_ACCOUNT = re.compile(r"<(BANKACCTFROM|CCACCTFROM|LOANACCTFROM)\b[^>]*>(.*?)</\1\s*>",
    re.IGNORECASE | re.DOTALL)


class CSVDateOrderRequired(ValueError):
    def __init__(self, value: str, month_first: date, day_first: date):
        super().__init__(f"Choose a CSV date order for {value!r}.")
        self.value = value
        self.interpretations = {"month_first": month_first, "day_first": day_first}


def csv_text(value: str) -> str:
    """Keep text cells from being interpreted as spreadsheet formulas."""
    if value.startswith(("\t", "\r", "\n")) or value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value

    return value


@dataclass(frozen=True)
class ImportedTransaction:
    external_id: str
    date: date
    payee: str
    amount: int
    memo: str = ""
    category_hint: str | None = None
    label_hints: tuple[str, ...] = ()
    source_row: int = 0

    def __post_init__(self) -> None:
        object.__setattr__(self, "label_hints", alphabetize_labels(self.label_hints))


@dataclass(frozen=True)
class ImportDocument:
    source_name: str
    source_format: str
    source_hash: str
    institution: str
    account_key: str | None
    account_mask: str | None
    account_type: str | None
    currency: str | None
    transactions: tuple[ImportedTransaction, ...]
    ledger_balance: int | None = None
    balance_date: date | None = None
    synthetic_account_id: bool = False
    masked_account_id: bool = False
    account_mask_complete: bool = True

    @property
    def linkable_account_key(self) -> str | None:
        return None if self.synthetic_account_id or self.masked_account_id else self.account_key

    @property
    def bank_account_ending(self) -> str | None:
        if not self.synthetic_account_id and self.account_mask and re.fullmatch(r"[0-9]{4}", self.account_mask):
            return self.account_mask

        return None


@dataclass(frozen=True)
class ImportPreviewRow:
    transaction: ImportedTransaction
    category: str
    duplicate: bool
    labels: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "labels", alphabetize_labels(self.labels))


@dataclass(frozen=True)
class ImportPreview:
    account_id: int
    document: ImportDocument
    rows: tuple[ImportPreviewRow, ...]
    imported_count: int
    duplicate_count: int
    balance_before: int
    projected_balance: int
    reconciliation_difference: int | None
    destination_match: str | None = None


@dataclass(frozen=True)
class ImportResult:
    batch_id: int
    imported_count: int
    duplicate_count: int
    adjustment_amount: int
    linked_transfer_count: int = 0
    created_counterpart_count: int = 0


@dataclass(frozen=True)
class ImportBatch:
    id: int
    account_id: int
    source_name: str
    source_format: str
    imported_count: int
    duplicate_count: int
    adjustment_amount: int
    created_at: str


def parse_import_documents(path: str | Path, *, csv_date_order: str | None = None) -> tuple[ImportDocument, ...]:
    """Parse every account statement in a general-purpose import file."""
    source = Path(path)
    if source.stat().st_size > MAX_IMPORT_FILE_SIZE:
        raise ValueError("Transaction files must be 50 MB or smaller.")

    with source.open("rb") as input_file:
        data = input_file.read(MAX_IMPORT_FILE_SIZE + 1)

    if len(data) > MAX_IMPORT_FILE_SIZE:
        raise ValueError("Transaction files must be 50 MB or smaller.")

    suffix = source.suffix.casefold()
    if suffix == ".csv":
        return (parse_csv(data, source.name, date_order=csv_date_order),)

    if suffix in {".qfx", ".ofx", ".qbo"} or b"<OFX" in data.upper():
        return parse_ofx_documents(data, source.name, suffix.lstrip(".") or "ofx")

    raise ValueError("Choose a QFX, OFX, QBO, or CSV transaction file.")


def parse_import_file(path: str | Path, *, csv_date_order: str | None = None) -> ImportDocument:
    """Parse a file that must represent exactly one account."""
    documents = parse_import_documents(path, csv_date_order=csv_date_order)
    if len(documents) != 1:
        raise ValueError(
            "This file contains multiple accounts. "
            "Use File → Import File to import it, or export one account at a time."
        )

    return documents[0]


def parse_ofx(data: bytes, source_name: str = "transactions.qfx", source_format: str = "qfx") -> ImportDocument:
    """Parse an OFX-family payload that must represent exactly one account."""
    documents = parse_ofx_documents(data, source_name, source_format)
    if len(documents) != 1:
        raise ValueError(
            "This file contains multiple accounts. "
            "Use File → Import File to import it, or export one account at a time."
        )

    return documents[0]


def parse_ofx_documents(data: bytes, source_name: str = "transactions.qfx", source_format: str = "qfx"
) -> tuple[ImportDocument, ...]:
    """Return one import document for each bank or credit-card statement."""
    text = _decode(data)
    if re.search(r"<INVSTMTRS\b", text, re.IGNORECASE):
        raise ValueError(
            "This file contains an investment account. ASterling does not currently support investment accounts."
        )

    statement_tag = r"<(CCSTMTRS|LOANSTMTRS|STMTRS)\b"
    statement_blocks = re.findall(rf"{statement_tag}[^>]*>(.*?)</\1\s*>", text, flags=re.IGNORECASE | re.DOTALL)
    if len(statement_blocks) != len(re.findall(statement_tag, text, re.IGNORECASE)):
        raise ValueError("The OFX file contains an incomplete account statement.")

    blocks_with_transactions = [(tag, block) for tag,
        block in statement_blocks if re.search(r"<(?:LOAN)?STMTTRN\b", block, re.IGNORECASE)]
    organization = _tag(text, "ORG")
    institution = _institution(" ".join(filter(None, (organization, _tag(text, "FI"), source_name))))
    asterling_export = organization == "ASterling Finance" and _tag(text, "FID") == "ASterling"
    source_hash = hashlib.sha256(data).hexdigest()
    if not statement_blocks:
        return (
            _parse_ofx_statement(text, source_name, source_format, institution, source_hash,
                is_credit_card=bool(re.search(r"<CCACCTFROM\b", text, re.IGNORECASE)),
                is_loan=bool(re.search(r"<LOANACCTFROM\b", text, re.IGNORECASE)), asterling_export=asterling_export),
        )

    if not blocks_with_transactions:
        raise ValueError("No transactions were found in this file.")

    documents = tuple(
        _parse_ofx_statement(block, source_name, source_format, institution, source_hash,
            is_credit_card=tag.casefold() == "ccstmtrs", is_loan=tag.casefold() == "loanstmtrs",
            asterling_export=asterling_export)
        for tag, block in blocks_with_transactions
    )
    return _merge_account_documents(documents)


def _merge_account_documents(documents: tuple[ImportDocument, ...]) -> tuple[ImportDocument, ...]:
    """Combine repeated statement responses for the same identified account."""
    merged: list[ImportDocument] = []
    positions: dict[str, int] = {}
    for document in documents:
        key = document.linkable_account_key
        if not key:
            merged.append(document)
            continue

        position = positions.get(key)
        if position is None:
            positions[key] = len(merged)
            merged.append(document)
            continue

        existing = merged[position]
        balance_source = max((existing, document), key=lambda item: item.balance_date or date.min)
        merged[position] = replace(existing, currency=existing.currency or document.currency,
            transactions=existing.transactions + document.transactions, ledger_balance=balance_source.ledger_balance,
            balance_date=balance_source.balance_date)

    return tuple(merged)


def _parse_ofx_statement(block: str, source_name: str, source_format: str, institution: str, source_hash: str, *,
    is_credit_card: bool, is_loan: bool, asterling_export: bool) -> ImportDocument:
    """Parse one account-specific statement aggregate."""

    transaction_list = OFX_TRANSACTION_LIST.search(block)
    source = OFX_SOURCE_ACCOUNT.search(block, 0, transaction_list.start() if transaction_list else len(block))
    account_text = source[2] if source else ""
    account_tag = source[1].upper() if source else ""
    raw_account_id = _tag(account_text, "LOANACCTID") or _tag(account_text, "ACCTID")
    account_mask = raw_account_id[-4:] if raw_account_id else None
    synthetic_account_id = asterling_export and bool(re.fullmatch(r"AS-[0-9]{8,}", raw_account_id or ""))
    masked_account_id = bool(raw_account_id and re.search(r"[*•]|[xX]{2,}|^[xX. -]*[0-9]{1,4}$", raw_account_id))
    account_type = _tag(account_text, "ACCTTYPE")
    if is_credit_card or account_tag == "CCACCTFROM":
        account_type = "CREDITCARD"
    elif is_loan or account_tag == "LOANACCTFROM":
        account_type = "LOAN"

    account_key = _account_key(institution, raw_account_id, account_type) if raw_account_id else None

    currency = _tag(block, "CURDEF")
    if currency and currency.strip().upper() != "USD":
        raise ValueError(f"ASterling currently supports USD imports only; this file uses {currency.strip()}.")

    transactions = []
    transaction_tag = "LOANSTMTTRN" if account_type == "LOAN" else "STMTTRN"
    transaction_blocks = re.findall(rf"<{transaction_tag}\b[^>]*>(.*?)</{transaction_tag}\s*>", block,
        flags=re.IGNORECASE | re.DOTALL)
    if len(transaction_blocks) != len(re.findall(r"<(?:LOAN)?STMTTRN\b", block, re.IGNORECASE)):
        raise ValueError("The OFX statement contains an incomplete or unexpected transaction.")

    for source_row, transaction_block in enumerate(transaction_blocks, start=1):
        fitid = _tag(transaction_block, "FITID")
        amount_text = _tag(transaction_block, "TRNAMT")
        posted = _tag(transaction_block, "DTPOSTED") or _tag(transaction_block, "DTUSER")
        name = _tag(transaction_block, "NAME")
        memo = _tag(transaction_block, "MEMO")
        label_hints = _split_labels(_tag(transaction_block, "LABELS") or "")
        transaction_type = (_tag(transaction_block, "LOANTRNTYPE") or _tag(transaction_block, "TRNTYPE") or "").upper()
        if not amount_text or not posted:
            raise ValueError(f"Transaction {source_row} is missing its date or amount.")

        transaction_date = _ofx_date(posted)
        amount = dollars_to_cents(amount_text)
        if not amount:
            continue

        payee = (name or memo or transaction_type or "Imported transaction").strip()
        clean_memo = memo.strip() if memo and memo.strip().casefold() != payee.casefold() else ""
        if not fitid:
            fitid = _fingerprint(transaction_date, amount, payee, clean_memo, source_row)

        prefix = f"ofx:{account_key or institution.casefold()}"
        is_transfer = (
            transaction_type == "XFER"
            or (account_type == "CREDITCARD" and transaction_type == "PAYMENT")
            or (account_type == "LOAN" and transaction_type == "PAYMENT")
        )
        transactions.append(
            ImportedTransaction(external_id=f"{prefix}:{fitid.strip()}", date=transaction_date, payee=payee,
                amount=amount, memo=clean_memo, category_hint="Transfer" if is_transfer else None,
                label_hints=label_hints, source_row=source_row)
        )

    if not transactions:
        raise ValueError("No transactions were found in this file.")

    ledger_text = _tag(block, "BALAMT")
    balance_date_text = _tag(block, "DTASOF")
    ledger_balance = dollars_to_cents(ledger_text) if ledger_text else None
    if account_type == "LOAN" and ledger_balance is not None:
        ledger_balance = -abs(ledger_balance)

    return ImportDocument(source_name=Path(source_name).name, source_format=source_format.upper(),
        source_hash=source_hash, institution=institution, account_key=account_key, account_mask=account_mask,
        account_type=account_type, currency=currency, transactions=tuple(transactions), ledger_balance=ledger_balance,
        balance_date=_ofx_date(balance_date_text) if balance_date_text else None,
        synthetic_account_id=synthetic_account_id, masked_account_id=masked_account_id)


def parse_csv(data: bytes, source_name: str = "transactions.csv", *, date_order: str | None = None) -> ImportDocument:
    if date_order is not None and date_order not in CSV_DATE_ORDERS:
        raise ValueError("Choose Month first or Day first for this CSV file.")

    text = _decode(data)
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel

    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
    if not reader.fieldnames:
        raise ValueError("The CSV file has no column headings.")

    headings = {_heading(name): name for name in reader.fieldnames if name}
    date_column = _column(headings, "date", "transactiondate", "posteddate", "postdate")
    payee_column = _column(headings, "description", "payee", "name", "transactiondescription", "merchant")
    amount_column = _column(headings, "amount", "transactionamount")
    debit_column = _column(headings, "debit", "withdrawal", "withdrawals")
    credit_column = _column(headings, "credit", "deposit", "deposits")
    type_column = _column(headings, "type", "transactiontype")
    memo_column = _column(headings, "memo", "details", "additionaldetails")
    category_column = _column(headings, "category", "transactioncategory")
    labels_column = _column(headings, "labels", "label", "tags", "tag")
    id_column = _column(headings, "fitid", "transactionid", "reference", "referencenumber")
    if not date_column or not payee_column or (not amount_column and not debit_column and not credit_column):
        raise ValueError("The CSV needs Date, Description/Payee, and Amount or Debit/Credit columns.")

    is_ally = {"date", "time", "amount", "type", "description"} <= headings.keys()
    detected_institution = _institution(source_name)
    institution = (
        "Ally Bank" if is_ally else detected_institution if detected_institution != "OFX Import" else "CSV Import"
    )
    occurrences: dict[str, int] = {}
    transactions = []
    account = _CSVAccountCheck(headings, reader.fieldnames)
    prefix = f"csv:{institution.casefold().replace(' ', '-')}"
    for row in reader:
        source_row = reader.line_num
        if None in row:
            raise ValueError(f"CSV row {source_row}: Too many fields for the column headings.")

        if not any((value or "").strip() for value in row.values()):
            continue

        try:
            transaction_date = _csv_date(row.get(date_column), date_order)
            payee = (row.get(payee_column, "") or "").strip()
            amount = _csv_amount(row, amount_column, debit_column, credit_column, type_column)
        except CSVDateOrderRequired:
            raise
        except ValueError as exc:
            raise ValueError(f"CSV row {source_row}: {exc}") from exc

        if not payee:
            raise ValueError(f"CSV row {source_row}: Payee/Description is blank.")

        if not amount:
            continue

        account.check_row(row, source_row)
        memo = (row.get(memo_column, "") or "").strip() if memo_column else ""
        raw_id = (row.get(id_column, "") or "").strip() if id_column else ""
        base = raw_id or _fingerprint(transaction_date, amount, payee, memo, 0)
        occurrences[base] = occurrences.get(base, 0) + 1
        occurrence = occurrences[base]
        unique_id = base if raw_id or occurrence == 1 else f"{base}:{occurrence}"
        transaction_type = (row.get(type_column, "") or "").casefold() if type_column else ""
        category_hint = (row.get(category_column, "") or "").strip() if category_column else None
        label_hints = _split_labels((row.get(labels_column, "") or "") if labels_column else "")
        if "transfer" in transaction_type:
            category_hint = "Transfer"

        transactions.append(
            ImportedTransaction(external_id=f"{prefix}:{unique_id}", date=transaction_date, payee=payee, amount=amount,
                memo=memo, category_hint=category_hint or None, label_hints=label_hints, source_row=source_row)
        )

    if not transactions:
        raise ValueError("No non-zero transactions were found in this CSV file.")

    return ImportDocument(source_name=Path(source_name).name, source_format="CSV",
        source_hash=hashlib.sha256(data).hexdigest(), institution=institution, account_key=None,
        account_mask=account.ending, account_mask_complete=account.complete, account_type=None, currency="USD",
        transactions=tuple(transactions))


class _CSVAccountCheck:
    def __init__(self, headings: dict[str, str], fieldnames: list[str]):
        number_headings = {"accountnumber", "accountlastfour", "accountlast4", "accountending"}
        self.number_columns = [name for name in fieldnames if name and _heading(name) in number_headings]
        self.name_column = headings.get("accountname")
        export_headings = {"account", "date", "payee", "debit", "credit", "category", "labels", "memo"}
        if self.name_column is None and export_headings <= headings.keys():
            self.name_column = headings["account"]

        identity_columns = set(self.number_columns)
        if self.name_column:
            identity_columns.add(self.name_column)

        if any(fieldnames.count(column) > 1 for column in identity_columns):
            raise ValueError("The CSV file has duplicate account headings.")

        self.ending = self._full_number = self._name = None
        self.complete = True

    def check_row(self, row: dict[str, str | None], source_row: int) -> None:
        identified = False
        for column in self.number_columns:
            number = re.sub(r"[\s-]", "", row.get(column) or "")
            if not number:
                continue

            if not re.fullmatch(r"[0-9xX*•]*[0-9]{4}", number):
                raise ValueError(f"CSV row {source_row}: The account number must end with four digits.")

            ending = number[-4:]
            full_number = number if len(number) > 4 and number.isdigit() else None
            if (self.ending and ending != self.ending) or (
                full_number and self._full_number and full_number != self._full_number
            ):
                raise ValueError(
                    f"CSV row {source_row}: The file contains conflicting account numbers. "
                    "Import one account per CSV file."
                )

            identified = True
            self.ending = ending
            self._full_number = full_number or self._full_number

        if self.number_columns and not identified:
            self.complete = False

        if self.name_column and (name := (row.get(self.name_column) or "").strip().casefold()):
            if self._name and name != self._name:
                raise ValueError(
                    f"CSV row {source_row}: The file contains more than one account. Import one account per CSV file."
                )

            self._name = name


def _decode(data: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            pass

    raise ValueError("The transaction file uses an unsupported text encoding.")


def _split_labels(value: str) -> tuple[str, ...]:
    return alphabetize_labels(re.split(r"[,;]", value))


def _tag(text: str, tag: str) -> str | None:
    match = re.search(rf"<{re.escape(tag)}\b[^>]*>\s*([^<\r\n]*)", text, flags=re.IGNORECASE)
    if not match:
        return None

    value = html.unescape(match.group(1)).strip()
    return value or None


def _ofx_date(value: str) -> date:
    digits = re.sub(r"\D", "", value)
    if len(digits) < 8:
        raise ValueError(f"Invalid OFX date: {value}")

    try:
        return datetime.strptime(digits[:8], "%Y%m%d").date()
    except ValueError as exc:
        raise ValueError(f"Invalid OFX date: {value}") from exc


def _csv_date(value: str | None, date_order: str | None) -> date:
    cleaned = (value or "").strip()
    if match := CSV_YEAR_FIRST.fullmatch(cleaned):
        year, _, month, day = match.groups()
        try:
            return date(int(year), int(month), int(day))
        except ValueError as exc:
            raise ValueError(f"Invalid date {cleaned!r}.") from exc

    if match := CSV_YEAR_LAST.fullmatch(cleaned):
        first_text, _, second_text, year_text = match.groups()
        first, second, year = int(first_text), int(second_text), int(year_text)
        if len(year_text) == 2:
            year += 2000 if year <= 68 else 1900

        parsed = {}
        for order, month, day in (("month_first", first, second), ("day_first", second, first)):
            if date_order is not None and order != date_order:
                continue

            try:
                parsed[order] = date(year, month, day)
            except ValueError:
                continue

        if parsed:
            if len(parsed) == 2 and first != second:
                raise CSVDateOrderRequired(cleaned, parsed["month_first"], parsed["day_first"])

            return next(iter(parsed.values()))

        if date_order is not None:
            raise ValueError(f"Invalid date {cleaned!r} for {CSV_DATE_ORDERS[date_order]} order.")

    raise ValueError(f"Unsupported date {cleaned!r}.")


def _csv_amount(row, amount_column, debit_column, credit_column, type_column) -> int:
    if amount_column:
        raw = (row.get(amount_column, "") or "").strip()
        if not raw:
            raise ValueError("Amount is blank.")

        amount = dollars_to_cents(_clean_amount(raw))
        transaction_type = (row.get(type_column, "") or "").strip().casefold() if type_column else ""
        if transaction_type in {"debit", "withdrawal", "purchase", "fee"}:
            amount = -abs(amount)
        elif transaction_type in {"credit", "deposit", "refund", "interest"}:
            amount = abs(amount)

        return amount

    debit = (row.get(debit_column, "") or "").strip() if debit_column else ""
    credit = (row.get(credit_column, "") or "").strip() if credit_column else ""
    if debit and credit:
        raise ValueError("Both Debit and Credit contain amounts.")

    if not debit and not credit:
        raise ValueError("Debit and Credit are blank.")

    amount = dollars_to_cents(_clean_amount(debit or credit))
    return -abs(amount) if debit else abs(amount)


def _clean_amount(value: str) -> str:
    return value.strip().replace("(", "-").replace(")", "")


def _heading(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.casefold())


def _column(headings: dict[str, str], *aliases: str) -> str | None:
    for alias in aliases:
        if alias in headings:
            return headings[alias]

    return None


def _institution(value: str) -> str:
    folded = value.casefold()
    normalized = re.sub(r"[^a-z0-9]", "", folded)
    if "ally" in normalized:
        return "Ally Bank"

    if "pnc" in normalized:
        return "PNC Bank"

    if "capitalone" in normalized:
        return "Capital One"

    if "citi" in normalized:
        return "Citi"

    return "OFX Import"


def _account_key(institution: str, raw_account_id: str, account_type: str | None = None) -> str:
    material = (f"{institution.casefold()}\0{(account_type or '').casefold()}\0{raw_account_id.strip()}").encode(
        "utf-8"
    )
    return hashlib.sha256(material).hexdigest()


def _fingerprint(transaction_date: date, amount: int, payee: str, memo: str, occurrence: int) -> str:
    material = "\0".join(
        (transaction_date.isoformat(), str(amount), " ".join(payee.casefold().split()),
            " ".join(memo.casefold().split()), str(occurrence))
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()

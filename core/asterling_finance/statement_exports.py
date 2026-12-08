"""Write ledger activity as CSV or QFX."""

from __future__ import annotations

import csv
import html
import uuid
from datetime import date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Iterable

from .ledger_queries import validate_date_range
from .models import cents_to_decimal, cents_to_dollars
from .transaction_import import csv_text

if TYPE_CHECKING:
    from .database import FinanceConnection
    from .service import FinanceService


def export_csv(connection: FinanceConnection, destination: str | Path, account_ids: Iterable[int], start: date,
    end: date) -> int:
    validate_date_range(start, end)

    ids = list(account_ids)
    if not ids:
        return 0

    placeholders = ",".join("?" for _ in ids)
    rows = connection.execute(
        f"""SELECT a.name account, t.transaction_date, p.name payee, t.amount,
                       c.name category, t.memo,
                       COALESCE((
                           SELECT GROUP_CONCAT(name, ', ') FROM (
                               SELECT l.name AS name FROM transaction_labels tl
                               JOIN labels l ON l.id = tl.label_id
                               WHERE tl.transaction_id = t.id
                               ORDER BY l.name COLLATE NOCASE
                           )
                       ), '') AS labels
               FROM transactions t JOIN accounts a ON a.id = t.account_id
                JOIN payees p ON p.id = t.payee_id JOIN categories c ON c.id = t.category_id
                WHERE t.account_id IN ({placeholders}) AND t.transaction_date BETWEEN ? AND ?
                  AND t.transaction_state != 'voided'
                ORDER BY a.name COLLATE NOCASE, t.transaction_date, t.id""",
        (*ids, start.isoformat(), end.isoformat()),
    ).fetchall()
    with Path(destination).open("w", newline="", encoding="utf-8") as output:
        writer = csv.writer(output)
        writer.writerow(["Account", "Date", "Payee", "Debit", "Credit", "Category", "Labels", "Memo"])
        for row in rows:
            amount = cents_to_dollars(abs(row["amount"])).replace("$", "").replace(",", "")
            writer.writerow(
                [csv_text(row["account"]), row["transaction_date"], csv_text(row["payee"]),
                    amount if row["amount"] < 0 else "", amount if row["amount"] > 0 else "", csv_text(row["category"]),
                    csv_text(row["labels"]), csv_text(row["memo"])]
            )

    return len(rows)


def export_qfx(finance: FinanceService, destination: str | Path, account_id: int, start: date, end: date) -> int:
    validate_date_range(start, end)

    connection = finance.db.connection
    with connection.read_snapshot():
        account = finance.get_account(account_id)
        rows = connection.execute(
            """SELECT t.id, t.transaction_date, t.amount, t.memo, t.external_id,
                          p.name AS payee, c.name AS category,
                          COALESCE((
                              SELECT GROUP_CONCAT(name, ', ') FROM (
                                  SELECT l.name AS name FROM transaction_labels tl
                                  JOIN labels l ON l.id = tl.label_id
                                  WHERE tl.transaction_id = t.id
                                  ORDER BY l.name COLLATE NOCASE
                              )
                          ), '') AS labels
                   FROM transactions t JOIN payees p ON p.id = t.payee_id
                   JOIN categories c ON c.id = t.category_id
                   WHERE t.account_id = ? AND t.transaction_date BETWEEN ? AND ?
                     AND t.transaction_state != 'voided'
                   ORDER BY t.transaction_date, t.id""",
            (account_id, start.isoformat(), end.isoformat()),
        ).fetchall()
        ledger_balance = finance.balance_on(account_id, end)

    is_credit_card = account.account_type.casefold() == "credit card"
    timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
    lines = ["OFXHEADER:100", "DATA:OFXSGML", "VERSION:102", "SECURITY:NONE", "ENCODING:USASCII", "CHARSET:1252",
        "COMPRESSION:NONE", "OLDFILEUID:NONE", "NEWFILEUID:NONE", "", "<OFX>", "<SIGNONMSGSRSV1>", "<SONRS>",
        "<STATUS>", "<CODE>0", "<SEVERITY>INFO", "</STATUS>", f"<DTSERVER>{timestamp}", "<LANGUAGE>ENG", "<FI>",
        "<ORG>ASterling Finance", "<FID>ASterling", "</FI>", "</SONRS>", "</SIGNONMSGSRSV1>"]
    if is_credit_card:
        lines.extend(
            ("<CREDITCARDMSGSRSV1>", "<CCSTMTTRNRS>", f"<TRNUID>{uuid.uuid4().hex}", "<STATUS>", "<CODE>0",
                "<SEVERITY>INFO", "</STATUS>", "<CCSTMTRS>", "<CURDEF>USD", "<CCACCTFROM>",
                f"<ACCTID>AS-{account.id:08d}", "</CCACCTFROM>")
        )
    else:
        account_type = {"savings": "SAVINGS", "investment": "MONEYMRKT"}.get(account.account_type.casefold(), "CHECKING"
        )
        lines.extend(
            ("<BANKMSGSRSV1>", "<STMTTRNRS>", f"<TRNUID>{uuid.uuid4().hex}", "<STATUS>", "<CODE>0", "<SEVERITY>INFO",
                "</STATUS>", "<STMTRS>", "<CURDEF>USD", "<BANKACCTFROM>", "<BANKID>ASterling",
                f"<ACCTID>AS-{account.id:08d}", f"<ACCTTYPE>{account_type}", "</BANKACCTFROM>")
        )

    lines.extend(
        ("<BANKTRANLIST>", f"<DTSTART>{start.strftime('%Y%m%d')}000000", f"<DTEND>{end.strftime('%Y%m%d')}235959")
    )
    for row in rows:
        if row["category"].casefold() == "transfer":
            transaction_type = "XFER"
        elif is_credit_card and row["amount"] > 0:
            transaction_type = "PAYMENT"
        else:
            transaction_type = "CREDIT" if row["amount"] > 0 else "DEBIT"

        fitid = row["external_id"] or f"local-{row['id']}"
        lines.extend(
            ("<STMTTRN>", f"<TRNTYPE>{transaction_type}", f"<DTPOSTED>{row['transaction_date'].replace('-', '')}000000",
                f"<TRNAMT>{cents_to_decimal(row['amount'])}", f"<FITID>{_qfx_text(fitid)}",
                f"<NAME>{_qfx_text(row['payee'])}")
        )
        if row["memo"]:
            lines.append(f"<MEMO>{_qfx_text(row['memo'])}")

        if row["labels"]:
            lines.append(f"<LABELS>{_qfx_text(row['labels'])}")

        lines.append("</STMTTRN>")

    lines.extend(
        ("</BANKTRANLIST>", "<LEDGERBAL>", f"<BALAMT>{cents_to_decimal(ledger_balance)}",
            f"<DTASOF>{end.strftime('%Y%m%d')}235959", "</LEDGERBAL>", "</CCSTMTRS>" if is_credit_card else "</STMTRS>",
            "</CCSTMTTRNRS>" if is_credit_card else "</STMTTRNRS>",
            ("</CREDITCARDMSGSRSV1>" if is_credit_card else "</BANKMSGSRSV1>"), "</OFX>", "")
    )
    content = "\r\n".join(lines).encode("ascii", errors="xmlcharrefreplace")
    Path(destination).write_bytes(content)
    return len(rows)


def _qfx_text(value: str) -> str:
    return html.escape(str(value), quote=False).replace("\r", " ").replace("\n", " ")

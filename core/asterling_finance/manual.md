# ASterling Finance User Guide

## Accounts and the ledger

Use the plus button beside Accounts or choose Accounts → New Account. Enter a negative opening balance for a credit card you owe money on, or a positive balance if the card has a credit. For a loan, enter the amount owed. Choose Import opening history to start with a statement for one account. If it includes an ending balance, ASterling can calculate the opening balance.

Pick an account to see up to 250 of its latest entries. Choose Older Transactions to open an earlier page. Use the entry row to add a transaction, or double-click a saved row to edit it. The balance includes pending transactions. Voided transactions stay visible and have no effect on the balance. To keep an account's history while removing it from active totals, choose Accounts → Archive Current Account.

A brief “Transaction saved” message confirms a saved entry, edit, or transfer. Right-click a saved row for transaction, status, and attachment actions. On Linux, you can also select a row and press Shift+F10 or the Menu key to open these actions.

Enter a search term of at least three characters in the ledger filter to search the account's full history. To search a single field, use a prefix such as payee:grocer. The supported prefixes are payee:, category:, label:, and memo:. Choose Transactions → Search All Transactions to search across accounts or filter by date, amount, or status.

## Import a statement

1. Choose File → Import File and open a QFX, OFX, QBO, or CSV statement. Use one account per CSV file.
2. Choose the destination account. ASterling compares the file's account details with prior imports and any last four digits saved in the account settings. If the preview asks you to confirm the destination, check it against your statement.
3. Check the dates, categories, labels, and duplicates in the preview. If the preview offers a balance adjustment, select it only after checking it against the statement. Choose Continue, review any suggested payee matches, then choose Import to save the reviewed entries.

In a CSV, use Date and either Payee or Description. For amounts in US dollars, use a signed Amount column, with withdrawals negative and deposits positive, or use separate Debit and Credit columns with one amount per row. Optional columns include Category, Labels, Memo, Account Number, and Account Last Four.

If you see Choose CSV Date Order, select Month first for March 4 or Day first for April 3 when the file says 03/04/2026. The choice applies to dates that end with the year. Dates like 2026-04-03 are read as April 3. Verify the parsed dates in the preview.

Choose File → Undo Last Import to remove the latest import for the selected account.

## Transfers, splits, and receipts

Use Accounts → Transfer Between Accounts for a single movement between accounts you track, such as a credit card payment. ASterling creates a linked entry in each account.

For a payment that covers several expenses or accounts, select the saved entry and choose Transactions → Edit Transaction Split. Enter signed amounts that add up to the original entry. A $2,500 mortgage withdrawal could use these allocations.

- Enter -700 for the mortgage account to reduce the amount owed.
- Enter -1500 for the interest expense category.
- Enter -300 for the escrow account if you track it separately, or assign it to a category.

Check off the original payment when reconciling checking. To change principal or escrow, open the original split from the linked entry. Undo any affected reconciliations before changing account amounts or destinations, or deleting the payment.

Use Transactions → Add Attachment to attach a receipt to the selected entry. Use Save Attachment As to export a copy.

## Reconcile an account

1. Select the account and choose Transactions → Reconcile Current Account.
2. Enter your statement date and ending balance, then choose Review.
3. Check that the selected entries match the statement. Previously cleared entries are selected for you. Use Select All if every listed entry belongs on the statement, or Clear Selection to start over.
4. When the difference is zero, choose Reconcile to save. Use Undo Last Reconciliation to reopen the most recent statement for the selected account.

## Reports and small-business books

Use the Reports menu to review balances, spending, and cash flow. In the report, choose Export and give the file a .pdf, .html, or .csv extension. From the File menu, you can export ledger activity for all accounts to CSV, or for the current account to CSV or QFX. In search or report tables, double-click a linked transaction to open it in the ledger.

For separate business books, choose File → New Database and select Set up business bookkeeping. To set up an open database, choose Manage → Business Setup. Use Manage → Business Category Roles to assign categories for Business Profit & Loss. Run Month-End Review to find transactions that still need attention.

Choose Reports → Owner Equity for direct contributions, owner-funded expenses, draws, and net owner equity activity for a date range. The report uses posted amounts from categories assigned the Owner Equity role. Positive amounts count as contributions and negative amounts count as draws. Expenses the owner funds without reimbursement appear separately. Choose View Chart to plot the totals or Transaction Detail to review the entries behind them.

Use Manage → Add Marketplace Clearing Account to track sales, fees, refunds, and payouts. Use Transactions → Record Owner-Paid Expense when you pay a business cost personally. Attach a receipt and choose whether the business owes you reimbursement.

Business databases also offer these reports:

- Monthly Profit & Loss charts revenue, expenses, and profit. Compare with the preceding block of calendar months or the same months last year.
- Financial Position shows posted balances, tracked assets and liabilities, and net tracked assets as of a date.
- Business Cash Flow reconciles posted checking, savings, and cash balances. It shows marketplace settlements, card and reimbursement payments, equipment purchases, debt, and owner financing separately. Transfers between cash accounts cancel when both sides are posted in the period.
- Marketplace Settlement reconciles opening and remaining balances using sales, refunds, fees and expenses, linked payouts, and other activity. Select a marketplace or plot the combined clearing activity.
- Year-End Tax Review shows category totals and transaction detail with receipt counts and review reasons. Flagged transfers appear separately from category amounts. Export either view for your bookkeeper.

## Back up and restore

Your books and receipts are stored in the database. On first launch, create a database at a location you choose or open an existing one. The suggested location is ~/.asterling/finance.db. ASterling reopens the last database you used by default. Choose File → Startup Database to always open a specific file. Use File → Open to pick a database you previously created or opened. Choose Other… to browse for a file. Use File → Save As to copy the open database and switch to the copy.

Use File → Back Up Database to save a copy somewhere else. ASterling creates or refreshes the day's backup when you open or close a book and keeps up to 14 daily copies in a backups folder beside each database. To recover your books, open the database you want to replace and choose File → Restore Database. ASterling verifies the backup and saves a safety copy of the open database before replacing it.

If the original database won’t open, make a separate copy of a backup and open that copy with File → Open.

Use File → Check & Repair Database if you suspect a problem. It creates a safety backup before applying supported repairs. Use Undo Last Ordinary Change to reverse the latest ordinary edit in the current session. Imports and reconciliations have separate undo commands.

Application logs are stored separately. Use Manage → Log Retention to set how long they are kept, or Clear Generated Local Data to remove logs and other generated files.

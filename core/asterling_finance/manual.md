# ASterling Finance User Guide

## Accounts and the ledger

If your account starts partway through the book, enter an opening date on or before its first transaction. The opening balance takes effect at the start of that day. Leave it blank when the balance predates all activity. Older books retain undated openings until you specify dates. Opening balances offset Opening Balance Equity. Use zero openings and dated contribution or transfer entries for new financing.

Use **New Account** in the sidebar or **Accounts → New Account**. Enter a negative opening balance for a credit card you owe money on, or a positive balance if the card has a credit. For a loan, enter the amount owed. Choose Import opening history to start with a statement for one account. If it includes an ending balance, ASterling can calculate the opening balance.

Pick an account to see up to 250 of its latest entries. Choose Older Transactions to open an earlier page. Fill in the entry row and click **Add** or press Return. Press Shift-Command-N on macOS or Ctrl+Shift+N on Linux to focus the entry row. Choose **Transactions → New Transaction** for the full form. Double-click a saved row to edit it. The balance includes pending transactions. Voided transactions stay visible and have no effect on the balance. To keep an account's history while removing it from active totals, right-click the account and choose **Archive Account**. Right-click a visible archived account and choose **Restore Account** to add transactions again. To restore an account that isn't listed, choose **Accounts → Restore Archived Account**.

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

Use the Reports menu to review balances, spending, and cash flow. In the report, choose Export and give the file a .pdf, .html, or .csv extension. From the File menu, you can export all non-equity accounts to CSV, or the current regular account to CSV or QFX. In search or report tables, double-click a linked transaction to open it in the ledger.

For separate business books, choose File → New Database and select Set up business bookkeeping. To set up an open database, choose Manage → Business Setup. Use Manage → Business Category Roles to assign categories for Business Profit & Loss. Run Month-End Review to find transactions that still need attention.

In personal or business books, choose Reports → General Journal to inspect the debits and credits generated by posted ledger entries. Postings with the same Entry ID belong to one journal entry. A linked transfer posted on different dates uses Transfers in Transit until both sides are posted. Select Include undated opening balances to see the original opening entries alongside the period's activity. Double-click a posting with a transaction ID to open the corresponding ledger entry.

**Business Profit & Loss** uses posted transaction dates. It recognizes invoices and bills on their issue dates, even if payment comes later. It includes manual noncash adjustments. There is no separate cash-basis conversion. Monthly Income and Spending uses register amounts and can include pending entries and owner funding. Use the business reports for profit.

A **provisional** result means some entries need review. Open Transaction Detail for reasons. Unassigned categories, system adjustments, Tax Review and unresolved activity are excluded from profit. Other Income and Other Expense affect net profit after operating profit. Asset gains, losses and write-offs also affect net profit. To flag a transaction for the bookkeeper without changing its classification, choose Transactions → Mark Selected Tax-related. Book gains can differ from taxable gains.

Use a **Current Asset** for prepayments and a **Current Liability** for obligations such as customer deposits. Enter amounts owed as negative opening balances for these liabilities. In older books, check accounts named Other and give liabilities an explicit type. For loan payments, transfer principal to the loan register. Split out interest as an expense. Use Month-End Review to find older payments categorized as Loan Principal, then edit each payment and choose its loan. From the loan register, choose the cash or bank account. ASterling leaves the loan unchanged until you link the payment.

Choose Reports → Owner Equity for direct contributions, owner-funded expenses, draws, and net owner equity activity for a date range. The report uses posted amounts from categories assigned the Owner Equity role. Positive amounts count as contributions and negative amounts count as draws. Expenses the owner funds without reimbursement appear separately. Choose View Chart to plot the totals or Transaction Detail to review the entries behind them.

In business books, open **Owner Capital** or another register under **Equity** in the sidebar. To add a capital account, choose **New Account** and select **Equity** as the account type.

Choose **Record Contribution** to add cash, an asset, or an expensed contribution. Use **Equity Actions** for cash draws, reclassification, and **Export Equity Register to CSV**. **File → Export Current Account to CSV** also exports the selected equity register. The CSV contains posted entries in the requested date range with their running balances.

Registers open on their newest entries. Choose **Older Entries** to browse back. Select a row and press Return or double-click it to open the entry. Use **Reclassify Equity** to move capital between two equity accounts without affecting cash or profit. Open a reclassification from either register or the General Journal to inspect, edit, or delete it.

Transactions with an Owner Equity category go to Owner Capital by default. Select a posted transaction and choose Transactions → Assign Equity Account to change that default for the transaction. In Edit Transaction Split, choose an equity account as the destination on each applicable line. For a $1,000 deposit funded by two partners, enter $600 for one capital account and $400 for the other. A split line with a chosen equity account keeps its own destination. You can also choose an equity account when recording an asset contribution, a noncash draw, or an owner-funded expense. Financial Position lists each capital account alongside opening balance equity and accumulated profit or loss. Unclassified activity and unresolved transfers appear below equity under Items to Review.

Use Manage → Add Marketplace Clearing Account to track sales, fees, refunds, and payouts. Use Transactions → Record Owner-Paid Expense when you pay a business cost personally. Attach a receipt and choose whether the business owes you reimbursement.

Business databases also offer these reports:

- Monthly Profit & Loss charts revenue, expenses, and profit. Compare with the preceding block of calendar months or the same months last year.
- Financial Position shows posted balances, tracked assets and liabilities, and net tracked assets as of a date. It shows outstanding debits and credits from different transfers separately.
- Business Cash Flow reconciles posted checking, savings, and cash balances. It shows marketplace settlements, card and reimbursement payments, equipment purchases, debt, and owner financing separately. Transfers between cash accounts cancel when both sides are posted in the period.
- Marketplace Settlement reconciles opening and remaining balances using sales, refunds, fees and expenses, linked payouts, and other activity. Select a marketplace or plot the combined clearing activity.
- Year-End Tax Review shows category totals and transaction detail with receipt counts and review reasons. Flagged transfers appear separately from category amounts. Export either view for your bookkeeper.

## Invoices, bills and sales tax

1. Choose **Transactions → New Invoice** for a sale or **New Bill** for a vendor charge. Create the requested Accounts Receivable or Accounts Payable register if needed. Use separate registers from your bank accounts. Assign an Income or Operating Expense category in Manage → Business Category Roles before posting.
2. Enter the number, customer or vendor, issue date, due date, total and category. Each document has one category and a memo for the description. An invoice number is unique across customers. Bill numbers are unique for each vendor.
3. For sales tax you collect and owe, first create a **Sales Tax Payable** account. Enter the tax included in the invoice total and choose the liability account. For a $106 invoice with $6 tax, ASterling posts $100 revenue and $6 payable. On cash sales without invoices, split the deposit between the sales category and that liability account. Transfer the remittance from checking to the liability account. Enter tax amounts yourself.
4. Open **Transactions → Invoices and Receivables** or **Bills and Payables**. Double-click a row to see payment history, record a full or partial payment, or issue a credit. Include any reversed tax in the credit. To credit tax alone, enter the same amount in both fields. Print Invoice saves an HTML file you can open and print.
5. If the bank entry already exists, choose **Apply Existing Bank Entry** before reconciling. Select one posted deposit or withdrawal that fits the outstanding balance. The entire bank entry becomes a transfer. Recording a second payment would duplicate it. Payments settle the register without recognizing the income or expense again.

Use **As of** for a historical list and **Aging Report** to export outstanding amounts grouped by days past due. The detail window includes all posted payments and credits, including future-dated ones. Month-End Review compares open items with each register. Investigate differences such as transactions entered directly in a receivable or payable account. Posted documents and payments are protected from ordinary ledger editing and deletion. Check the selected document and account before posting. Overpayments and allocations of a single payment across multiple documents are unsupported.

## Adjustments, closing and accountant exports

- **Reports → Trial Balance** shows cumulative debit and credit balances through the chosen day. **General Ledger** groups journal postings by account with opening and closing balances. A positive running balance means a debit balance. The reports retain accumulated earnings across years.
- Choose **Transactions → Journal Adjustment** for balanced entries. Enter the number of lines, date and reason. For example, debit Professional Fees $100 and credit a Current Liability $100 for an accrued cost. The Journal Adjustments register groups the postings and has zero net activity. Categories used by adjustments keep their reporting roles. Use **Reverse Journal Adjustment** to create an offsetting entry on or after the original date.
- **Reports → Compare Marketplace Statement** compares amounts you enter against the selected clearing register. Use signed amounts for refunds, fees, payouts and other activity. Check the unexplained difference to see whether the opening balance and activity add up to the ending balance. Compare totals with the platform statement and investigate differences before closing.
- **Reports → Asset Rollforward** reconciles recorded book values, additions, reductions and disposals. Lifetime costs and depreciation include activity on assets since sold. An optional tax basis comes from the most recent entry where you supplied it.
- Run **Month-End Review** before locking a period. Resolve outstanding classifications, statement differences and document mismatches. **Manage → Accounting Periods** protects posted amounts and classifications through the locked end date, including earlier entries that determine the opening balances. To make a correction, reopen each lock covering or following the entry and give a reason. Locking a period does not post closing entries. **Manage → Change History** shows the latest 500 recorded changes. Amounts in the history details are in cents. Restoring an entire backup restores that copy’s locks and history.
- **Reports → Accountant Package** saves a private ZIP of CSV reports including financial statements, trial balance, general ledger, journal, asset and tax reviews, and any applicable aging and marketplace reports. Receipts remain in the book. Export supporting attachments separately.

## Track noncash assets

Choose Accounts → New Account. Select **Tangible Asset** for property such as equipment, vehicles, and real estate, or **Intangible Asset** for assets such as domain names. Give each asset its own account to track its book value and activity separately. For assets you plan to record as a dated purchase or contribution, start the account at zero. Use Financial Position to see posted book balances in personal or business books.

In personal books, use **Add Existing Asset** or **Remove Asset** under Record Asset Activity to record property entering or leaving your books without a payment. The General Journal offsets those entries against Personal Equity.

Choose Transactions → Record Asset Activity to buy, sell, write off, depreciate, amortize, contribute, or withdraw an asset. A purchase links the asset to the payment account. For a sale, enter the proceeds and the book value sold. Leave the book value blank to remove the entire posted balance. Any difference between the proceeds and the book value appears as a non-operating gain or loss in business Profit & Loss. A write-off or noncash draw can also remove a specified portion of the balance. Enter depreciation and amortization as manual reductions. These count as operating expenses in business Profit & Loss.

In business books, choose Transactions → Record Owner Contribution. Choose Capitalize as an asset when the business is recognizing property, such as a computer or the rights to a transferred domain name. The value entered increases the asset and appears under Non-Cash Contributions in Owner Equity. Choose Record as an expense for a contribution the business is expensing immediately. It appears under Owner-Funded Expenses. For a cost the owner paid personally, such as a routine registrar fee recorded as an expense, use Record Owner-Paid Expense and leave reimbursement off if the owner is funding it. A noncash draw reduces the asset and appears under Non-Cash Owner Draws.

Keep the contribution value or purchase price distinct from any optional original acquisition cost, fair market value, or tax basis. Attach documentation to the asset entry. Select either side of a recorded purchase or sale, or select another asset entry, and choose Transactions → Asset Transaction Details to see the book value and edit the supplementary amounts. To correct the amount on a recorded asset transaction, delete it and record it again.

Business Cash Flow shows payments from cash accounts for recorded purchases and proceeds from recorded sales. Ordinary cash transfers involving an asset account appear under Asset Account Transfers. Purchases made on a card affect cash when the card is paid. Contributions, draws of property, depreciation, amortization, and write-offs leave cash unchanged. A change to an earlier entry that would leave too little book value for a later reduction requires correcting that reduction or its supporting entries first.

## Back up and restore

Your books and receipts are stored in the database. On first launch, create a database at a location you choose or open an existing one. The suggested location is ~/.asterling/finance.db. ASterling reopens the last database you used by default. Choose File → Startup Database to always open a specific file. Use File → Open to pick a database you previously created or opened. Choose Other… to browse for a file. Use File → Save As to copy the open database and switch to the copy.

Use File → Back Up Database to save a copy somewhere else. ASterling creates or refreshes the day's backup when you open or close a book and keeps up to 14 daily copies in a backups folder beside each database. To recover your books, open the database you want to replace and choose File → Restore Database. ASterling verifies the backup and saves a safety copy of the open database before replacing it.

If the original database won’t open, make a separate copy of a backup and open that copy with File → Open.

Use File → Check & Repair Database if you suspect a problem. It creates a safety backup before applying supported repairs. Use Undo Last Ordinary Change to reverse the latest ordinary edit in the current session. Imports and reconciliations have separate undo commands.

Application logs are stored separately. Use Manage → Log Retention to set how long they are kept, or Clear Generated Local Data to remove logs and other generated files.

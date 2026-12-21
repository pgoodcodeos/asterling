# ASterling Finance User Guide

## Accounts and the ledger

If your account starts partway through the book, enter an opening date on or before its first transaction. The opening balance takes effect at the start of that day. Leave it blank when the balance predates all activity. Older books retain undated openings until you specify dates. Opening balances offset Opening Balance Equity. Use zero openings and dated contribution or transfer entries for new financing.

Use **New Account** in the sidebar or **Accounts → New Account**. Enter a negative opening balance for a credit card you owe money on, or a positive balance if the card has a credit. For a loan, enter the amount owed. Choose **Import opening history** to start with a statement for one account. If it includes an ending balance, ASterling can calculate the opening balance.

Expand **Accounts** or **Assets** in the sidebar to find a ledger. In business books, look for **Equity** in the **Accounts** section. Select an account to see up to 250 recent entries. Choose **Older Transactions** to go back.

Fill in the entry row and choose **Add** or press Return. Use **Transactions → Focus Transaction Entry Row** to jump to it with Shift-Command-N on macOS or Ctrl+Shift+N on Linux. Choose **Transactions → New Transaction** for the full form. Double-click an editable entry to change it. The balance includes pending transactions. Voided entries stay visible and have no effect on the balance.

Right-click an account and choose **Archive Account** to keep its history and remove it from active totals. To bring it back, right-click the account and choose **Restore Account**, or use **Accounts → Restore Archived Account** if the account is hidden.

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

For a payment that covers several expenses or accounts, select the saved entry and choose **Transactions → Split Transaction**. Use **Edit Split** or **Edit Original Split** when a split already exists. Enter signed amounts that add up to the original entry. A $2,500 mortgage withdrawal could use these allocations.

- Enter -700 for the mortgage account to reduce the amount owed.
- Enter -1500 for the interest expense category.
- Enter -300 for the escrow account if you track it separately, or assign it to a category.

Check off the original payment when reconciling checking. To change principal or escrow, open the original split from the linked entry. Undo any affected reconciliations before changing account amounts or destinations, or deleting the payment.

Use **Transactions → Mark Selected Transactions** to mark saved entries as cleared, reviewed, pending, posted, or tax-related. Use **Transactions → Attachments → Add Attachment** to attach a receipt, or **Save Attachment As** to export a copy. The ledger’s **More Actions** menu also offers shortcuts for splits, status changes, attachments, and linked assets.

## Reconcile an account

1. Select the account and choose Transactions → Reconcile Current Account.
2. Enter your statement date and ending balance, then choose Review.
3. Check that the selected entries match the statement. Previously cleared entries are selected for you. Use Select All if every listed entry belongs on the statement, or Clear Selection to start over.
4. When the difference is zero, choose Reconcile to save. Use Undo Last Reconciliation to reopen the most recent statement for the selected account.

## Monthly budgets

Set monthly category limits in personal and business books.

1. Choose **Manage → Monthly Budget…** and enter **Month (YYYY-MM)**.
2. Choose **Add or edit a limit**, select a category, then choose **Continue**.
3. Enter the limit in dollars and cents, then choose **Save Limit**.

Use **Manage → Categories & Labels → New Category…** to create a category first. **View month** shows a saved month's limits and spending. Choose **Remove a limit** to delete a category's limit or **Copy previous month** to fill categories without a limit. Copying never replaces a limit already set for the selected month. Limits do not roll over automatically.

For example, set Food to $500.00. If the month has $125.00 in spending, the report shows $125.00 actual and $375.00 remaining for Food. A $0 limit is a saved limit, while no limit means that category is unbudgeted. **Reports → Budget vs. Actual…** compares limits with actual spending and offers a chart and export.

Actual spending includes outflows from all active accounts, including pending entries and split category amounts. Voided entries, transfers, and asset activity are excluded. Credits and refunds do not offset spending. Unbudgeted spending still reduces the total remaining amount, which is planned limits minus all spending. Category renames keep their limits, and merging categories combines limits for the same month. Choose **Undo Last Ordinary Change** to undo a saved limit change. This command is under File on Linux and Edit on macOS.

## Reports and small-business books

Use the Reports menu to review balances, spending, and cash flow. In the report, choose Export and give the file a .pdf, .html, or .csv extension. Under **File → Export**, you can export all non-equity accounts to CSV, or the current regular account to CSV or QFX. In search or report tables, double-click a linked transaction to open it in the ledger.

For separate business books, choose File → New Database and select Set up business bookkeeping. To set up an open database, choose Manage → Business Setup. Use Manage → Business Category Roles to assign categories for Business Profit & Loss. Run Month-End Review to find transactions that still need attention.

In personal or business books, choose Reports → General Journal to inspect the debits and credits generated by posted ledger entries. Postings with the same Entry ID belong to one journal entry. A linked transfer posted on different dates uses Transfers in Transit until both sides are posted. Select Include undated opening balances to see the original opening entries alongside the period's activity. Double-click a posting with a transaction ID to open the corresponding ledger entry.

**Business Profit & Loss** uses the accrual basis. It recognizes posted invoices and bills on their issue dates and includes manual adjustments. Monthly Profit & Loss uses the same basis.

**Cash-Basis Profit & Loss** recognizes invoice and bill payments when applied. It allocates partial payments across outstanding lines and sales tax in proportion to the remaining amounts. Unapplied advances enter profit when applied. Sales tax payable and capitalized purchases stay out of profit. The report includes prepaid expense allocations, card purchases, owner-paid expenses, marketplace activity, depreciation, amortization and asset disposals. It includes other journal adjustments offset entirely by cash, bank or card entries. Review other manual accruals separately, especially if you settle them outside the invoice and bill workflows.

**Monthly Income and Spending (Register Activity)** can include pending entries and owner funding. Use the business reports for profit.

A **provisional** result means some entries need review. Open Transaction Detail for reasons. Unassigned categories, system adjustments, Tax Review and unresolved activity are excluded from profit. Other Income and Other Expense affect net profit after operating profit. Asset gains, losses and write-offs also affect net profit. To flag a transaction for the bookkeeper without changing its classification, choose **Transactions → Mark Selected Transactions → Tax-related**. Book gains can differ from taxable gains.

For advances against invoices or bills, use Payments and Advances. For other prepayments and obligations, use a **Current Asset** or **Current Liability** as appropriate. Enter amounts owed as negative opening balances for these liabilities. In older books, check accounts named Other and give liabilities an explicit type. For loan payments, transfer principal to the loan register. Split out interest as an expense. Use Month-End Review to find older payments categorized as Loan Principal, then edit each payment and choose its loan. From the loan register, choose the cash or bank account. ASterling leaves the loan unchanged until you link the payment.

Choose Reports → Owner Equity for direct contributions, owner-funded expenses, draws, and net owner equity activity for a date range. The report uses posted amounts from categories assigned the Owner Equity role. Positive amounts count as contributions and negative amounts count as draws. Expenses the owner funds without reimbursement appear separately. Choose View Chart to plot the totals or Transaction Detail to review the entries behind them.

In business books, open **Owner Capital** or another register under **Equity** in the sidebar. To add a capital account, choose **New Account** and select **Equity** as the account type.

Choose **Record Contribution** to add cash, an asset, or an expensed contribution. Use **Equity Actions** for cash draws, reclassification, and **Export Equity Register to CSV**. **File → Export → Export Current Account to CSV** also exports the selected equity register. The CSV contains posted entries in the requested date range with their running balances.

Registers open on their newest entries. Choose **Older Entries** to browse back. Select a row and press Return or double-click it to open the entry. Use **Reclassify Equity** to move capital between two equity accounts without affecting cash or profit. Open a reclassification from either register or the General Journal to inspect, edit, or delete it.

Transactions with an Owner Equity category go to Owner Capital by default. Select a posted transaction and choose Transactions → Assign Equity Account to change that default for the transaction. In Edit Transaction Split, choose an equity account as the destination on each applicable line. For a $1,000 deposit funded by two partners, enter $600 for one capital account and $400 for the other. A split line with a chosen equity account keeps its own destination. You can also choose an equity account when recording an asset contribution, a noncash draw, or an owner-funded expense. Financial Position lists each capital account alongside opening balance equity and accumulated profit or loss. Unclassified activity and unresolved transfers appear below equity under Items to Review.

Use Manage → Add Marketplace Clearing Account to track sales, fees, refunds, and payouts. Use Transactions → Record Owner-Paid Expense when you pay a business cost personally. Attach a receipt and choose whether the business owes you reimbursement.

For a payment covering several months, turn on **Spread over a prepaid term** and enter the coverage start and term in months. ASterling records the payment in a prepaid asset account and calculates month-end allocations by covered days. Choose **Transactions → Post Prepaid Expenses** to review and post all allocations due through a date. The remaining cost stays in the prepaid asset account until its allocations are posted. **Month-End Review** and the accounting period lock dialog list allocations that are still due. To correct the original purchase after saving, **Reverse Journal Adjustment** also reverses any posted allocations and cancels the rest.

Business databases also offer these reports:

- **Monthly Profit & Loss** charts net revenue and operating expenses as bars. A separate bar shows non-operating income or loss when it’s nonzero. Net profit is shown as a line. Choose **Previous period** or **Same period last year** to add a comparison line.
- **Financial Position** shows posted assets and liabilities as of a date. Asset detail rows explain tangible account balances with tracked cost, depreciation, impairment, and any unassigned balance. Outstanding debits and credits from different transfers appear separately.
- Business Cash Flow reconciles posted checking, savings, and cash balances. It shows marketplace settlements, card and reimbursement payments, equipment purchases, debt, and owner financing separately. Asset Sale Proceeds shows the cash received after selling fees, or the net cash payment when fees exceed proceeds. Transfers between cash accounts cancel when both sides are posted in the period. The report shows dated opening balances and balance adjustments separately after Net Cash Movement.
- Marketplace Settlement reconciles opening and remaining balances using sales, refunds, fees and expenses, linked payouts, and other activity. Select a marketplace or plot the combined clearing activity.
- Year-End Tax Review shows category totals and transaction detail with receipt counts and review reasons. Flagged transfers appear separately from category amounts. Export either view for your bookkeeper.

## Customers, vendors and statements

Use **Manage → Customers** or **Manage → Vendors** to save billing addresses, payment terms in days, default categories and receivable or payable accounts. Existing posted documents supply names when upgrading a book. Use distinct names for different parties. The same name can have separate customer and vendor records.

Double-click a party to create a document with its defaults or choose **Statement**. Select the date to see open amounts less unapplied payments. Choose **Activity** for payment history or **Export statement** for a printable HTML file.

## Invoices, bills and sales tax

- Under **Transactions → Invoices and Bills**, choose **New Invoice** or **New Bill** to post a single category immediately. Select an Accounts Receivable or Accounts Payable register. Use Income for a sale and Operating Expense for a vendor charge. Enter only customer-facing text in the invoice description. The private memo and category stay off the printed invoice. Each invoice number must be unique. Bill numbers are unique per vendor.
- For multiple lines or a draft, choose **Itemized Invoice** or **Itemized Bill** in the same submenu. Select the party, check the due date and create a draft. Enter each description, quantity, unit rate and discount amount. Bill lines can also post to tangible or intangible assets or a Current Asset such as prepaid insurance. Resume drafts under **Document Drafts**. Review the totals and choose **Post** to update the books.
- Create a **Sales Tax Payable** account for tax collected. In **Manage → Sales Tax Tables**, save a rate and liability account. Select a table on each taxable invoice line. The rate applies after the discount. A single-category invoice instead takes the tax included in the total. For a $106 invoice with $6 tax, ASterling posts $100 revenue and $6 payable. Transfer remittances from checking to the liability account.
- In **Transactions → Invoices and Bills**, choose **Invoices and Receivables** or **Bills and Payables** to view posted documents. Choose **As of** for historical balances or **Aging Report** for open documents grouped by days past due. Double-click a document for its history and open amount after all postings, including future dates. **Print Invoice** saves a printable HTML file with the total and balance due.

## Payments, advances and corrections

1. Open the document and choose **Record Payment**. For a bank entry already in the register, use **Apply Existing Bank Entry** before reconciling. This converts the entry to a linked transfer and keeps its bank payee. Verify any difference between the bank name and the customer or vendor. Bills can also be paid from a credit card.
2. To split a receipt or payment, enter amounts beside the open documents for that party and register. For example, allocate one $250 deposit as $100 and $150. Recording the same deposit separately as income would count the sale twice.
3. To keep an excess amount, confirm the remainder as unapplied funds. For a payment received or sent before a document exists, use **Transactions → Invoices and Bills → Payments and Advances** and leave the allocations blank. Apply the funds later under **Payment Options** on a document. Financial Position lists customer advances as liabilities and vendor advances as assets.
4. For a wrong allocation, choose **Payment Options** to release or move the amount. This leaves the bank entry intact. For a bounced payment, double-click the original receipt or payment under **Payments and Advances**. Review all affected documents and enter the reversal date and reason. The reversal offsets the entire bank entry. Release any advances already applied elsewhere first.
5. Choose **Issue Credit** or **Record Vendor Credit**. Select the original line for itemized documents. A correction reduces the original category. For a customer return or allowance choose a Sales Returns category to preserve gross revenue. Enter the tax included in the credit, using the full credit amount for a tax-only correction. For a paid document, confirm release of the paid portion. Apply that balance elsewhere or use **Payments and Advances → Refund Unapplied Funds** when money changes hands.
6. For an uncollectible invoice, use **Payment Options → Write off bad debt** and select a bad debt expense category. The write-off reduces the receivable without reversing sales tax. Use a separate credit for any tax correction.

When several payments are available, releases, applications and refunds use the most recent available funds first. A reversal follows the original payment to each document or unapplied balance where it now sits. It cannot take money from a replacement payment or reverse money already refunded.

Posted documents and payments are protected from ordinary edits and deletion. Use dated corrections. **Month-End Review** compares each register with open documents less advances, flags differing payees and highlights possible duplicate payments. These matches are suggestions. Check the underlying bank entries before locking a period.

## Adjustments, closing and accountant exports

- **Reports → Trial Balance** shows cumulative debit and credit balances through the chosen day. **General Ledger** groups journal postings by account with opening and closing balances. A positive running balance means a debit balance. The reports retain accumulated earnings across years.
- Choose **Transactions → Journal Adjustment** for balanced entries. Enter the number of lines, date and reason. For example, debit Professional Fees $100 and credit a Current Liability $100 for an accrued cost. The Journal Adjustments register groups the postings and has zero net activity. Categories used by adjustments keep their reporting roles. Use **Reverse Journal Adjustment** to create an offsetting entry on or after the original date.
- **Reports → Compare Marketplace Statement** compares amounts you enter against the selected clearing register. Use signed amounts for refunds, fees, payouts and other activity. Check the unexplained difference to see whether the opening balance and activity add up to the ending balance. Compare totals with the platform statement and investigate differences before closing.
- **Reports → Asset Reports → Asset Rollforward by Account** reconciles recorded book values, additions, reductions and disposals. Lifetime costs and depreciation include activity on assets since sold. An optional tax basis comes from the most recent entry where you supplied it.
- Run **Month-End Review** before locking a period. Resolve outstanding classifications, statement differences and document mismatches. **Manage → Accounting Periods** protects posted amounts and classifications through the locked end date, including earlier entries that determine the opening balances. To make a correction, reopen each lock covering or following the entry and give a reason. Locking a period does not post closing entries. **Manage → Change History** shows the latest 500 recorded changes. Amounts in the history details are in cents. Restoring an entire backup restores that copy’s locks and history.
- **Reports → Accountant Package** saves a private ZIP of CSV reports, including financial statements, journals, tax reviews, and any applicable aging and marketplace reports. If the book has tracked property, it also includes the Asset Register, Fixed Asset Rollforward, and recorded tax asset details. Export supporting attachments separately.

## Track noncash assets

Open **Add** next to **Assets** in the sidebar and choose **New Asset Account**. You can also use **Accounts → Assets → New Asset Account**. Choose **Tangible Asset** for equipment, vehicles, or real estate, and **Intangible Asset** for assets such as domain names.

An account can hold several items. For example, use one **Computers** account and give each computer its own record in the Asset Register. Start with a zero opening balance when you plan to record the purchases or contributions yourself.

## Track individual property

Choose **Add → New Asset** next to **Assets** in the sidebar, or choose **New Asset** in the toolbar. For a purchase, **How to record the cost** offers two choices.

- **Capitalize in Computers**, for example, adds the cost to the Computers asset account. The item has a book value you can depreciate.
- **Expense purchase · no asset account** records the cost in an expense category. The item stays in the Asset Register at zero book value.

Enter **Serial number** below **Asset name** when you have one. Use **Classification** to group items across accounts. You can also save locations, warranty dates, and supporting documents.

- **Purchase** uses **Acquisition date** for the ledger entry. For a down payment and loan, choose **Purchase with multiple funding sources**. Enter up to three amounts that add up to the price. Record later loan payments separately.
- If the owner buys a computer for the business with personal funds and covers the cost, choose **Owner-paid purchase** and select the owner’s equity account. Capitalize or expense it according to the business’s accounting policy. Use **Owner property contribution** for a computer the owner already owned and is transferring to the business. For an expense the business will reimburse, use **Transactions → Record Owner-Paid Expense** and select **Owner will be reimbursed**.
- For **Previously owned property**, include the item’s net book value in the account opening balance. Enter its original acquisition date, then its gross book cost and accumulated depreciation as of opening. ASterling allocates part of the opening balance without posting a payment. Leave unknown historical cost and tax details blank.
- For a purchase already posted, choose **Transactions → Assets → Record as Asset**. The asset uses the ledger entry’s date. If the receipt covers multiple items, split the payment first and send capitalized lines to the appropriate asset accounts. Choose a line before entering the asset details, or use **Link Multiple Assets** to name several lines at once. Leave unrelated lines blank. A partially linked line stays in business review until it is fully allocated or the category has a reporting role.

Open **Asset Register** above the totals in the sidebar, from the toolbar, or from **Accounts → Assets → Asset Register**. To see one account’s items, select a tangible asset account and choose **View Tracked Assets**. Use **Account Transactions** to return to its ledger or **All Assets** to see the full register.

Details such as the model and location appear below the asset’s name. Click the arrow or double-click the row to see its dated history. With the expanded item selected, use **Asset Actions** to edit details, preview depreciation, or correct and dispose of the item. Use **Show in Ledger** on a linked event to open its transaction. From a transaction, use **Transactions → Assets → View Related Assets** to see its items. Choose **All Assets** to leave that view.

Use **Filter and Sort** to search, choose an **As of** date, or narrow by treatment, classification, or status. The register shows the account an item belonged to on that date. Fully depreciated and disposed items remain available. **Reset Filters** clears the filters and keeps the account or related assets you opened.

Expand an asset and choose **Record Activity** to see its available actions. Repairs leave book value unchanged. Use **Transactions → Assets → Link Activity to Existing Asset** for a posted payment or refund, and choose the matching line if the form offers allocations. You can add a repair or note dated before disposal when the asset has earlier history.

If deleting a transaction opens **Linked Asset Activity**, choose **View Linked Assets** to find the records to correct. For a mistaken acquisition with no later activity, choose **Remove Asset** from the dialog or from **Asset Actions**. Ledger entries and attachments stay by default. If the entries belong solely to the acquisition, you can choose to delete them too, including both sides of a transfer. Shared entries and their attachments stay.

For later activity, use **Correct Latest Event**. You can keep the ledger entry for a repair or improvement. Linked depreciation, impairment, transfers, capitalized refunds, and disposals require removing the posting too. Reconciled entries, locked periods, and linked trade-ins can limit corrections.

## Depreciate or dispose of tracked property

In **Book and Tax Details**, set **Placed in service** to the day the item is ready to use. If you buy a computer on Monday and it arrives ready to use on Thursday, use Monday for the purchase and Thursday for **Placed in service**.

For capitalized items, choose no depreciation, manual entries, or a monthly or annual straight-line schedule. A schedule needs a service date and useful life in months. It prorates by calendar days and stops at residual value. An improvement uses the remaining life, so review the useful life when making improvements near or after the scheduled end date.

Open **Depreciation Schedule** to preview amounts due. Choose **Post Through Date** to review the date and confirm posting. If later financial activity prevents posting for the preview date, the schedule shows the earliest date you can use. Policy edits affect future calculations and leave posted entries intact.

Use **Dispose of Asset** for the whole item. Enter gross proceeds and selling fees separately. If the net deposit is already posted, use **Transactions → Assets → Link Disposal Proceeds**. A scheduled asset receives depreciation through the disposal date. For example, an item with $300 book value and $450 net proceeds has a $150 book gain. A trade-in applies the allowance to the replacement and records any additional funding. A draw, loss, donation, or scrapping removes the remaining book value.

Under **Reports → Asset Reports**, choose a report for the detail you need.

- **Asset Register Report** lists items and their book values as of a date.
- **Fixed Asset Rollforward** explains changes in book values over a period, including ledger balances that haven’t been assigned to individual items.
- **Asset Rollforward by Account** summarizes posted activity by ledger account in business books.
- **Tax Asset Schedule** shows the latest tax details you entered for the items in the report. The **As of** date controls which items and disposals appear. Blank amounts are unknown.

## Record account-level asset activity

Use this workflow for intangible property and activity outside the individual register. For a tracked item, open it in the Asset Register first. An account-level sale with a blank book value can remove the entire account balance.

In personal books, use **Add Existing Asset** or **Remove Asset** under Record Asset Activity to record property entering or leaving your books without a payment. The General Journal offsets those entries against Personal Equity.

Choose **Transactions → Assets → Record Asset Activity** to buy, sell, write off, depreciate, amortize, contribute, or withdraw an asset. A purchase links the asset to the payment account. For a sale, enter the proceeds and the book value sold. Leave the book value blank to remove the entire posted balance. Any difference between the proceeds and the book value appears as a non-operating gain or loss in business Profit & Loss. A write-off or noncash draw can also remove a specified portion of the balance. Enter depreciation and amortization as manual reductions. These count as operating expenses in business Profit & Loss.

In business books, choose **Transactions → Record Owner Contribution**. **Capitalize as an asset** adds the value to the chosen account and shows it under **Non-Cash Contributions** in Owner Equity. **Contribute individually tracked property** also creates an Asset Register record for a tangible item. **Record as an expense** posts the value to an expense category and shows it under **Owner-Funded Expenses**. A noncash draw reduces the asset and appears under **Non-Cash Owner Draws**.

Keep the contribution value or purchase price distinct from any optional original acquisition cost, fair market value, or tax basis. Attach documentation to the asset entry. Select either side of a recorded purchase or sale, or select another asset entry, and choose **Transactions → Assets → Asset Transaction Details** to see the book value and edit the supplementary amounts. To correct the amount on a recorded asset transaction, delete it and record it again.

Business Cash Flow shows payments from cash accounts for recorded purchases and proceeds from recorded sales. Ordinary cash transfers involving an asset account appear under Asset Account Transfers. Purchases made on a card affect cash when the card is paid. Contributions, draws of property, depreciation, amortization, and write-offs leave cash unchanged. A change to an earlier entry that would leave too little book value for a later reduction requires correcting that reduction or its supporting entries first.

## Back up and restore

Your books and receipts are stored in the database. The suggested location is `~/.asterling/finance.db`. ASterling reopens the last database you used by default. Choose **File → Startup Database** to always open a specific file. To open another database, choose **File → Open** and select a recent book or choose **Other** to browse. Use **File → Save As** to copy the open database and switch to the copy.

Use **File → Database Maintenance → Back Up Database** to save a copy somewhere else. ASterling creates or refreshes the day's backup when you open or close a book and keeps up to 14 daily copies in a backups folder beside each database. To recover your books, open the database you want to replace and choose **Restore Database** in the same submenu. ASterling verifies the backup and saves a safety copy of the open database before replacing it.

When an older book needs an upgrade, ASterling saves a dated `before-upgrade` backup next to the database. Use a copy of that backup if you need to return to the older version. If your original database won’t open, make a separate copy of a backup and open the copy with **File → Open**.

Use **File → Database Maintenance → Check & Repair Database** if you suspect a problem. It creates a safety backup before applying supported repairs. Use Undo Last Ordinary Change to reverse the latest ordinary edit in the current session. Imports and reconciliations have separate undo commands.

Application logs are stored separately. Use Manage → Log Retention to set how long they are kept, or Clear Generated Local Data to remove logs and other generated files.

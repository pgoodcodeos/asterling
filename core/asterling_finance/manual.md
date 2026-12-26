# ASterling Finance User Guide

## Accounts and the ledger

Choose **New Database** or **Open Existing Database** on first launch. Then choose **New Account** in the sidebar. To start with a statement, select **Import opening history**. ASterling can calculate the opening balance if the statement includes an ending balance.

Personal books start with everyday categories such as Groceries, Housing, Salary, and Utilities. Use **Manage → Categories & Labels** to add your own, rename a category, or delete one you don’t use.

For a credit card, enter what you owe as a negative balance. A credit on the card is positive. For a loan, enter the amount owed. If the account starts partway through your books, set the opening date on or before the first transaction. The balance takes effect at the start of that day. Leave the date blank if the balance predates all activity. Opening balances offset Opening Balance Equity. For new funding, start at zero and record a dated contribution or transfer.

Expand **Accounts** or **Assets** and select an account. The ledger shows up to 250 recent entries. Choose **Older Transactions** to go back. Pending entries count toward the balance.

- **Add a transaction.** Jump to the entry row with **Ctrl+Shift+N** on Windows or Linux, or **Shift-Command-N** on macOS. Fill in the row and choose **Add** or press Enter (Return on macOS). On macOS and Linux, **Transactions → New Transaction** opens the full form.
- **Edit a transaction.** Double-click the row. Choose **Save** or press Enter (Return on macOS). Choose **Cancel** or press Escape to discard changes. If you click away with unsaved changes, you can save, discard, or keep editing.
- **Delete a transaction.** Select one or more rows and press **Delete** while the ledger has focus. **Forward Delete** also works on macOS. Review the confirmation and choose **Delete** or **Cancel**. You’ll see a warning if other accounts are affected. In a text field, Delete edits the text.
- **Void a transaction.** To leave an entry visible but remove its effect on the balance, choose **Transactions → Void Selected**.

Right-click a saved row for more actions. On Windows and Linux, **Shift+F10** or the Menu key opens the same menu. To change several entries at once, select the rows and choose **Transactions → Edit Selected Transactions**.

**Find a transaction.** Type at least three characters in the ledger filter to search the account’s full history. Try `payee:grocer`, `category:food`, `label:travel`, or `memo:parking`. Use **Transactions → Search All Transactions** to search across accounts or filter by date, amount, or status.

**Archive an account.** Right-click the account and choose **Archive Account** to keep its history and remove it from active totals. To bring it back, choose **Accounts → Restore Archived Account**.

## Import a statement

1. Choose File → Import File and open a QFX, OFX, QBO, or CSV statement. Use one account per CSV file.
2. Choose the account and check the dates, duplicates, and projected balance. If asked, confirm the account against your statement. Only add a balance adjustment if you’ve checked the difference.
3. Review categories and labels. Choose **Continue**, check any suggested payee matches, then choose **Import**.

In the preview, a category change carries over to later rows for the same payee and payment direction. For example, changing a coffee shop purchase updates later purchases there and leaves refunds alone. Labels stay on the row you edit.

Leave **Apply categories and labels to similar entries** off if you only want to change this import. Turning it on can also change categories and add labels to matching transactions across accounts.

After importing, choose **Review Transfers** if offered. Select the other account for each transfer or skip it if you’re unsure. Use **Manage → Review Possible Duplicates** to merge a pair or mark the entries as separate. **File → Undo Last Import** removes the latest import for the selected account.

For recurring entries, choose **Manage → Add Transaction Rule**. Match part of a payee’s name to rename it, set a category, or add or remove labels.

**CSV columns**

Use **Date** and either **Payee** or **Description**. Enter US dollar amounts in a signed **Amount** column (negative for withdrawals, positive for deposits) or separate **Debit** and **Credit** columns with one amount per row. Optional columns include **Category**, **Labels**, **Memo**, **Account Number**, and **Account Last Four**.

For `03/04/2026`, choose **Month first** for March 4 or **Day first** for April 3. Dates like `2026-04-03` always mean April 3.

## Transfers, splits, and receipts

For a credit card payment or another transfer between accounts you track, choose **Accounts → Transfer Between Accounts**. ASterling creates a linked entry in each account. If the links look wrong, **Manage → Verify Transfer Links** makes a safety backup, repairs links where possible, and reports uncertain matches.

For a payment that covers several expenses or accounts, select the saved entry and choose **Transactions → Split Transaction**. Use **Edit Split** or **Edit Original Split** when a split already exists. Enter signed amounts that add up to the original entry. A $2,500 mortgage withdrawal could use these allocations.

- Enter -700 for the mortgage account to reduce the amount owed.
- Enter -1500 for the interest expense category.
- Enter -300 for the escrow account if you track it separately, or assign it to a category.

In business books, use **Month-End Review** to find older payments categorized as Loan Principal. Edit each payment and choose its loan. The loan balance changes only when you link the payment.

When you reconcile your checking account, check off the original payment. To change principal or escrow, open the original split from the linked entry. Undo any affected reconciliations before changing account amounts or destinations, or deleting the payment.

Use **Transactions → Mark Selected Transactions** to mark saved entries as cleared, reviewed, pending, posted, or tax-related. Use **Transactions → Attachments → Add Attachment** to attach a receipt, or **Save Attachment As** to export a copy. The ledger’s **More Actions** menu also offers shortcuts for splits, status changes, attachments, and linked assets.

## Reconcile an account

1. Select the account and choose **Transactions → Reconcile Current Account**.
2. Enter the statement date and ending balance, then choose **Review**.
3. Check each entry against the statement. Cleared entries are already selected. Use **Select All** if every entry belongs or **Clear Selection** to start over.
4. When the difference is zero, choose **Reconcile**.

To reopen the account’s most recent statement, choose **Transactions → Undo Last Reconciliation**.

## Monthly budgets

1. Choose **Manage → Monthly Budget** and enter the month as `YYYY-MM`.
2. Choose **Add or edit a limit**, select a category, then choose **Continue**. If you need a new category, create it under **Manage → Categories & Labels** first.
3. Enter the amount and choose **Save Limit**.

Limits don’t roll over. **Copy previous month** fills only the missing limits. A $0 limit still counts as a limit. Choose **Remove a limit** to leave a category unbudgeted. Renaming a category keeps its limits. Merging categories combines their limits.

Open **Reports → Budget vs. Actual** to see what’s left. If you budget $500 for food and spend $125, you have $375 left for food. Spending in unbudgeted categories still reduces the overall amount remaining.

Spending includes pending payments and split expenses across active accounts. It excludes voided entries, transfers, and asset activity. Refunds and credits don’t reduce reported spending.

## Owner equity and prepaid expenses

In business books, expand **Accounts** in the sidebar and select **Owner Capital** under **Equity**. To track another owner separately, choose **New Account** and select **Equity**.

- **Record Contribution** lets you enter cash, property, or an expense the owner covered.
- Use **Equity Actions** to record a cash draw, move capital between owners, or export the register to CSV. **Reclassify Equity** moves capital without changing cash or profit.
- Choose **Older Entries** to go back. Double-click an entry or select it and press Enter (Return on macOS) to open it. You can edit or delete a reclassification from either register or the General Journal.

Transactions in an Owner Equity category go to Owner Capital by default. To change one, select the posted transaction and choose **Transactions → Assign Equity Account**. For a deposit from two partners, split the deposit and choose an equity account on each line. Each line keeps its own destination.

**Reports → Owner Equity** shows contributions, draws, and expenses owners covered. Choose **Transaction Detail** to see the entries behind the totals. **Financial Position** shows each owner’s capital balance.

**When you pay a business expense yourself**

1. Choose **Transactions → Record Owner-Paid Expense**. Attach the receipt and select **Owner will be reimbursed** if the business owes you the money.
2. For a cost such as a year of insurance, select **Spread over a prepaid term**. Enter the coverage start date and number of months. ASterling calculates each month’s share by days covered.
3. Choose **Transactions → Post Prepaid Expenses** to review and post amounts due through a date. The rest stays in the prepaid asset account.

**Month-End Review** and the period lock dialog show amounts still due. To correct the original purchase, use **Transactions → Reverse Journal Adjustment**. This also reverses posted allocations and cancels the remaining ones.

## Reports and small-business books

Open **Reports** to review balances, spending, and cash flow. Double-click a linked transaction in a report or search result to open it in the ledger. To save a report, choose **Export** and give the file a `.pdf`, `.html`, or `.csv` extension.

Use **File → Export** for account data. Export all non-equity accounts to CSV or the current account to CSV or QFX. For an equity register, choose **Export Current Account to CSV** to save posted entries and running balances for a date range.

To start separate business books, choose **File → New Database** and select **Set up business bookkeeping**. For an open database, choose **Manage → Business Setup**. Use **Manage → Business Category Roles** to tell ASterling how to count categories in profit and loss. Run **Reports → Month-End Review** to find entries that need attention.

**Which profit figure should I use?**

- **Business Profit & Loss** counts posted invoices and bills on their issue dates and includes manual adjustments. **Monthly Profit & Loss** uses the same accrual basis and lets you compare periods.
- **Cash-Basis Profit & Loss** counts payments and advances when applied. Partial payments are divided proportionally across outstanding lines and sales tax. Sales tax payable and capitalized purchases stay out of profit. The report includes prepaid allocations, card purchases, owner-paid expenses, marketplace activity, depreciation, amortization, and disposals. It includes other adjustments offset entirely by cash, bank, or card entries. Review other manual accruals separately.
- **Monthly Income and Spending (Register Activity)** can include pending entries and owner funding. Use the business reports to measure profit.

If a result says **provisional**, open **Transaction Detail** to see what needs review. Unassigned categories, system adjustments, Tax Review, and unresolved activity stay out of profit. Other income and expenses, asset gains, losses, and write-offs affect net profit after operating profit.

**Check balances and activity**

- **General Journal** shows debits and credits in personal and business books. Lines with the same Entry ID belong together. Transfers posted on different dates use Transfers in Transit until both sides post. Select **Include undated opening balances** to see those entries.
- **Financial Position** shows posted assets, liabilities, and equity on a date. Use asset details to check cost, depreciation, impairment, and balances still unassigned to items.
- **Business Cash Flow** explains changes in checking, savings, and cash. Transfers between cash accounts cancel when both sides post in the period. Sale proceeds are net of fees. Dated opening balances and adjustments appear after Net Cash Movement.
- **Marketplace Settlement** compares sales, refunds, fees, and payouts with the clearing balance. Set up a marketplace under **Manage → Add Marketplace Clearing Account**.
- **Year-End Tax Review** shows category totals, receipt counts, and review reasons. Flag entries with **Transactions → Mark Selected Transactions → Tax-related**. This keeps their classification intact. Flagged transfers appear separately.

## Customers, vendors and statements

Use **Manage → Customers** or **Manage → Vendors** to save billing addresses, payment terms in days, default categories and receivable or payable accounts. Existing posted documents supply names when upgrading a book. Use distinct names for different parties. The same name can have separate customer and vendor records.

Double-click a party to create a document with its defaults or choose **Statement**. Select the date to see open amounts less unapplied payments. Choose **Activity** for payment history or **Export statement** for a printable HTML file.

## Invoices, bills and sales tax

- Under **Transactions → Invoices and Bills**, choose **New Invoice** or **New Bill** to post a single category immediately. Select an Accounts Receivable or Accounts Payable register. Use Income for a sale and Operating Expense for a vendor charge. Enter only customer-facing text in the invoice description. The private memo and category stay off the printed invoice. Each invoice number must be unique. Bill numbers are unique per vendor.
- For multiple lines or a draft, choose **Itemized Invoice** or **Itemized Bill** in the same submenu. Select the party, check the due date and create a draft. Enter each description, quantity, unit rate and discount amount. Bill lines can also post to tangible or intangible assets or a Current Asset such as prepaid insurance. Resume drafts under **Document Drafts**. Review the totals and choose **Post** to update the books.
- Create a **Sales Tax Payable** account for tax collected. In **Manage → Sales Tax Tables**, save a rate and liability account. Select a table on each taxable invoice line. The rate applies after the discount. A single-category invoice instead takes the tax included in the total. For a $106 invoice with $6 tax, ASterling posts $100 revenue and $6 payable. Transfer remittances from checking to the liability account.
- In **Transactions → Invoices and Bills**, choose **Invoices and Receivables** or **Bills and Payables** to view posted documents. Choose **As of** for historical balances or **Aging Report** for open documents grouped by days past due. Double-click a document for its history and open amount after all postings, including future dates. **Print Invoice** saves a printable HTML file with the total and balance due.

## Payments, advances and corrections

Use **Payments and Advances** for invoices and bills. For other prepayments or obligations, choose **Current Asset** or **Current Liability**. Enter amounts owed on current liabilities as negative opening balances.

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

Your books and receipts are stored in the database. The suggested location is `%USERPROFILE%\.asterling\finance.db` on Windows or `~/.asterling/finance.db` on macOS and Linux. ASterling reopens the last database you used by default. Choose **File → Startup Database** to always open a specific file. To open another database, choose **File → Open** and select a recent book or choose **Other** to browse. Use **File → Save As** to copy the open database and switch to the copy.

Use **File → Database Maintenance → Back Up Database** to save a copy somewhere else. ASterling creates or refreshes the day's backup when you open or close a book and keeps up to 14 daily copies in a backups folder beside each database. To recover your books, open the database you want to replace and choose **Restore Database** in the same submenu. ASterling verifies the backup and saves a safety copy of the open database before replacing it.

When an older book needs an upgrade, ASterling saves a dated `before-upgrade` backup next to the database. Use a copy of that backup if you need to return to the older version. If your original database won’t open, make a separate copy of a backup and open the copy with **File → Open**.

Use **File → Database Maintenance → Check & Repair Database** if you suspect a problem. It creates a safety backup before applying supported repairs. To undo your last ordinary edit in this session, choose **Undo Last Ordinary Change** under **Edit** on macOS or **File** on Windows and Linux. Imports and reconciliations have separate undo commands.

Application logs are stored separately. Use Manage → Log Retention to set how long they are kept, or Clear Generated Local Data to remove logs and other generated files.

## Windows setup and updates

ASterling Finance officially supports Windows x64, macOS, and Linux. Both Windows downloads include Python. Windows may show an unknown publisher warning because the installer and app are unsigned.

**EXE installer (recommended)**

1. Go to https://github.com/pgoodcodeos/asterling/releases and download the file ending in `-windows-x86_64-setup.exe` and `SHA256SUMS-windows.txt` from the same release.
2. Open PowerShell in your download folder and run `Get-FileHash .\*-windows-x86_64-setup.exe | Format-List`. Compare the hash with the one beside the installer’s filename in the checksum file. Uppercase and lowercase letters are equivalent. If the hashes differ, stop and download the files again.
3. Double-click the installer and follow the prompts. You don’t need administrator rights. Open **ASterling Finance** from the Start menu or the optional desktop shortcut.

To update, close ASterling and run the new installer. To uninstall, find **ASterling Finance** under **Settings → Apps** and choose **Uninstall**.

**Portable ZIP**

1. Download the file ending in `-windows-x86_64.zip` and `SHA256SUMS-windows.txt` from the same release.
2. Check the ZIP as described above, using `Get-FileHash .\*-windows-x86_64.zip | Format-List`.
3. Right-click the ZIP and choose **Extract All**. Open the extracted **ASterling Finance** folder and double-click **ASterling Finance.exe**. Keep the `_internal` folder beside it.

To update, close ASterling and extract the new ZIP into a fresh folder.

**First launch**

Choose **New Database** to start a book or **Open Existing Database** to open one you already have. Save your books on a local drive outside the application folder.

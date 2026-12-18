# ASterling Finance

ASterling Finance is a desktop ledger for personal and small-business bookkeeping. Import statements, reconcile accounts, and run reports. Your books and receipts stay on your computer.

![ASterling Finance on macOS showing accounts grouped by type, net worth, and a sample checking ledger with memos, transaction status, and a receipt count](assets/asterling-macos-ledger.png)

## Features

- Track bank accounts, credit cards, loans, and cash. Record transfers and split payments across categories and accounts.
- Find transactions across accounts, categorize and label them, and attach receipts. Use transaction rules to classify entries as you add or import them.
- Preview statement imports, check for duplicates, and reconcile accounts against statement balances.
- Review cash flow, spending, and net worth. Export reports as PDF, HTML, or CSV.
- Set monthly category budgets in personal or business books and compare actual spending with each limit.
- Keep separate business books with accrual and cash-basis profit and loss, financial position, cash flow, owner equity and marketplace settlement reports.
- Manage customers and vendors, draft itemized invoices and bills, calculate sales tax by line, and print invoices and statements.
- Allocate payments across documents, track advances, reverse returned payments, issue credits and refunds, and review overdue balances.
- Review the trial balance and general ledger, post adjusting entries, lock accounting periods and export an accountant package.
- Track equipment and other property in the Asset Register. Link purchases to ledger entries, post book depreciation, and record sales or trade-ins. [Track individual property](core/asterling_finance/manual.md#track-individual-property)
- Back up and restore your local books and receipts together.

## Supported import formats

- **QFX (`.qfx`)** for Quicken bank downloads.
- **OFX (`.ofx`)** for Open Financial Exchange statements.
- **QBO (`.qbo`)** for QuickBooks bank downloads.
- **CSV (`.csv`)** for spreadsheet exports, with one account per file.

Choose **File → Import File** to preview a statement before saving it. Statement amounts are in US dollars. See the [user guide](core/asterling_finance/manual.md) for CSV columns and date formats.

## Install

Download the package and matching SHA-256 checksum from [GitHub Releases](../../releases).

### macOS 15 or later

1. Choose the `arm64` DMG for Apple silicon, or the `x86_64` DMG for Intel if it’s listed in the release.
2. Put the DMG and its checksum file in the same folder. Open Terminal in that folder and run `shasum -a 256 --check SHA256SUMS-macos-arm64.txt` for Apple silicon or `shasum -a 256 --check SHA256SUMS-macos-x86_64.txt` for Intel. Continue when the DMG is marked `OK`.
3. Open the DMG, drag **ASterling Finance** into **Applications**, and launch it from there. You can then eject the disk image.

The macOS builds are ad hoc signed and lack Apple notarization. If macOS warns that it can’t verify the developer, confirm you downloaded the DMG from this release and that its checksum passed. After trying to open the app, go to **System Settings → Privacy & Security → Open Anyway** if that option appears. [Apple’s first-launch instructions](https://support.apple.com/en-us/102445)

### Linux

On Debian 12 or later, Ubuntu 24.04 or later, and compatible distributions, use the same `.deb` on x86-64 and ARM64. Put the `.deb` and `SHA256SUMS-linux.txt` in the same folder and run this command there.

```sh
sha256sum --check --ignore-missing SHA256SUMS-linux.txt
```

Once the check reports `OK` for the `.deb`, install it using the filename you downloaded.

```sh
sudo apt install ./asterling-finance_0.3.0_all.deb
```

Launch **ASterling Finance** from your application menu. If you use the source archive, check that it is marked `OK` by the same checksum command before extracting it. See the [source installation instructions](CONTRIBUTING.md#install-linux-from-source).

## Get started

1. **Create or open a database.** On first launch, choose **New Database** and pick a location, or choose **Open Existing Database**. For business books, select **Set up business bookkeeping** when creating the file or use **Manage → Business Setup** later.
2. **Add an account.** Choose **New Account** in the sidebar or **Accounts → New Account**.
3. **Add or import transactions.** Enter them in the ledger, or choose **File → Import File** for a [supported statement](#supported-import-formats). Check the destination account, dates, and duplicates in the preview.
4. **Reconcile your statement.** Select the account and choose **Transactions → Reconcile Current Account**. Enter the statement date and ending balance, choose **Review**, and check the entries that appear on the statement. Choose **Reconcile** when the difference is zero.
5. **Review your finances.** Open **Reports** to see balances, spending, and cash flow. Export reports as PDF, HTML, or CSV.

## Your data and backups

Current builds upgrade books from schema versions 1–3 to schema 4. Before upgrading, ASterling saves a dated `before-upgrade` backup next to the database. Use a copy of that backup if you need to reopen the book in the older version. Purchases already in your ledger can be linked to individual items in the Asset Register after the upgrade.

A new database stores transactions and receipts at the location you choose. ASterling suggests `~/.asterling/finance.db` and reopens the last database you used by default. To always open a specific file, choose **File → Startup Database**.

ASterling creates or refreshes the day’s backup when you open or close a book and keeps up to 14 daily copies in a `backups` folder beside each database. Use **File → Database Maintenance → Back Up Database** to save a copy somewhere else. To replace the open book from a backup, choose **Restore Database** in the same submenu.

For step-by-step help, open **Help → Usage Manual** in the app or read the [user guide](core/asterling_finance/manual.md).

## Contributing

See [Contributing](CONTRIBUTING.md) for source builds, tests, and release packaging.

## License

[Apache License 2.0](LICENSE)

Provided “as is,” without warranties or conditions of any kind. See [LICENSE](LICENSE) for the full terms.

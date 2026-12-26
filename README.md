# ASterling Finance

ASterling Finance is a desktop ledger for personal and small-business bookkeeping. Import statements, reconcile accounts, and run reports. Your books and receipts stay on your computer.

ASterling officially supports [Windows x64](#windows-x64), [macOS](#macos-15-or-later), and [Linux](#linux).

![ASterling Finance on macOS showing a sample checking ledger with receipt counts, a pending purchase, and account balances beside the Asset Register button](assets/asterling-macos-ledger.png)

## Features

- Track bank accounts, cards, loans, and cash. Split payments, link transfers, and attach receipts.
- Preview imports, check duplicates, and use payee rules to categorize transactions.
- Set monthly budgets, compare spending with your limits, and review cash flow and net worth.
- [Track equipment and property](core/asterling_finance/manual.md#track-individual-property) from purchase through depreciation and sale.
- Manage invoices, bills, sales tax, payments, refunds, and overdue balances.
- [Track owner contributions and prepaid expenses](core/asterling_finance/manual.md#owner-equity-and-prepaid-expenses) in business books.
- Review cash-basis and accrual reports, post adjustments, lock periods, and export an accountant package.

## Supported import formats

- **QFX (`.qfx`)** for Quicken bank downloads.
- **OFX (`.ofx`)** for Open Financial Exchange statements.
- **QBO (`.qbo`)** for QuickBooks bank downloads.
- **CSV (`.csv`)** for spreadsheet exports, with one account per file.

Choose **File → Import File** to preview a statement before saving it. Statement amounts are in US dollars. See the [import guide](core/asterling_finance/manual.md#import-a-statement) for CSV columns and date formats.

## Install

Download the package and matching SHA-256 checksum from [GitHub Releases](../../releases).

### Windows x64

Both Windows downloads include Python. Windows may show an unknown publisher warning because the installer and app are unsigned.

**EXE installer (recommended)**

1. Download the file ending in `-windows-x86_64-setup.exe` and `SHA256SUMS-windows.txt` from the same release. Save them in the same folder.
2. Open PowerShell in that folder and run the commands below. Continue only if the result is `True`.

   ```powershell
   $line = Get-Content .\SHA256SUMS-windows.txt | Where-Object { $_.EndsWith('-setup.exe') }
   $hash, $file = $line -split '  ', 2
   (Get-FileHash -Algorithm SHA256 -LiteralPath $file).Hash -eq $hash
   ```

3. Double-click the installer and follow the prompts. You can add a desktop shortcut during setup. Open **ASterling Finance** from the Start menu.

Setup installs for your Windows account without administrator rights. To update, close ASterling and run the new installer. To uninstall, find **ASterling Finance** under **Settings → Apps** and choose **Uninstall**.

**Portable ZIP**

1. Download the file ending in `-windows-x86_64.zip` and `SHA256SUMS-windows.txt` from the same release.
2. Run the PowerShell commands above, replacing `-setup.exe` with `.zip` in the first command. Continue only if the result is `True`.
3. Right-click the ZIP and choose **Extract All**. Open the extracted **ASterling Finance** folder and double-click **ASterling Finance.exe**. Keep the `_internal` folder beside the EXE.

To update the portable app, close it and extract the new ZIP into a fresh folder. Whichever version you use, save your books on a local drive outside the application folder.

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
sudo apt install ./asterling-finance_0.5.0_all.deb
```

Launch **ASterling Finance** from your application menu. If you use the source archive, check that it is marked `OK` by the same checksum command before extracting it. See the [source installation instructions](CONTRIBUTING.md#install-linux-from-source).

## Get started

1. **Create or open a database.** On first launch, choose **New Database** and pick a location, or choose **Open Existing Database**. For business books, select **Set up business bookkeeping** when creating the file or use **Manage → Business Setup** later.
2. **Add an account.** Choose **New Account** in the sidebar or **Accounts → New Account**.
3. **Add or import transactions.** Enter them in the ledger, or choose **File → Import File** for a [supported statement](#supported-import-formats). Check the destination account, dates, and duplicates in the preview.
4. **Reconcile your statement.** Select the account and choose **Transactions → Reconcile Current Account**. Enter the statement date and ending balance, choose **Review**, and check the entries that appear on the statement. Choose **Reconcile** when the difference is zero.
5. **Review your finances.** Open **Reports** to see balances, spending, and cash flow. Export reports as PDF, HTML, or CSV.

## Working in the ledger

- **Add** a transaction with Shift-Command-N on macOS or Ctrl+Shift+N on Windows or Linux, then fill in the row and press Enter (Return on macOS).
- **Edit** a transaction by double-clicking it. Press Escape to cancel an edit in the ledger.
- **Delete** one or more selected rows by pressing Delete while the ledger has focus. Review the confirmation before you proceed. Forward Delete also works on macOS.

## Your data and backups

Current builds upgrade books from schema versions 1–4 to schema 5. Before upgrading, ASterling saves a dated `before-upgrade` backup next to the database. Use a copy of that backup if you need to reopen the book in the older version. Purchases already in your ledger can be linked to individual items in the Asset Register after the upgrade.

A new database stores transactions and receipts at the location you choose. The suggested location is `%USERPROFILE%\.asterling\finance.db` on Windows or `~/.asterling/finance.db` on macOS and Linux. By default, ASterling reopens the last database you used. To always open a specific file, choose **File → Startup Database**.

ASterling creates or refreshes the day’s backup when you open or close a book and keeps up to 14 daily copies in a `backups` folder beside each database. Use **File → Database Maintenance → Back Up Database** to save a copy somewhere else. To replace the open book from a backup, choose **Restore Database** in the same submenu.

For step-by-step help, open **Help → Usage Manual** in the app or read the [user guide](core/asterling_finance/manual.md).

## Contributing

See [Contributing](CONTRIBUTING.md) for source builds, tests, and release packaging.

## License

[Apache License 2.0](LICENSE)

Provided “as is,” without warranties or conditions of any kind. See [LICENSE](LICENSE) for the full terms.

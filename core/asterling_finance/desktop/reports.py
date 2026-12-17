import csv
import html
import re
from dataclasses import dataclass
from datetime import date

from .. import business_reports
from ..cash_basis import CASH_BASIS_LIMITATION, CASH_BASIS_NOTE
from ..journal import OWNER_CAPITAL
from ..models import ReportRequest, ReportResult, cents_to_dollars
from ..transaction_import import csv_text
from .budgets import BUDGET_HEADERS, budget_display_rows
from .ledger import account_id
from .views import (STATUSES, choice, date_fields, dates, day, destination_path, field, form, notice, optional_amount,
    private_output, table)

REPORT_FIELDS = {"account": "Account", "date": "Date", "month": "Month", "payee": "Payee", "amount": "Amount",
    "debit": "Money out", "credit": "Money in", "category": "Category", "labels": "Labels", "memo": "Memo",
    "status": "Status", "reviewed": "Reviewed", "tax_related": "Tax-related", "running_balance": "Running Balance"}
MONETARY = {"Amount", "Debit", "Credit", "Running Balance", "Income", "Spending", "Net", "Balance",
    "Net Revenue", "Operating Expenses", business_reports.NET_PROFIT_LABEL, "Comparison Net Revenue",
    "Comparison Operating Expenses", business_reports.COMPARISON_NET_PROFIT_LABEL,
    "Opening Balance", "Gross Sales", "Refunds", "Fees & Expenses", "Payouts", "Other Activity", "Remaining Balance",
    "Balance Difference", "Open balance", "Money in", "Money out", business_reports.NON_OPERATING_LABEL,
    business_reports.COMPARISON_NON_OPERATING_LABEL,
    "Balance (debit positive)", "Book", "Statement", "Difference", "Opening Book Value", "Additions",
    "Depreciation / Amortization", "Disposals / Write-offs", "Other Change", "Closing Book Value",
    "Recorded acquisition costs to date", "Depreciation / amortization to date", "Last entered tax basis",
    "Acquisition Cost", "Adjusted Cost", "Accumulated Depreciation", "Impairment", "Book Value",
    "Book Value Removed", "Gross Proceeds", "Selling Costs", "Book Gain or Loss", "Depreciation",
    "Tax Basis", "Recorded Tax Depreciation", "Disposals", "Unassigned Movement",
    "Limit", "Spent", "Remaining"}
CHART_TYPES = ("line", "bar", "pie")
PROFIT_TREND_LINE_STYLES = {
    business_reports.NET_PROFIT_LABEL: ("#303946", "-"),
    business_reports.COMPARISON_NET_PROFIT_LABEL: ("#677586", "--"),
}
PROFIT_MODES = {"profit", "cash_profit"}
BUSINESS_SUMMARY_MODES = PROFIT_MODES | {"owner_equity", "month_end"}


@dataclass(frozen=True)
class ReportOutput:
    title: str
    result: ReportResult
    detail: str
    datasets: dict[str, list[tuple[str, int]]] | None
    chart: str
    chart_options: tuple[str, ...]
    csv_period: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class BusinessReport:
    business: str
    title: str
    detail_title: str
    period: str
    summary: ReportResult
    detail: ReportResult
    show_totals: bool
    csv_period: tuple[tuple[str, str], ...] = ()


def action_run(session, values, context):
    service = session.service
    mode = context["mode"]
    if mode == "budget":
        return _run_budget_report(session, values)

    if mode in business_reports.REPORT_TITLES:
        with session.database.connection.read_snapshot():
            return run_book_report(session, values, context)

    business = service.business.require_configured() if mode in BUSINESS_SUMMARY_MODES else ""
    current = context.get("account")
    scoped = mode in {"balance", "breakdown"} and not context.get("all", False)
    titles = {"balance": "Balance History" if scoped else "Net Worth History", "profit": "Profit & Loss",
        "cash_profit": "Cash-Basis Profit & Loss",
        "owner_equity": "Owner Equity", "month_end": "Month-End Review", "cash": "Monthly Income and Spending",
        "trend": "Category Spending Trends", "custom": "Custom Report"}
    dimension = context.get("dimension", "category")
    income = context.get("income", False)
    title = titles.get(mode, f"{'Income' if income else 'Spending'} by {dimension.title()}")
    if mode == "balance":
        data = service.balance_history([account_id(context)] if scoped else service.active_account_ids())
        return display(session, title, ReportResult(("Date", "Balance"), money_rows(data, 1), 0, 0, 0, 0, tuple(data)),
            chart="line", summary=False)

    if not values:
        if mode == "custom":
            accounts = service.list_accounts(True)
            fields = [
                field("title", "Report title", "Custom Transaction Report"),
                field("accounts", "Accounts (empty includes all)", [str(current)] if current else [], kind="checks",
                    options=[choice(a.id, a.name) for a in accounts]),
                field("fields", "Columns", ["date", "account", "payee", "category", "amount"], kind="checks",
                    options=[choice(key, name) for key, name in REPORT_FIELDS.items()]),
                field("start", "From (YYYY-MM-DD)", str(date.today().replace(month=1, day=1))),
                field("end", "Through (YYYY-MM-DD)", str(date.today())),
                field("query", "Text filter"),
                field("status", "Status", "All", kind="choice", options=STATUSES),
                field("category", "Category", kind="suggest", options=service.list_categories()),
                field("label", "Label", kind="suggest", options=service.list_labels()),
                field("minimum", "Minimum signed amount"),
                field("maximum", "Maximum signed amount"),
                field("direction", "Direction", "all", kind="choice", options=("all", "income", "spending")),
                field("transfers", "Include transfers", False, kind="toggle"),
                field("group", "Group chart by", "", kind="choice",
                    options=[choice("", "None"), "month", "account", "category", "payee", "label", "status"]),
                field("metric", "Chart metric", "spending", kind="choice",
                    options=("spending", "income", "net", "count")),
                field("chart", "Chart type", "bar", kind="choice", options=CHART_TYPES),
            ]
        else:
            today = date.today()
            start = today.replace(day=1) if mode == "month_end" else today.replace(month=1, day=1)
            fields = date_fields(start, today)
            if mode == "breakdown":
                fields.append(field("use_dates", "Limit to this date range", False, kind="toggle"))

        form_detail = {
            "profit": "Accrual basis. Invoices and bills appear on their issue dates.",
            "cash_profit": f"{CASH_BASIS_NOTE} {CASH_BASIS_LIMITATION}",
        }.get(mode, "")
        return form(title, "reports.run", fields, context=context, button="Run Report", detail=form_detail)

    if mode == "custom":
        request = ReportRequest(tuple(values["fields"]), tuple(map(int, values["accounts"])),
            day(values["start"]) if values["start"] else None, day(values["end"]) if values["end"] else None,
            values["query"], values["status"], optional_amount(values["minimum"]), optional_amount(values["maximum"]),
            values["category"] or None, values["label"] or None, values["direction"], values["transfers"],
            values["group"] or None, values["metric"])
        return display(session, values["title"].strip() or title, service.build_report(request), chart=values["chart"])

    start, end = dates(values) if mode != "breakdown" or values.get("use_dates") else (None, None)
    period = f"{start} to {end}" if start else "All dates"
    if mode in PROFIT_MODES or mode == "owner_equity":
        is_profit = mode in PROFIT_MODES
        csv_period = (("Business", business), ("From", str(start)), ("Through", str(end)))
        if is_profit:
            if mode == "cash_profit":
                result = service.business.cash_basis_profit_and_loss(start, end)
                basis, detail_title = "Cash basis", "Cash-Basis Transaction Detail"
            else:
                result = service.business.profit_and_loss(start, end)
                basis, detail_title = "Accrual basis", "Transaction Detail"
            summary, detail = result.summary, result.detail
            period += f" · {basis}"
            csv_period += (("Basis", basis),)
        else:
            capital = service.business.owner_capital_report(start, end)
            summary, detail = capital.summary, capital.detail
            capital_label = "Total Owner Capital" if len(service.business.equity_accounts()) > 1 else OWNER_CAPITAL.name
            period += (
                f" · Opening {capital_label} {cents_to_dollars(capital.opening)}"
                f" · Closing {capital_label} {cents_to_dollars(capital.closing)}"
            )
            detail_title = "Owner Equity Detail"

        if is_profit:
            headline = (
                f"Net revenue {cents_to_dollars(summary.income)} · "
                f"Operating expenses {cents_to_dollars(summary.spending)} · "
                f"Net profit / loss {cents_to_dollars(summary.net)}"
            )
            period += f" · {headline}"
            if mode == "cash_profit":
                period += f" · {CASH_BASIS_NOTE} {CASH_BASIS_LIMITATION}"

        report = BusinessReport(business, title, detail_title, period, summary, detail, False, csv_period)
        return display_business_report(session, report)

    if mode == "month_end":
        result = service.business.month_end_review(start, end)
        return display(session, f"{business} · {title}", result, detail=period, review=True, summary=False,
            csv_period=(("Business", business), ("From", str(start)), ("Through", str(end))))

    if mode == "breakdown":
        ids = [account_id(context)] if scoped else None
        data = service.breakdown(ids, dimension, income, start, end)
        result = ReportResult((dimension.title(), "Income" if income else "Spending"), money_rows(data, 1), 0, 0, 0, 0,
            tuple(data))
        return display(session, title, result, chart="bar", charts=("bar", "pie"), detail=period, summary=False)

    ids = service.active_account_ids()
    if mode == "cash":
        data = service.monthly_cash_flow(ids, start, end)
        incoming, outgoing = sum(row[1] for row in data), sum(row[2] for row in data)
        result = ReportResult(("Month", "Income", "Spending", "Net"),
            money_rows(((month, earned, spent, earned - spent) for month, earned, spent in data), 1), 0, incoming,
            outgoing, incoming - outgoing)
        return display(
            session,
            title,
            result,
            chart="bar",
            charts=("bar", "line"),
            detail=period,
            datasets={"Income": [(month, earned) for month, earned, _ in data],
                "Spending": [(month, spent) for month, _, spent in data]},
        )

    data = service.category_trend(ids, start, end)
    series = {}
    for month, category, spending in data:
        series.setdefault(category, []).append((month, spending))

    result = ReportResult(("Month", "Category", "Spending"), money_rows(data, 2), 0, 0, 0, 0)
    return display(session, title, result, chart="line", detail=period, datasets=series, summary=False)


def _run_budget_report(session, values):
    if not values:
        month = date.today().strftime("%Y-%m")
        return form("Budget vs. Actual", "reports.run", [field("month", "Month (YYYY-MM)", month)],
            context={"mode": "budget"}, button="Run Report")

    month = values.get("month")
    summary = session.service.budgets.summary(month)
    rows = budget_display_rows(summary)
    rows.append(("TOTAL", cents_to_dollars(summary.planned), cents_to_dollars(summary.spent),
        cents_to_dollars(summary.remaining), ""))
    result = ReportResult(BUDGET_HEADERS, tuple(rows), 0, 0, summary.spent, -summary.spent)
    detail = f"All active accounts · {month} · Unbudgeted spending {cents_to_dollars(summary.unbudgeted)}"
    chart_rows = [(item.category, item.limit) for item in summary.rows if item.limit is not None]
    spending_rows = [(item.category, item.spent) for item in summary.rows]
    datasets = {"Limit": chart_rows, "Spent": spending_rows} if summary.rows else None
    return display(session, "Budget vs. Actual", result, chart="bar" if datasets else "", detail=detail,
        summary=False, datasets=datasets, csv_period=(("Period", month),))


def run_book_report(session, values, context):
    ledger = session.service.business
    mode = context["mode"]
    business = ledger.name() if mode in business_reports.SHARED_REPORT_MODES else ledger.require_configured()
    title = business_reports.REPORT_TITLES[mode]
    qualified_title = f"{business} · {title}" if business else title
    if not values:
        today = date.today()
        if mode in {"financial_position", "trial_balance"}:
            fields = [field("end", "As of", today.isoformat(), kind="date")]
        else:
            start = today.replace(day=1) if mode == "marketplace_settlement" else today.replace(month=1, day=1)
            fields = date_fields(start, today)

        if mode == "profit_trend":
            fields.append(field("comparison", "Compare with", "previous", kind="choice", options=[
                choice("none", "None"), choice("previous", "Previous period"), choice("year", "Same period last year"),
            ]))
        elif mode == "marketplace_settlement":
            accounts = business_reports.marketplace_accounts(ledger)
            if not accounts:
                raise ValueError("Add a marketplace clearing account in Manage first.")

            fields.append(field("marketplace", "Marketplace", kind="choice",
                options=[choice("", "All marketplaces"), *(choice(key, name) for key, name in accounts)]))
        elif mode == "journal":
            fields.append(field("opening", "Include undated opening balances", False, kind="toggle"))

        return form(title, "reports.run", fields, context=context, button="Run Report")

    if mode == "financial_position":
        through = day(values["end"])
        return display(session, qualified_title, business_reports.financial_position(ledger, through), chart="bar",
            detail=f"As of {through} · Posted ledger balances", summary=False, csv_period=(("As of", str(through)),))

    if mode == "trial_balance":
        through = day(values["end"])
        return display(session, qualified_title, business_reports.trial_balance(ledger, through), detail=f"As of {through}",
            summary=False, csv_period=(("Business", business), ("As of", str(through))))

    start, end = dates(values)
    period = f"{start} to {end}"
    csv_period = (("From", str(start)), ("Through", str(end)))
    business_period = (("Business", business), ("From", str(start)), ("Through", str(end)))
    if mode == "general_ledger":
        result = business_reports.general_ledger(ledger, start, end)
        return display(session, qualified_title, result, detail=period, summary=False,
            csv_period=(("Business", business), *csv_period))

    if mode == "journal":
        result = business_reports.general_journal(ledger, start, end, include_opening=values.get("opening", False))
        return display(session, qualified_title, result, detail=period, summary=False, csv_period=csv_period,
            row_action="equity.entry")

    if mode == "profit_trend":
        comparison = values.get("comparison", "previous")
        result, datasets, comparison_period = business_reports.profit_trend(ledger, start, end, comparison)
        if comparison_period:
            period += f" · Compared with {comparison_period[0]} to {comparison_period[1]}"
            csv_period += (("Comparison From", str(comparison_period[0])),
                ("Comparison Through", str(comparison_period[1])))

        return display(session, qualified_title, result, chart="profit_trend", detail=f"{period} · Accrual basis",
            summary=False, datasets=datasets, csv_period=(*csv_period, ("Basis", "Accrual basis")))

    if mode == "business_cash":
        result = business_reports.business_cash_flow(ledger, start, end)
        return display(session, qualified_title, result, chart="waterfall",
            detail=f"{period} · Net cash movement {cents_to_dollars(result.net)} · Posted cash and bank activity",
            summary=False, csv_period=csv_period)

    if mode == "marketplace_settlement":
        account = int(values["marketplace"]) if values.get("marketplace") else None
        result = business_reports.marketplace_settlement(ledger, start, end, account)
        chart_scope = result.rows[0][0] if account is not None else "All marketplaces"
        return display(session, qualified_title, result, chart="waterfall", detail=f"{period} · {chart_scope}",
            summary=False, csv_period=csv_period)

    summary, detail = business_reports.tax_review(ledger, start, end)
    report = BusinessReport(business, title, "Tax Review Detail", period, summary, detail, False, business_period)
    return display_business_report(session, report)


def money_rows(rows, money_after):
    return tuple(
        tuple(str(value) if index < money_after else cents_to_dollars(value) for index, value in enumerate(row))
        for row in rows
    )


def display(session, title, result, *, chart="", charts=(), detail="", summary=True, review=False, datasets=None,
    business_report=None, csv_period=(), row_action=""):
    if summary:
        totals = f"Income {cents_to_dollars(result.income)} · Spending {cents_to_dollars(result.spending)}"
        detail = " · ".join(filter(None, (detail, totals, f"Net {cents_to_dollars(result.net)}")))

    warning = result.warning
    if warning:
        detail = " · ".join(filter(None, (warning, detail)))

    session.report = ReportOutput(title, result, detail, datasets, chart, charts, csv_period)
    session.business_report = business_report
    buttons = [{"title": "Export…", "action": "reports.export"}]
    if chart and (result.series or datasets):
        buttons.insert(0, {"title": "View Chart", "action": "reports.chart"})

    ids = result.row_ids
    if review:
        column = result.headers.index("Transaction ID")
        ids = [int(row[column]) if row[column].isdigit() else None for row in result.rows]
        row_action = "ledger.reveal"

    session.report_view = {"kind": "table", "title": title, "detail": detail, "buttons": buttons,
        "table": table(result.headers, result.rows, ids, row_action)}
    return session.report_view


def action_export(session, values, context):
    report = session.report
    if report is None:
        raise ValueError("Open a report first.")

    if not values:
        return form("Export Report", "reports.export", [field("path", "Destination", "Report.pdf", kind="save")],
            detail="Use a .pdf, .html, or .csv extension to choose the file format.", button="Export",
            context={"cancel_action": "reports.return"})

    destination = destination_path(values["path"], session.database.path)
    with private_output(destination) as output:
        write_report(report.title, report.result, report.detail, output, csv_period=report.csv_period)

    return notice("Report Exported", str(destination), buttons=[back_to_report()])


def write_csv(output, result: ReportResult, *, csv_period=()):
    """Use the same numeric cells and spreadsheet text escaping in reports and ZIP exports."""
    writer = csv.writer(output)
    suffix_headers = [column for column, _ in csv_period]
    suffix = [csv_text(value) for _, value in csv_period]
    if result.warning:
        suffix_headers.append("Warning")
        suffix.append(csv_text(result.warning))
    writer.writerow([*map(csv_text, result.headers), *suffix_headers])
    monetary = tuple(header in MONETARY for header in result.headers)
    for row in result.rows:
        cells = [
            value.replace("$", "").replace(",", "")
            if money and re.fullmatch(r"-?\$[\d,]+\.\d{2}", value) else csv_text(value)
            for money, value in zip(monetary, row, strict=True)
        ]
        writer.writerow(cells + suffix)


def write_report(title, result, detail, destination, *, csv_period=()):
    extension = destination.suffix.lower()
    if extension == ".csv":
        with destination.open("w", newline="", encoding="utf-8") as output:
            write_csv(output, result, csv_period=csv_period)
    elif extension == ".html":
        heading = "".join(f"<th>{html.escape(item)}</th>" for item in result.headers)
        rows = "".join(
            "<tr>" + "".join(f"<td>{html.escape(item)}</td>" for item in row) + "</tr>" for row in result.rows
        )
        destination.write_text(
            '<!doctype html><meta charset="utf-8">'
            "<style>body{font:14px system-ui;margin:2rem;color:#1d2430}table{border-collapse:collapse;width:100%}"
            "td,th{text-align:left;border-bottom:1px solid #ddd;padding:.45rem}thead{background:#eff3fa}"
            "tr:nth-child(even){background:#f7f9fc}</style>"
            f"<title>{html.escape(title)}</title><h1>{html.escape(title)}</h1><p>{html.escape(detail)}</p>"
            f"<table><thead><tr>{heading}</tr></thead><tbody>{rows}</tbody></table>",
            encoding="utf-8",
        )
    elif extension == ".pdf":
        export_pdf(title, result, detail, destination)
    else:
        raise ValueError("Use a .pdf, .html, or .csv filename.")


def export_pdf(title, result, detail, destination):
    from textwrap import wrap

    from matplotlib.backends.backend_pdf import PdfPages
    from matplotlib.figure import Figure
    from matplotlib.patches import Rectangle

    font_size = 8
    column_count = len(result.headers)
    width = max(11.7, column_count * 1.55)
    column_width = (width - 1.4) / column_count
    character_limit = max(9, int((column_width - 0.12) * 72 / font_size))
    line_height = 0.17
    page_capacity = 37
    pages = []
    current = []
    used = 0
    for index, row in enumerate(result.rows):
        columns = [
            [line for paragraph in cell.splitlines() or [""] for line in wrap(paragraph, character_limit) or [""]]
            for cell in row
        ]
        remaining = max(map(len, columns), default=1)
        offset = 0
        while remaining:
            lines = min(remaining, page_capacity - used)
            current.append((index, [column[offset : offset + lines] for column in columns], lines))
            used += lines
            offset += lines
            remaining -= lines
            if used == page_capacity:
                pages.append(current)
                current = []
                used = 0

    if current or not pages:
        pages.append(current)

    # Leave space for a second line when the summary includes a review warning.
    subtitle = "\n".join(wrap(detail, int((width - 1.4) * 12)))
    with PdfPages(destination) as pdf:
        for page_number, page in enumerate(pages, start=1):
            figure = Figure(figsize=(width, 8.3))
            figure.text(0.055, 0.935, title, fontsize=18, weight="bold", parse_math=False)
            figure.text(0.055, 0.922, subtitle, fontsize=9, va="top", parse_math=False)
            figure.text(0.945, 0.05, str(page_number), ha="right", fontsize=8)
            axes = figure.add_axes((0.7 / width, 0.62 / 8.3, (width - 1.4) / width, 6.55 / 8.3))
            axes.set(xlim=(0, width - 1.4), ylim=(0, 6.55))
            axes.set_axis_off()
            top = 6.55
            header = (-1, [[heading] for heading in result.headers], 1)
            for index, cells, height in (header, *page):
                background = "#e9eff7" if index == -1 else "#f7f9fc" if index % 2 == 0 else "white"
                for column, lines in enumerate(cells):
                    left = column * column_width
                    axes.add_patch(
                        Rectangle((left, top - height * line_height), column_width, height * line_height,
                            facecolor=background, edgecolor="#dde3eb", linewidth=0.5)
                    )
                    for line, value in enumerate(lines):
                        axes.text(left + 0.055, top - (line + 0.51) * line_height, value, fontsize=font_size,
                            va="center", weight="bold" if index == -1 else "normal", parse_math=False)

                top -= height * line_height

            pdf.savefig(figure)


def action_chart(session, values, context):
    report = session.report
    if report is None:
        raise ValueError("Open a report first.")

    if report.chart_options and not values:
        return form("View Chart", "reports.chart",
            [field("chart", "Chart type", report.chart, kind="choice", options=report.chart_options)], button="View Chart",
            context={"cancel_action": "reports.return"})

    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    from matplotlib.ticker import FuncFormatter, MaxNLocator

    kind = values.get("chart", report.chart)
    datasets = report.datasets or {"": report.result.series}
    figure = Figure(figsize=(10.5, 6), dpi=125, layout="constrained")
    axes = figure.subplots()
    axes.set_title(report.title, loc="left", fontsize=16, pad=14, parse_math=False)
    if kind == "pie":
        series = next(iter(datasets.values()))
        positive = [(label, value) for label, value in series if value > 0]
        if not positive:
            raise ValueError("A pie chart requires positive amounts.")

        axes.pie([value for _, value in positive], labels=[name for name, _ in positive], startangle=90,
            textprops={"parse_math": False})
    elif kind == "waterfall":
        series = next(iter(datasets.values()))
        locations = [label for label, _ in series]
        running = 0
        for index, (_, amount) in enumerate(series):
            is_total = index in {0, len(series) - 1}
            bottom = 0 if is_total else running
            color = "#245b78" if is_total else "#2b8064" if amount >= 0 else "#b65745"
            axes.bar(index, amount, bottom=bottom, color=color)
            running = bottom + amount

        axes.axhline(0, linewidth=0.8, color="0.35")
    else:
        locations = list(dict.fromkeys(label for data in datasets.values() for label, _ in data))
        if len(datasets) > 1:
            locations.sort()

        indexes = {label: index for index, label in enumerate(locations)}
        line_styles = PROFIT_TREND_LINE_STYLES if report.chart == "profit_trend" else {}
        bars = [name for name in datasets if kind == "bar" or (kind == "profit_trend" and name not in line_styles)]
        bar_width = 0.8 / (len(bars) or 1)
        center = (len(bars) - 1) / 2
        offsets = {name: (index - center) * bar_width for index, name in enumerate(bars)}
        for name, rows in datasets.items():
            y = [value for _, value in rows]
            if name in offsets:
                offset = offsets[name]
                axes.bar([indexes[label] + offset for label, _ in rows], y, bar_width, label=name)
            else:
                x = [indexes[label] for label, _ in rows]
                color, linestyle = line_styles.get(name, (None, "-"))
                axes.plot(x, y, marker="." if len(x) < 25 else None, label=name,
                    color=color, linestyle=linestyle)

    if kind != "pie":
        step = max(1, (len(locations) + 11) // 12)
        axes.set_xticks(range(0, len(locations), step), locations[::step], rotation=30, ha="right", parse_math=False)
        axes.grid(axis="y", alpha=0.25)
        if report.result.series_is_currency:
            axes.yaxis.set_major_locator(MaxNLocator(integer=True, min_n_ticks=1))
            axes.yaxis.set_major_formatter(FuncFormatter(lambda value, _: cents_to_dollars(round(value))))

        if kind != "waterfall" and any(datasets):
            for label in axes.legend().get_texts():
                label.set_parse_math(False)

    path = session.temporary / "report-chart.png"
    FigureCanvasAgg(figure).print_png(path)
    return {"kind": "image", "title": report.title, "detail": report.detail, "path": str(path),
        "buttons": [back_to_report()]}


def display_business_report(session, report: BusinessReport | None, *, show_detail=False):
    if report is None:
        raise ValueError("Open a business report first.")

    if show_detail:
        response = display(session, f"{report.business} · {report.detail_title}", report.detail,
            detail=report.period, summary=False, review=True, business_report=report, csv_period=report.csv_period)
        button = {"title": report.title, "action": "reports.business_summary"}
    else:
        response = display(session, f"{report.business} · {report.title}", report.summary,
            chart="bar" if report.summary.series else "", detail=report.period, summary=report.show_totals,
            business_report=report, csv_period=report.csv_period)
        button = {"title": "Transaction Detail", "action": "reports.business_detail"}

    response["buttons"].insert(0, button)
    return response


def action_business_detail(session, values, context):
    return display_business_report(session, session.business_report, show_detail=True)


def action_business_summary(session, values, context):
    return display_business_report(session, session.business_report)


def back_to_report():
    return {"title": "Back to Report", "action": "reports.return"}


def action_return(session, values, context):
    if session.report_view is None:
        raise ValueError("Open a report first.")

    return session.report_view

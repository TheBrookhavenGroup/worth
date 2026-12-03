from datetime import date
from django.contrib import admin
from django.contrib.admin import SimpleListFilter
from django.contrib.admin.views.main import ChangeList
from django.contrib import messages
from django.db import transaction
from django.forms import ModelForm, ModelChoiceField
from django.urls import reverse
from django.utils.html import format_html
from .models import Account, Receivable, CashRecord, Expense, Vendor, TradeSize
from tbgutils.dt import our_now
from analytics.cash import cash_sums


class ActiveAccountFilter(SimpleListFilter):
    title = "Active Accounts"
    parameter_name = "active"

    def lookups(self, request, model_admin):
        active = Account.objects.filter(active_f=True).all()
        return [(a.id, a.name) for a in active]

    def queryset(self, request, queryset):
        if self.value():
            return queryset.filter(id=self.value())

        return queryset


class ActiveTradeAccountFilter(ActiveAccountFilter):
    def queryset(self, request, queryset):
        if self.value():
            return queryset.filter(account__id=self.value())

        return queryset


def set_qualified_flag(modeladmin, request, qs):
    for rec in qs:
        rec.qualified_f = True
        rec.save()


def clear_qualified_flag(modeladmin, request, qs):
    for rec in qs:
        rec.qualified_f = False
        rec.save()


@admin.register(Account)
class AccountAdmin(admin.ModelAdmin):
    list_display = ("name", "owner", "broker", "broker_account", "description")
    list_filter = ("active_f", "qualified_f", ActiveAccountFilter)
    search_fields = ("name", "owner", "broker", "broker_account", "description")
    actions = [set_qualified_flag, clear_qualified_flag]


def duplicate_receivable(modeladmin, request, qs):
    d = our_now().date()
    for rec in qs:
        invoice = rec.invoice[:-8] + d.strftime("%Y%m%d")
        new_rec = Receivable(
            expected=rec.expected, client=rec.client, invoice=invoice, amt=rec.amt
        )
        new_rec.save()


def receivable2cash(modeladmin, request, qs):
    for rec in qs:
        description = f"{rec.client} - {rec.invoice}"
        if rec.received is None:
            rec.received = our_now().date()
            rec.save()
        new_rec = CashRecord(
            d=rec.received,
            description=description,
            account=rec.account,
            category="DE",
            amt=rec.amt,
        )
        new_rec.save()


class ReceivableNotReceivedFilter(SimpleListFilter):
    title = "Received"
    parameter_name = "received"

    def lookups(self, request, model_admin):
        return [("no", "Not Received"), ("yes", "Received")]

    def queryset(self, request, queryset):
        if "no" == self.value():
            return queryset.filter(received=None)
        elif "yes" == self.value():
            return queryset.filter(received__isnull=False)

        return queryset


def sum_amt(modeladmin, request, qs):
    total = 0
    spent = 0
    taxes = 0
    for rec in qs:
        a = rec.amt
        total += a
        if a < 0 and rec.category != "TR" and not rec.ignored:
            spent += a
            print(f"Spent {rec.d} {rec.category} {rec.description} {rec.amt}")
            if rec.category == "TA":
                taxes += a
    msg = f"Total: {total} Spent: {spent - taxes} Taxes: {taxes}"
    messages.add_message(request, messages.INFO, msg)


@admin.register(Receivable)
class ReceivableAdmin(admin.ModelAdmin):
    date_hierarchy = "invoiced"
    list_display = ("invoice", "invoiced", "received", "client", "amt")
    ordering = ("-invoiced",)
    actions = [duplicate_receivable, receivable2cash, sum_amt]
    list_filter = [ReceivableNotReceivedFilter]
    search_fields = ("client",)


def set_cleared_flag(modeladmin, request, qs):
    for rec in qs:
        rec.cleared_f = True
        rec.save()


def duplicate_record(modeladmin, request, qs):
    d = our_now().date()
    for rec in qs:
        new_rec = CashRecord(
            d=d,
            description=rec.description,
            account=rec.account,
            category=rec.category,
            amt=rec.amt,
        )
        new_rec.save()


def toggle_ignored_flag(modeladmin, request, qs):
    for rec in qs:
        rec.ignored = not rec.ignored
        rec.save()


@admin.action(description="Assign selected transfer to all unassigned expenses")
def assign_unassigned_expenses(modeladmin, request, qs):
    with transaction.atomic():
        records = list(qs.select_for_update()[:2])
        if len(records) != 1:
            modeladmin.message_user(
                request, "Select exactly one cash record.", level=messages.ERROR
            )
            return

        record = records[0]
        if record.category != CashRecord.TR:
            modeladmin.message_user(
                request, "The cash record must have category Transfer.", level=messages.ERROR
            )
            return

        expenses = list(Expense.objects.select_for_update().filter(cash_transaction__isnull=True))
        if not expenses:
            modeladmin.message_user(
                request, "There are no unassigned expenses.", level=messages.INFO
            )
            return

        threshold = -sum(expense.amt for expense in expenses)
        if not record.amt > threshold:
            modeladmin.message_user(
                request,
                f"The cash record amount must be greater than {threshold:,.2f} "
                "(the negative sum of unassigned expenses).",
                level=messages.ERROR,
            )
            return

        count = Expense.objects.filter(pk__in=[expense.pk for expense in expenses]).update(
            cash_transaction=record
        )
        modeladmin.message_user(
            request, f"Assigned cash record to {count} expenses.", level=messages.SUCCESS
        )


class CashRecordChangeList(ChangeList):
    def get_results(self, request):
        super().get_results(request)

        msg = "Totals are shown here when a specific date and account are selected."
        if "active" in request.GET:
            account_id = request.GET["active"]

            if "d__day" in request.GET:
                y = request.GET["d__year"]
                m = request.GET["d__month"]
                d = request.GET["d__day"]
                d = date(int(y), int(m), int(d))

                total, total_cleared = cash_sums(account_id, d)
                msg = f"Total: {total:,.2f} Cleared: {total_cleared:,.2f}"
            elif "d__year" in request.GET:
                msg = "Use the Difference button to see total."

        messages.add_message(request, messages.INFO, msg)


@admin.register(CashRecord)
class CashRecordAdmin(admin.ModelAdmin):
    change_list_template = "accounts/cashrecord_change_list.html"
    date_hierarchy = "d"
    list_display = (
        "account",
        "d",
        "category",
        "description",
        "amt",
        "cleared_f",
        "ignored",
    )
    list_filter = ("cleared_f", ActiveTradeAccountFilter, "ignored")
    search_fields = ("account__name", "description")
    ordering = ("account", "-d")
    actions = [
        duplicate_record,
        set_cleared_flag,
        toggle_ignored_flag,
        sum_amt,
        assign_unassigned_expenses,
    ]

    def get_changeform_initial_data(self, request):
        initial = super().get_changeform_initial_data(request)
        initial.setdefault("account", Account.objects.get(name="SoFiChecking").pk)
        return initial

    def get_changelist(self, request, **kwargs):
        return CashRecordChangeList


@admin.register(Vendor)
class VendorAdmin(admin.ModelAdmin):
    list_display = ("name", "description", "url")
    search_fields = ("name", "description")
    ordering = ("name",)


class ExpenseUnassignedFilter(SimpleListFilter):
    title = "Unassigned"
    parameter_name = "unassigned"

    def lookups(self, request, model_admin):
        return [("yes", "Unassigned")]

    def queryset(self, request, queryset):
        if "yes" == self.value():
            return queryset.filter(cash_transaction__isnull=True)

        return queryset


def duplicate_expense(modeladmin, request, qs):
    d = our_now().date()
    for rec in qs:
        new_rec = Expense(
            d=d,
            description=rec.description,
            account=rec.account,
            vendor=rec.vendor,
            amt=rec.amt,
        )
        new_rec.save()


def book_expense(modeladmin, request, qs):
    d = our_now().date()
    for rec in qs:
        description = f"{rec.vendor} - {rec.description}"
        a = rec.account
        if rec.paid is None:
            rec.paid = d
            rec.save()

        if rec.cash_transaction is None:
            new_rec = CashRecord(
                d=rec.paid,
                description=description,
                account=a,
                category="GN",
                amt=-rec.amt,
            )
            new_rec.save()

            rec.cash_transaction = new_rec
            rec.save()
        else:
            messages.add_message(request, messages.INFO, f"Already booked: {description}")


def expense_form_factory(d):
    class CashForm(ModelForm):
        cash_transaction = ModelChoiceField(
            queryset=CashRecord.objects.filter(
                account__name__in=("TBG", "TBGM"), d__gte=d, amt__lte=0
            ).order_by("-d"),
            required=False,
        )

    return CashForm


@admin.register(Expense)
class ExpenseAdmin(admin.ModelAdmin):
    date_hierarchy = "d"
    list_display = (
        "d",
        "vendor",
        "description",
        "amt",
        "paid",
        "cash_transaction_link",
    )
    list_filter = (
        ExpenseUnassignedFilter,
        "vendor",
    )
    search_fields = ("vendor__name", "description")
    ordering = ("-d",)
    actions = [duplicate_expense, book_expense, sum_amt]

    def get_form(self, request, obj=None, **kwargs):
        if obj is not None and obj.d is not None:
            kwargs["form"] = expense_form_factory(obj.d)
        return super(ExpenseAdmin, self).get_form(request, obj, **kwargs)

    def cash_transaction_link(self, obj):
        if obj.cash_transaction is not None:
            link = reverse("admin:accounts_cashrecord_change", args=[obj.cash_transaction.id])
            return format_html('<a href="{}">{}</a>', link, obj.cash_transaction.d)
        else:
            return "Unassigned"

    cash_transaction_link.short_description = "Cash Transaction"


@admin.register(TradeSize)
class TradeSizeAdmin(admin.ModelAdmin):
    date_hierarchy = "d"
    list_display = (
        "a",
        "d",
        "size",
    )
    list_filter = ("a",)
    search_fields = ("a__name",)
    ordering = ("a", "-d")

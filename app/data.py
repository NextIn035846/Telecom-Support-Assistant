"""Seed data for the sandbox copies of the systems of record.

billing  - invoices, line items, payments, adjustments  (system of record, owner: billing)
crm      - profile, consents, contact history, past credits (owner: customer care)
outages  - network outage feed (owner: network team)
policy   - policy library articles (owner: billing operations / legal)
"""
from __future__ import annotations

import copy


def _line(lid, typ, desc, amount, date):
    return {"line_item_id": lid, "type": typ, "description": desc, "amount": amount, "date": date}


SEED = {
    "crm": {
        "C100": {
            "name": "Asha Rao", "segment": "consumer", "area": "PUNE-04",
            "plan": "Unlimited 5G", "monthly_fee": 50.00, "tenure_months": 30,
            "roaming_passes": [{"country": "ES", "start": "2026-11-08", "end": "2026-11-14", "price": 10.00}],
            "addon_consents": {"Premium Music": {"channel": "app", "date": "2026-10-02"}},
            "on_time_streak": 11,
            "past_credits": [],
            "contact_history": [],
        },
        "C200": {
            "name": "Ben Ortiz", "segment": "consumer", "area": "MUM-11",
            "plan": "Basic 10GB", "monthly_fee": 25.00, "tenure_months": 4,
            "roaming_passes": [],
            "addon_consents": {},
            "on_time_streak": 2,
            "past_credits": [{"date": "2026-10-20", "amount": 10.00, "reason_code": "OUTAGE", "auto": True}],
            "contact_history": [],
        },
        "C300": {
            "name": "Northwind Logistics", "segment": "business", "area": "BLR-02",
            "plan": "Business Fleet (10 lines)", "monthly_fee": 180.00, "tenure_months": 52,
            "roaming_passes": [],
            "addon_consents": {},
            "on_time_streak": 24,
            "past_credits": [],
            "contact_history": [],
        },
    },
    "bills": {
        "C100": {
            "previous": {"bill_id": "B-C100-2610", "cycle_start": "2026-10-01", "cycle_end": "2026-10-31",
                         "due_date": "2026-11-20", "lines": [
                             _line("LI-0901", "plan_fee", "Unlimited 5G monthly fee", 50.00, "2026-10-01"),
                             _line("LI-0902", "device", "Device instalment 6/24", 35.00, "2026-10-01")]},
            "current": {"bill_id": "B-C100-2611", "cycle_start": "2026-11-01", "cycle_end": "2026-11-30",
                        "due_date": "2026-12-20", "lines": [
                            _line("LI-1001", "plan_fee", "Unlimited 5G monthly fee", 50.00, "2026-11-01"),
                            _line("LI-1002", "roaming", "Roaming data - Spain (2.1 GB, per-GB rate)", 42.00, "2026-11-10"),
                            _line("LI-1003", "late_fee", "Late payment fee (October bill)", 10.00, "2026-11-27"),
                            _line("LI-1004", "addon", "Premium Music", 9.99, "2026-11-01"),
                            _line("LI-1005", "device", "Device instalment 7/24", 35.00, "2026-11-01"),
                            _line("LI-1006", "proration", "Proration: 10 days of Unlimited 5G after plan change", 12.50, "2026-11-20")]},
        },
        "C200": {
            "previous": {"bill_id": "B-C200-2610", "cycle_start": "2026-10-01", "cycle_end": "2026-10-31",
                         "due_date": "2026-11-20", "lines": [
                             _line("LI-1901", "plan_fee", "Basic 10GB monthly fee", 25.00, "2026-10-01"),
                             _line("LI-1902", "addon", "Premium Music", 9.99, "2026-10-01")]},
            "current": {"bill_id": "B-C200-2611", "cycle_start": "2026-11-01", "cycle_end": "2026-11-30",
                        "due_date": "2026-12-20", "lines": [
                            _line("LI-2001", "plan_fee", "Basic 10GB monthly fee", 25.00, "2026-11-01"),
                            _line("LI-2002", "overage", "Data overage 4 GB at 10.00/GB", 40.00, "2026-11-25"),
                            _line("LI-2003", "addon", "Premium Music", 9.99, "2026-11-01"),
                            _line("LI-2004", "plan_fee", "Basic 10GB monthly fee", 25.00, "2026-11-01")]},
        },
        "C300": {
            "previous": {"bill_id": "B-C300-2610", "cycle_start": "2026-10-01", "cycle_end": "2026-10-31",
                         "due_date": "2026-11-20", "lines": [
                             _line("LI-2901", "plan_fee", "Business Fleet monthly fee", 180.00, "2026-10-01")]},
            "current": {"bill_id": "B-C300-2611", "cycle_start": "2026-11-01", "cycle_end": "2026-11-30",
                        "due_date": "2026-12-20", "lines": [
                            _line("LI-3001", "plan_fee", "Business Fleet monthly fee", 180.00, "2026-11-01"),
                            _line("LI-3002", "plan_fee", "Business Fleet monthly fee", 180.00, "2026-11-01"),
                            _line("LI-3003", "addon", "Fleet Tracking", 60.00, "2026-11-01")]},
        },
    },
    "payments": {
        "C100": [{"bill_id": "B-C100-2610", "date": "2026-11-27", "amount": 85.00, "days_late": 7}],
        "C200": [{"bill_id": "B-C200-2610", "date": "2026-11-18", "amount": 34.99, "days_late": 0}],
        "C300": [{"bill_id": "B-C300-2610", "date": "2026-11-15", "amount": 180.00, "days_late": 0}],
    },
    "adjustments": [],  # written ONLY by the bill-adjustments API
    "outages": [
        {"id": "NET-8812", "area": "PUNE-04", "start": "2026-11-12", "end": "2026-11-14"},
        {"id": "NET-9040", "area": "BLR-02", "start": "2026-11-03", "end": "2026-11-07"},
    ],
}

POLICY_ARTICLES = [
    {"id": "POL-101", "version": "2026.11", "title": "Proration charges",
     "text": "When you change plan mid-cycle, you pay the new plan for the remaining days of the cycle. "
             "This appears as a one-off proration line on the next bill."},
    {"id": "POL-102", "version": "2026.11", "title": "Roaming charges and roaming passes",
     "text": "Roaming data without a pass is billed per GB. A roaming pass costs 10.00 for 7 days. "
             "If a pass was active but data was billed per GB, the per-GB charge is refunded minus the pass price."},
    {"id": "POL-103", "version": "2026.11", "title": "Late payment fees",
     "text": "A late fee of 10.00 applies when payment arrives 7 or more days after the due date. "
             "Customers with 6 or more consecutive on-time payments can have one late fee waived per 12 months."},
    {"id": "POL-104", "version": "2026.11", "title": "Add-ons and consent",
     "text": "Add-ons are only charged with recorded consent (app, web, store or recorded call). "
             "If no consent is recorded, the add-on charge is refunded in full and the add-on removed."},
    {"id": "POL-105", "version": "2026.11", "title": "Network outage credits",
     "text": "If a confirmed outage in the outage feed covered your area, the plan fee is credited pro-rata "
             "for the days affected (plan fee divided by days in the cycle, times outage days)."},
    {"id": "POL-106", "version": "2026.11", "title": "Duplicate charges",
     "text": "Two identical line items in one billing cycle are a billing error. The amount of one is credited."},
    {"id": "POL-107", "version": "2026.11", "title": "Payments and due dates",
     "text": "Bills are due 20 days after the cycle ends. You can pay in the app through the secure payment form. "
             "Agents never take card numbers in chat."},
    {"id": "POL-108", "version": "2026.11", "title": "Device instalments",
     "text": "Device instalments are part of a separate finance agreement and are not credited by support."},
    {"id": "POL-109", "version": "2026.11", "title": "Goodwill credits",
     "text": "Goodwill credits are at the discretion of a human agent. The assistant can pass a request on with "
             "a recommendation but cannot grant one."},
    {"id": "POL-110", "version": "2026.11", "title": "Talking to an AI assistant and reaching a person",
     "text": "You are chatting with an AI assistant. You can ask for a person at any time and you will be "
             "connected or offered a callback."},
    {"id": "POL-111", "version": "2026.11", "title": "Data overage",
     "text": "Usage over your plan's data allowance is billed at the plan's overage rate (10.00 per GB on Basic 10GB)."},
]

DB: dict = copy.deepcopy(SEED)


def reset():
    DB.clear()
    DB.update(copy.deepcopy(SEED))

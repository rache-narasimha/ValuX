"""Date-based eligibility for linked reports and repeated estimates."""

from calendar import monthrange
from datetime import date
from hashlib import sha256
import json
import re

from ..business_time import tenant_date, tenant_today
from . import service


PROGRESS_COOLDOWN_MONTHS = 1


def after_months(completed, months):
    day = tenant_date(completed)
    year, month_index = divmod(day.year * 12 + day.month - 1 + months, 12)
    month = month_index + 1
    return date(year, month, min(day.day, monthrange(year, month)[1]))


def valuation_family(database, source_id):
    return database.execute(
        """
        WITH RECURSIVE lineage(id, parent_id) AS (
            SELECT id, COALESCE(linked_valuation_task_id, loan_reference_task_id) FROM app.tasks WHERE id = %s
            UNION
            SELECT t.id, COALESCE(t.linked_valuation_task_id, t.loan_reference_task_id)
            FROM app.tasks t JOIN lineage l ON t.id = l.parent_id
        ), family(id, task_code, report_group, completed_at, loan_reference_id) AS (
            SELECT t.id, t.task_code, t.report_group, COALESCE(t.last_completed_at, t.completed_at), t.loan_reference_task_id
            FROM app.tasks t JOIN lineage l ON l.id = t.id WHERE l.parent_id IS NULL
            UNION
            SELECT t.id, t.task_code, t.report_group, COALESCE(t.last_completed_at, t.completed_at), t.loan_reference_task_id
            FROM app.tasks t JOIN family f ON t.linked_valuation_task_id = f.id OR t.loan_reference_task_id = f.id
        ), latest AS (
            SELECT task_code, completed_at FROM family
            WHERE completed_at IS NOT NULL AND (
                report_group = 'revaluation' OR (report_group = 'valuation' AND loan_reference_id IS NULL)
            )
            ORDER BY completed_at DESC, task_code DESC LIMIT 1
        )
        SELECT (SELECT id FROM lineage WHERE parent_id IS NULL) AS root_id,
               (SELECT task_code FROM latest) AS recent_code,
               (SELECT completed_at FROM latest) AS last_completed
        """,
        (source_id,),
    ).fetchone()


def lock_valuation_family(database, source_id):
    root = valuation_family(database, source_id)["root_id"]
    if root:
        database.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"valuation-family:{root}",))


def matching_valuation(database, institution_id, customer, property_brief):
    # A name alone cannot identify the property. Normalize case and word separators in both fields.
    return database.execute(
        """
        WITH identity AS (
            SELECT LOWER(BTRIM(regexp_replace(%s, '[[:space:][:punct:]]+', ' ', 'g'))) AS customer,
                   LOWER(BTRIM(regexp_replace(%s, '[[:space:][:punct:]]+', ' ', 'g'))) AS property_brief
        )
        SELECT t.* FROM app.tasks t CROSS JOIN identity i
        WHERE t.institution_id = %s AND t.report_group IN ('valuation', 'revaluation')
          AND t.loan_reference_task_id IS NULL AND t.status <> 'Cancelled'
          AND COALESCE(t.last_completed_at, t.completed_at) IS NOT NULL
          AND i.customer <> '' AND i.property_brief <> ''
          AND LOWER(BTRIM(regexp_replace(t.customer_name, '[[:space:][:punct:]]+', ' ', 'g'))) = i.customer
          AND LOWER(BTRIM(regexp_replace(t.property_brief, '[[:space:][:punct:]]+', ' ', 'g'))) = i.property_brief
        ORDER BY COALESCE(t.last_completed_at, t.completed_at) DESC, t.task_code DESC
        LIMIT 1
        """,
        (customer, property_brief, institution_id),
    ).fetchone()


def valuation_lock(database, source):
    family = valuation_family(database, source["id"])
    completed, recent_code = family["last_completed"], family["recent_code"]
    matching = matching_valuation(database, source["institution_id"], source["customer_name"], source["property_brief"])
    if matching:
        matching_date = matching["last_completed_at"] or matching["completed_at"]
        if not completed or matching_date > completed:
            completed, recent_code = matching_date, matching["task_code"]
    if not completed:
        return None
    until = after_months(completed, 6)
    if tenant_today() >= until:
        return None
    return {
        "code": "revaluation_recent",
        "eligibleOn": until.isoformat(),
        "relatedTaskId": recent_code,
        "scope": f"{family['root_id']}:{completed.isoformat()}",
        "message": f"A valuation or revaluation was completed recently. Eligible from {until:%d %b %Y}.",
    }


def progress_lock(database, linked, assigned_date):
    if linked.get("completion_blocked_at"):
        completion = database.execute("SELECT task_code FROM app.tasks WHERE id = %s",
                                      (linked["completion_blocked_by_task_id"],)).fetchone()
        return {
            "code": "estimation_locked",
            "relatedTaskId": completion["task_code"] if completion else "",
            "message": "A linked Completion report has already been completed. This estimate is locked for new Progress and Completion assignments.",
        }
    previous = database.execute(
        """
        SELECT task_code, COALESCE(last_completed_at, completed_at) AS last_completed
        FROM app.tasks
        WHERE linked_estimation_task_id = %s AND report_group = 'progress'
          AND COALESCE(last_completed_at, completed_at) IS NOT NULL
        ORDER BY COALESCE(last_completed_at, completed_at) DESC, task_code DESC LIMIT 1
        """, (linked["id"],),
    ).fetchone()
    completed = previous["last_completed"] if previous else linked.get("last_completed_at") or linked.get("completed_at")
    if not completed:
        return None
    until = after_months(completed, PROGRESS_COOLDOWN_MONTHS)
    if min(tenant_today(), assigned_date) >= until:
        return None
    basis = "the previous Progress report" if previous else "the linked estimate"
    related_task = previous["task_code"] if previous else linked["task_code"]
    unit = "month" if PROGRESS_COOLDOWN_MONTHS == 1 else "months"
    return {
        "code": "progress_recent",
        "relatedTaskId": related_task,
        "eligibleOn": until.isoformat(),
        "scope": f"{linked['id']}:{related_task}:{completed.isoformat()}",
        "message": f"Eligible from {until:%d %b %Y} ({PROGRESS_COOLDOWN_MONTHS} calendar {unit} after {basis} was completed).",
    }


def estimate_scope(institution_code, branch, customer, property_brief):
    identity = [institution_code.upper(), *map(service._identity, (branch, customer, property_brief))]
    return sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()


def recent_estimate(database, institution_code, branch, customer, property_brief):
    # A short lookback bounds the candidate query. The final calendar check handles month ends.
    cutoff = after_months(tenant_today(), -2)
    rows = database.execute(
        """
        SELECT t.*, COALESCE(t.last_completed_at, t.completed_at) AS last_completed
        FROM app.tasks t
        JOIN app.institutions i ON i.id = t.institution_id
        WHERE i.code = %s AND t.report_group = 'estimation' AND t.status <> 'Cancelled'
          AND COALESCE(t.last_completed_at, t.completed_at) >= %s::date::timestamp AT TIME ZONE %s
        ORDER BY COALESCE(t.last_completed_at, t.completed_at) DESC, t.task_code DESC
        """,
        (institution_code, cutoff, service.TENANT_TIME_ZONE_NAME),
    ).fetchall()
    numbers = re.findall(r"\d+", property_brief)
    for row in rows:
        if service._identity(branch) != service._identity(row["branch"]):
            continue
        if service._identity(customer) != service._identity(row["customer_name"]):
            continue
        if numbers != re.findall(r"\d+", row["property_brief"]) or service._similarity(property_brief, row["property_brief"]) < 0.9:
            continue
        until = after_months(row["last_completed"], 2)
        if tenant_today() < until:
            return row, until
    return None

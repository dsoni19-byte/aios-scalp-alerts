"""The owner asked for 'details <CNR>': send the full court record of one case to the private channel.

Uses the free credit only, under the same limit as auto_dates.py. Orders are sent as PDF files. Nothing is printed.
"""
import base64

import auto_dates
import date_test as dt

ORDER, NEWEST, SLOW = 1.75, 3, 130  # rupees for an order; how many are sent; seconds the service may need for one


def names(value):
    if isinstance(value, str):
        value = [value]
    found = [str(v.get("name") or "") if isinstance(v, dict) else str(v) for v in value or []]
    return "; ".join(n.strip() for n in found if n.strip()) or "not shown in the court record"


def record(cnr, data):
    rows = [f"Case details: {cnr}",
            f"Court: {data.get('courtName') or '-'}",
            f"Status: {data.get('caseStatus') or '-'}",
            f"Filed by: {names(data.get('petitioners'))}",
            f"Their advocate: {names(data.get('petitionerAdvocates'))}",
            f"Against: {names(data.get('respondents'))}",
            f"Their advocate: {names(data.get('respondentAdvocates'))}",
            f"Next date: {dt.show(dt.day(data.get('nextHearingDate')))}"]
    hearings = data.get("historyOfCaseHearings") or []
    if hearings:
        rows += ["", f"Hearings: {len(hearings)}. The latest:"]
        latest = sorted(hearings, key=lambda h: dt.day(h.get("businessOnDate") or h.get("hearingDate")))[-10:]
        rows += [f"{dt.show(dt.day(h.get('businessOnDate') or h.get('hearingDate')))}  {h.get('purposeOfListing') or ''}".strip()
                 for h in latest]
    return rows


def orders(data):
    """Every order on record once, newest first."""
    found = {o["orderUrl"]: o for o in (data.get("interimOrders") or []) + (data.get("judgmentOrders") or []) if o.get("orderUrl")}
    return sorted(found.values(), key=lambda o: dt.day(o.get("orderDate")), reverse=True)


def tell(telegram, state, key, chat, keep):
    cnr, auto = state.pop("details"), state.setdefault("auto", {})
    say = lambda text: dt.cp.agent.send_with(telegram.call, chat, text)
    keep()  # forgotten first, so a run that dies cannot spend the credit on the same request again and again
    if not key or auto.get("off"):
        return say("The court record cannot be read online: " + (auto.get("off") or "no key") + ".")
    dt.LIMIT = auto_dates.LIMIT
    court = dt.Court(key)
    court.spent = auto.get("spent", 0.0)
    try:
        data = court.call(f"case/{cnr}", dt.DETAIL).get("courtCaseData") or {}
        if not data:
            return say(f"No court record was found for {cnr}.")
        papers = orders(data)
        rows = record(cnr, data)
        if papers:
            rows += ["", f"Orders on record: {len(papers)}. " + ", ".join(dt.show(dt.day(o.get("orderDate"))) for o in papers[:10]),
                     f"The newest {min(NEWEST, len(papers))} follow as files."]
        say("\n".join(rows))
        for paper in papers[:NEWEST]:
            when = dt.show(dt.day(paper.get("orderDate")))
            try:
                got = court.call(f"case/{cnr}/order-md/{dt.urllib.parse.quote(paper['orderUrl'], safe='')}", ORDER, patience=SLOW, signed="false")
                content = base64.b64decode(got.get("pdfBase64") or "")
            except (dt.Fault, ValueError):
                content = b""
            if content:
                telegram.upload("sendDocument", content, f"Order {when}.pdf", chat_id=chat, caption=f"{cnr}: order of {when}")
            else:
                say(f"The order of {when} could not be fetched.")
    except dt.Fault:
        say("The court record service did not answer. Please send the same message again later.")
    except dt.cp.Stop as problem:
        say(f"The court record cannot be read: {problem}. Nothing is owed.")
    finally:
        auto["spent"] = round(court.spent, 2)
        keep()

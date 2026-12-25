"""Turn pasted text (eCourts page, eCourts app backup, Excel/CSV rows) into case rows."""
import csv
import io
import json
import re
from datetime import date

MONTHS = {m: i + 1 for i, m in enumerate(
    "jan feb mar apr may jun jul aug sep oct nov dec".split())}

FIELDS = ("folder", "court_type", "court_name", "court_room", "judge", "case_type", "case_no",
          "case_year", "cnr", "petitioner", "respondent", "our_side", "client_name",
          "client_phone", "stage", "next_date", "filed_on", "status", "notes")

ALIASES = {
    "folder": "folder|category|group",
    "court_type": "court type|court",
    "court_name": "court name|court place|place|city|district|establishment|bench",
    "court_room": "court room|court no|court number|room|cr",
    "judge": "judge|judge name|presiding officer|coram",
    "case_type": "case type|type",
    "case_no": "case no|case number|number|reg no|registration number|no",
    "case_year": "case year|year|reg year",
    "cnr": "cnr|cnr number|cnr no",
    "petitioner": "petitioner|plaintiff|complainant|applicant|petitioner name|first party|appellant",
    "respondent": "respondent|defendant|accused|opposite party|respondent name|second party",
    "parties": "parties|party name|title|case title|party names|petitioner versus respondent",
    "our_side": "our side|appearing for|side",
    "client_name": "client|client name",
    "client_phone": "client phone|phone|mobile|contact",
    "stage": "stage|case stage|purpose|purpose of hearing",
    "next_date": "next date|next hearing date|next hearing|hearing date|ndoh|date",
    "filed_on": "filed on|filing date|registration date|date of filing",
    "status": "status",
    "notes": "notes|remarks|note",
}
HEADER = {alias: field for field, names in ALIASES.items() for alias in names.split("|")}

VERSUS = re.compile(r"\s*(?:\n|\s)(?:v\s*/\s*s\.?|versus|vs\.?)(?:\s|\n)+\s*", re.I)
CASE_NO = re.compile(r"(?<![\w/])([A-Za-z][A-Za-z .()&]*(?:-[A-Za-z]+)?)\s*[/-]\s*(\d{1,7})\s*[/-]\s*((?:19|20)\d{2})(?!\d)")


def clean(value):
    return re.sub(r"\s+", " ", str(value or "")).strip(" \t|:")


def parse_date(value):
    """Return an ISO date for the usual Indian formats (day first), or '' when it is not a date."""
    s = clean(value).lower()
    if not s:
        return ""
    m = re.match(r"(\d{4})-(\d{1,2})-(\d{1,2})", s)
    if m:
        y, mo, d = map(int, m.groups())
    else:
        m = re.match(r"(\d{1,2})[-/. ](\d{1,2})[-/. ](\d{4}|\d{2})(?!\d)", s)
        if m:
            d, mo, y = map(int, m.groups())
        else:
            m = re.match(r"(\d{1,2})(?:st|nd|rd|th)?[-/ .,]*([a-z]{3})[a-z]*[-/ .,]*(\d{4}|\d{2})(?!\d)", s)
            if not m or m.group(2) not in MONTHS:
                return ""
            d, mo, y = int(m.group(1)), MONTHS[m.group(2)], int(m.group(3))
        if y < 100:
            y += 2000
    try:
        return date(y, mo, d).isoformat()
    except ValueError:
        return ""


def split_parties(text):
    parts = VERSUS.split(" " + str(text or "").strip() + " ", maxsplit=1)
    return clean(parts[0]), clean(parts[1]) if len(parts) > 1 else ""


def split_case_number(row):
    """'CS/4809/2023' typed in the number column fills type, number and year."""
    m = CASE_NO.search(str(row.get("case_no") or ""))
    if m:
        row["case_type"] = row.get("case_type") or clean(m.group(1))
        row["case_no"], row["case_year"] = m.group(2), m.group(3)
    else:
        m = re.fullmatch(r"\s*(\d+)\s*[/-]\s*((?:19|20)\d{2})\s*", str(row.get("case_no") or ""))
        if m:
            row["case_no"], row["case_year"] = m.groups()
    return row


def parse_json(text):
    """Backup file of the official eCourts app: a list of cases, each an object or a JSON string."""
    data = json.loads(text)
    if isinstance(data, dict):
        data = next((v for v in data.values() if isinstance(v, list)), [data])
    rows = []
    for item in data:
        if isinstance(item, str):
            try:
                item = json.loads(item)
            except ValueError:
                continue
        if not isinstance(item, dict):
            continue
        g = lambda *names: next((clean(item[n]) for n in names if item.get(n)), "")
        rows.append({
            "cnr": g("cino", "cnr"), "case_type": g("type_name", "ltype_name", "case_type"),
            "case_no": g("reg_no", "case_number"), "case_year": g("reg_year", "case_year"),
            "petitioner": g("petparty_name", "petitioner"),
            "respondent": g("resparty_name", "respondent"),
            "next_date": parse_date(g("date_next_list", "next_date")),
            "court_name": g("establishment_name", "court_name"),
            "judge": g("court_no_desg_name"), "stage": g("purpose_name", "stage"),
            "status": "disposed" if parse_date(g("date_of_decision")) else "active",
        })
    return [r for r in rows if r["cnr"] or r["case_no"] or r["petitioner"]]


def parse_table(text):
    """Rows copied from Excel (tabs) or a CSV file. The first row must hold column names."""
    first = text.lstrip().split("\n", 1)[0]
    delimiter = "\t" if "\t" in first else ","
    rows = list(csv.reader(io.StringIO(text.lstrip()), delimiter=delimiter))
    if len(rows) < 2:
        return None
    heads = [HEADER.get(re.sub(r"[^a-z]+", " ", h.lower()).strip()) for h in rows[0]]
    if len(set(h for h in heads if h)) < 2:
        return None
    out = []
    for raw in rows[1:]:
        row, bad_dates = {}, []
        for field, value in zip(heads, raw):
            value = clean(value).lstrip("'")
            if not field or not value:
                continue
            if field in ("next_date", "filed_on"):
                parsed = parse_date(value)
                if not parsed:
                    bad_dates.append(value)
                value = parsed
            if field == "parties":
                row["petitioner"], row["respondent"] = split_parties(value)
            else:
                row.setdefault(field, value)
        if not row:
            continue
        if bad_dates:
            row["warning"] = "Date not understood: " + ", ".join(bad_dates)
        out.append(split_case_number(row))
    return out


def _label(text, *labels):
    for label in labels:
        m = re.search(r"(?im)(?:^|\t)[ ]*" + label + r"[ ]*:?[ \t]*\n?[ \t]*([^\t\n]+)", text)
        if m and clean(m.group(1)):
            return clean(m.group(1))
    return ""


def _first_party(text, heading):
    m = re.search(r"(?im)^\s*" + heading + r"[^\n]*\n+([\s\S]{1,400})", text)
    if not m:
        return ""
    line = next((l for l in m.group(1).split("\n") if clean(l)), "")
    line = re.split(r"advocate\s*[-:]", line, flags=re.I)[0]
    return clean(re.sub(r"^\s*\d+\s*[).]\s*", "", line))


def parse_detail(text):
    """One case opened on eCourts and copied with Ctrl+A, Ctrl+C."""
    row = {}
    m = re.search(r"\b([A-Z]{4}[A-Z0-9]{2}\d{10})\b", text)
    row["cnr"] = m.group(1) if m else ""
    row["case_type"] = _label(text, "Case Type").split(" - ")[0]
    m = re.search(r"(\d+)\s*/\s*(\d{4})", _label(text, "Registration Number"))
    if m:
        row["case_no"], row["case_year"] = m.groups()
    row["filed_on"] = parse_date(_label(text, "Registration Date", "Filing Date"))
    row["next_date"] = parse_date(_label(text, "Next Hearing Date", "Next Date"))
    row["stage"] = _label(text, "Case Stage", "Stage of Case")
    court = _label(text, "Court Number and Judge", "Court No\\.? and Judge")
    m = re.match(r"(\d+)\s*-\s*(.+)", court)
    row["court_room"], row["judge"] = m.groups() if m else ("", court)
    row["petitioner"] = _first_party(text, "Petitioner and Advocate")
    row["respondent"] = _first_party(text, "Respondent and Advocate")
    disposed = parse_date(_label(text, "Decision Date")) or re.search(r"case\s+disposed", text, re.I)
    row["status"] = "disposed" if disposed else "active"
    history = []
    for line in text.split("\n"):
        cells = [clean(c) for c in line.split("\t")]
        dates = [(i, parse_date(c)) for i, c in enumerate(cells)
                 if re.fullmatch(r"\d{1,2}[-/]\d{1,2}[-/]\d{4}", c)]
        if len(dates) == 2 and dates[1][0] == dates[0][0] + 1 and dates[0][0] >= 1:
            history.append({"date": dates[0][1], "next_date": dates[1][1],
                            "purpose": " ".join(cells[dates[1][0] + 1:]).strip()})
    if history:
        row["history"] = history
    return [row] if row["cnr"] or row.get("case_no") or row["petitioner"] else []


def parse_list(text):
    """Result list of an eCourts search by party or advocate name: many cases in one paste."""
    found = list(CASE_NO.finditer(text))
    rows = []
    for i, m in enumerate(found):
        end = found[i + 1].start() if i + 1 < len(found) else len(text)
        chunk = re.split(r"(?i)\bview\b", text[m.end():end])[0]
        chunk = re.sub(r"\n\s*\d+\s*$", "", chunk.rstrip())
        petitioner, respondent = split_parties(chunk.replace("\t", " "))
        rows.append({"case_type": clean(m.group(1)), "case_no": m.group(2), "case_year": m.group(3),
                     "petitioner": petitioner[:200], "respondent": respondent[:200]})
    return rows


def parse_any(text):
    text = (text or "").replace("\r\n", "\n").replace("\xa0", " ").lstrip("\ufeff").strip()
    if not text:
        return "empty", []
    if text[0] in "[{":
        try:
            return "eCourts app backup", parse_json(text)
        except ValueError:
            pass
    if re.search(r"(?i)CNR Number|Next Hearing Date\b.*\n?[\s\S]*Petitioner and Advocate|Registration Number", text) \
            and re.search(r"(?i)Petitioner and Advocate|Case Status|Case Details", text):
        return "eCourts case page", parse_detail(text)
    table = parse_table(text)
    if table:
        return "Excel / CSV", table
    return "eCourts search list", parse_list(text)

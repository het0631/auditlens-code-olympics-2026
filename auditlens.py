"""AuditLens: deterministic CSV contract validation with bounded evidence."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date
from fractions import Fraction
from hashlib import sha256
import html
import json
from pathlib import Path
import re
import sys

MAX_BYTES = 8 * 1024 * 1024
MAX_ROWS = 100_000
MAX_COLUMNS = 128
MAX_CELL = 16_384
MAX_EXAMPLES = 100
MAX_WORK = 1_000_000
MISSING = {""}
INT = re.compile(r"[+-]?[0-9]{1,100}\Z")
DEC = re.compile(r"[+-]?(?:[0-9]{1,100}(?:\.[0-9]{1,100})?|\.[0-9]{1,100})\Z")
ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")


class InputError(ValueError):
    """Malformed or over-limit input, not a data-quality finding."""


def read_bytes(path: Path) -> bytes:
    with path.open("rb") as source:
        content = source.read(MAX_BYTES + 1)
    if len(content) > MAX_BYTES:
        raise InputError(f"{path.name}: exceeds {MAX_BYTES} byte limit")
    return content


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise InputError(f"duplicate JSON key: {key!r}")
        result[key] = value
    return result


def no_constant(value):
    raise InputError(f"non-finite JSON constant: {value}")


def check_fields(obj, allowed, context):
    if not isinstance(obj, dict):
        raise InputError(f"{context} must be an object")
    extra = set(obj) - set(allowed)
    if extra:
        raise InputError(f"{context}: unknown property {min(extra)!r}")


def parse_value(raw: str, kind: str):
    if kind == "text":
        return raw
    if kind == "integer":
        if not INT.fullmatch(raw):
            raise ValueError("expected a base-10 integer")
        return Fraction(int(raw))
    if kind == "decimal":
        if not DEC.fullmatch(raw):
            raise ValueError("expected a finite base-10 decimal, no exponent")
        return Fraction(raw)
    if kind == "date":
        if not ISO_DATE.fullmatch(raw):
            raise ValueError("expected YYYY-MM-DD")
        try:
            return date.fromisoformat(raw)
        except ValueError as exc:
            raise ValueError("invalid calendar date") from exc
    if kind == "boolean":
        if raw not in ("true", "false"):
            raise ValueError("expected true or false")
        return raw == "true"
    raise ValueError(f"unsupported type {kind!r}")


def typed_constraint(raw, kind, label):
    if not isinstance(raw, str) or len(raw) > MAX_CELL or any(0xD800 <= ord(c) <= 0xDFFF for c in raw):
        raise InputError(f"{label} must be a string to avoid numeric ambiguity")
    try:
        return parse_value(raw, kind)
    except ValueError as exc:
        raise InputError(f"{label}: {exc}") from exc


@dataclass(frozen=True)
class Column:
    name: str
    kind: str
    required: bool
    minimum: object = None
    maximum: object = None
    allowed: frozenset | None = None
    anomaly: bool = False


@dataclass(frozen=True)
class Contract:
    columns: tuple[Column, ...]
    keys: tuple[tuple[str, ...], ...]
    comparisons: tuple[tuple[str, str], ...]
    allow_extra: bool


def parse_contract(raw: bytes) -> Contract:
    try:
        root = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique_object,
                          parse_constant=no_constant)
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise InputError(f"invalid contract: {exc}") from exc
    check_fields(root, {"columns", "unique", "ordered", "allow_extra"}, "contract")
    specs = root.get("columns")
    if not isinstance(specs, dict) or not 1 <= len(specs) <= MAX_COLUMNS:
        raise InputError("columns must be a nonempty object with at most 128 names")
    cols = []
    for name, spec in specs.items():
        if not name or not name.strip() or len(name) > MAX_CELL or any(0xD800 <= ord(c) <= 0xDFFF for c in name):
            raise InputError("invalid column name")
        check_fields(spec, {"type", "required", "min", "max", "allowed", "anomaly"}, name)
        kind = spec.get("type")
        if kind not in ("text", "integer", "decimal", "boolean", "date"):
            raise InputError(f"{name}: unsupported type")
        required = spec.get("required", False)
        anomaly = spec.get("anomaly", False)
        if type(required) is not bool or type(anomaly) is not bool:
            raise InputError(f"{name}: required and anomaly must be booleans")
        numeric = kind in ("integer", "decimal")
        if anomaly and not numeric:
            raise InputError(f"{name}: anomaly requires numeric type")
        if ("min" in spec or "max" in spec) and not (numeric or kind == "date"):
            raise InputError(f"{name}: bounds require numeric or date type")
        lo = typed_constraint(spec["min"], kind, name+".min") if "min" in spec else None
        hi = typed_constraint(spec["max"], kind, name+".max") if "max" in spec else None
        if lo is not None and hi is not None and lo > hi:
            raise InputError(f"{name}: minimum exceeds maximum")
        allowed = None
        if "allowed" in spec:
            values = spec["allowed"]
            if not isinstance(values, list) or not values or len(values) > 10_000:
                raise InputError(f"{name}: allowed must contain 1–10000 strings")
            allowed = frozenset(typed_constraint(v, kind, name+".allowed") for v in values)
        cols.append(Column(name, kind, required, lo, hi, allowed, anomaly))
    kinds = {col.name: col.kind for col in cols}

    def field_lists(label, maxsize):
        rules = root.get(label, [])
        if not isinstance(rules, list) or len(rules) > 128:
            raise InputError(f"{label}: expected a list of at most 128 rules")
        result = []
        for rule in rules:
            if (not isinstance(rule, list) or not 1 <= len(rule) <= maxsize
                or any(not isinstance(s, str) or s not in kinds for s in rule)
                or len(set(rule)) != len(rule)):
                raise InputError(f"{label}: unknown, repeated or malformed field list")
            if tuple(rule) in result:
                raise InputError(f"{label}: duplicate rule")
            result.append(tuple(rule))
        return tuple(result)

    keys = field_lists("unique", 16)
    ordered = field_lists("ordered", 2)
    for rule in ordered:
        if len(rule) != 2:
            raise InputError("ordered: each rule needs exactly two fields")
        a, b = (kinds[f] for f in rule)
        if not (a == b == "date" or a in ("integer", "decimal") and b in ("integer", "decimal")):
            raise InputError("ordered: fields must both be dates or both numeric")
    allow_extra = root.get("allow_extra", False)
    if type(allow_extra) is not bool:
        raise InputError("allow_extra must be boolean")
    return Contract(tuple(cols), keys, ordered, allow_extra)


def csv_rows(raw: bytes):
    """A strict RFC-style lexer; physical line numbers include quoted newlines.

    Accept LF, CRLF and standalone CR. Preserve embedded newlines literally.
    Reject quotes inside unquoted fields and characters after closing quotes.
    """
    try:
        source = raw.decode("utf-8-sig")
    except UnicodeError as exc:
        raise InputError("CSV is not valid UTF-8") from exc
    if "\x00" in source:
        raise InputError("CSV contains a NUL byte")
    if not source:
        raise InputError("CSV is empty")
    field = []
    row = []
    state = "START"
    line = start = 1
    i = 0
    active = False

    def finish_field():
        if len(row) >= MAX_COLUMNS:
            raise InputError(f"line {start}: too many fields")
        row.append("".join(field))
        field.clear()

    def push(ch):
        field.append(ch)
        if len(field) > MAX_CELL:
            raise InputError(f"line {start}: field exceeds {MAX_CELL} characters")

    while i < len(source):
        ch = source[i]
        newline = ch in "\r\n"
        token = "\r\n" if ch == "\r" and i+1 < len(source) and source[i+1] == "\n" else ch
        i += len(token)
        if state == "QUOTED":
            if ch == '"':
                state = "CLOSED"
            else:
                for c in token:
                    push(c)
                if newline:
                    line += 1
            continue
        if state == "CLOSED" and ch == '"':
            push('"')
            state = "QUOTED"
            continue
        if newline:
            finish_field()
            yield start, row
            row = []
            line += 1
            start = line
            state = "START"
            active = False
        elif ch == ",":
            finish_field()
            state = "START"
            active = True
        elif ch == '"' and state == "START":
            state = "QUOTED"
            active = True
        elif state == "CLOSED" or ch == '"':
            raise InputError(f"line {line}: misplaced quotation mark or trailing characters")
        else:
            push(ch)
            state = "PLAIN"
            active = True
    if state == "QUOTED":
        raise InputError(f"line {start}: unterminated quoted field")
    if active or row or field:
        finish_field()
        yield start, row


def quantile(xs, numerator, denominator):
    """Exact R-7 linear interpolation on sorted Fractions."""
    index, remain = divmod((len(xs)-1)*numerator, denominator)
    if not remain:
        return xs[index]
    return xs[index] + (xs[index+1]-xs[index])*Fraction(remain, denominator)


def audit(data: bytes, contract_raw: bytes, max_examples=MAX_EXAMPLES):
    if len(data) > MAX_BYTES or len(contract_raw) > MAX_BYTES:
        raise InputError("input exceeds byte limit")
    if type(max_examples) is not int or not 0 <= max_examples <= 1000:
        raise InputError("max_examples must be an integer in 0..1000")
    contract = parse_contract(contract_raw)
    records = iter(csv_rows(data))
    _, header = next(records)
    if any(not h or not h.strip() for h in header):
        raise InputError("CSV header contains blank names")
    if len(set(header)) != len(header):
        raise InputError("CSV header contains duplicate names")
    positions = {h: i for i, h in enumerate(header)}
    needed = {col.name for col in contract.columns}
    absent = needed - set(header)
    if absent:
        raise InputError("missing columns: " + ", ".join(sorted(absent)))
    extra = set(header) - needed
    if extra and not contract.allow_extra:
        raise InputError("unexpected columns: " + ", ".join(sorted(extra)))

    issues = []
    counts = Counter()
    severities = Counter()
    bad_rows = set()
    profiles = {col.name: Counter() for col in contract.columns}
    seen = [dict() for _ in contract.keys]
    stats = defaultdict(list)
    row_count = 0
    work_per_row = len(header) + len(contract.columns) + sum(len(k) for k in contract.keys) + 2*len(contract.comparisons)

    def issue(record, line, column, code, severity, detail, value=""):
        counts[code] += 1
        severities[severity] += 1
        if severity == "error":
            bad_rows.add(record)
        if len(issues) < max_examples:
            issues.append({"record": record, "line": line, "column": column,
                           "code": code, "severity": severity, "detail": detail,
                           "value": value[:160], "value_truncated": len(value) > 160})

    for line, row in records:
        row_count += 1
        if row_count * work_per_row > MAX_WORK:
            raise InputError(f"CSV/contract combination exceeds {MAX_WORK} work units")
        if row_count > MAX_ROWS:
            raise InputError(f"CSV exceeds {MAX_ROWS} data records")
        if len(row) != len(header):
            issue(row_count, line, "", "ROW_WIDTH", "error",
                  f"expected {len(header)} fields, found {len(row)}")
            continue
        values = {}
        for col in contract.columns:
            raw = row[positions[col.name]]
            p = profiles[col.name]
            if raw in MISSING:
                p["missing"] += 1
                if col.required:
                    issue(row_count, line, col.name, "REQUIRED", "error", "empty cell")
                continue
            try:
                val = parse_value(raw, col.kind)
            except ValueError as exc:
                p["invalid_type"] += 1
                issue(row_count, line, col.name, "TYPE", "error", str(exc), raw)
                continue
            values[col.name] = val
            p["parsed"] += 1
            valid = True
            if col.minimum is not None and val < col.minimum:
                issue(row_count, line, col.name, "MIN", "error", "below minimum", raw)
                valid = False
            if col.maximum is not None and val > col.maximum:
                issue(row_count, line, col.name, "MAX", "error", "above maximum", raw)
                valid = False
            if col.allowed is not None and val not in col.allowed:
                issue(row_count, line, col.name, "ALLOWED", "error", "outside allowed set", raw)
                valid = False
            if not valid:
                p["domain_invalid"] += 1
            elif col.anomaly:
                stats[col.name].append((val, row_count, line, raw))
        for idx, key in enumerate(contract.keys):
            if not all(k in values for k in key):
                continue
            canonical = tuple(values[k] for k in key)
            if canonical in seen[idx]:
                first = seen[idx][canonical]
                issue(row_count, line, "+".join(key), "DUPLICATE", "error",
                      f"matches data record {first}")
            else:
                seen[idx][canonical] = row_count
        for a, b in contract.comparisons:
            if a in values and b in values and values[a] > values[b]:
                issue(row_count, line, f"{a} ≤ {b}", "ORDER", "error",
                      "left field exceeds right field")

    fences = {}
    for col in contract.columns:
        if not col.anomaly:
            continue
        sample = stats[col.name]
        if len(sample) < 8:
            fences[col.name] = {"n": len(sample), "status": "insufficient sample"}
            continue
        xs = sorted(v[0] for v in sample)
        q1, q3 = quantile(xs, 1, 4), quantile(xs, 3, 4)
        spread = q3-q1
        if not spread:
            fences[col.name] = {"n": len(sample), "status": "zero IQR; skipped"}
            continue
        lo, hi = q1-Fraction(3,2)*spread, q3+Fraction(3,2)*spread
        fences[col.name] = {"n": len(sample), "q1": str(q1), "q3": str(q3),
                            "lower": str(lo), "upper": str(hi), "status": "checked"}
        for val, record, line, raw in sample:
            if val < lo or val > hi:
                issue(record, line, col.name, "OUTLIER", "warning",
                      f"outside exact Tukey fences [{lo}, {hi}]; review, not error", raw)
    if not row_count:
        raise InputError("CSV has headers but no data records")
    total = sum(counts.values())
    return {
        "format": "auditlens/v1", "input_sha256": sha256(data).hexdigest(),
        "contract_sha256": sha256(contract_raw).hexdigest(),
        "records": row_count, "errors": severities["error"],
        "warnings": severities["warning"], "invalid_records": len(bad_rows),
        "valid_records": row_count-len(bad_rows), "findings": dict(sorted(counts.items())),
        "examples": issues, "omitted_examples": total-len(issues),
        "profiles": {n: {k: p[k] for k in ("parsed","missing","invalid_type","domain_invalid")}
                     for n,p in profiles.items()}, "anomaly_fences": fences,
        "passed": not severities["error"],
    }


def render_html(report):
    def e(value):
        return html.escape(str(value), quote=True)
    cards = "".join(f'<div class="metric"><span>{label}</span><strong>{e(report[key])}</strong></div>'
                    for label,key in (("Records","records"),("Valid records","valid_records"),
                                      ("Errors","errors"),("Warnings","warnings")))
    findings = "".join(f"<tr><td>{e(k)}</td><td>{e(v)}</td></tr>"
                       for k,v in report["findings"].items()) or '<tr><td colspan="2">No findings</td></tr>'
    examples = "".join("<tr>" + "".join(f"<td>{e(row[k])}</td>" for k in
                ("record","line","column","severity","code","detail","value"))+"</tr>"
                for row in report["examples"]) or '<tr><td colspan="7">No examples</td></tr>'
    profiles = "".join("<tr>"+"".join(f"<td>{e(v)}</td>" for v in
                (name,p["parsed"],p["missing"],p["invalid_type"],p["domain_invalid"]))+"</tr>"
                for name,p in report["profiles"].items())
    status = "PASS" if report["passed"] else "REVIEW REQUIRED"
    return f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>AuditLens | Evidence report</title>
<style>
*{{box-sizing:border-box}}body{{margin:0;background:#f4f6fa;color:#182b42;font:15px/1.5 system-ui,sans-serif}}
main{{max-width:1160px;margin:auto;padding:32px 20px 70px}}header{{padding:28px;border-radius:18px;background:#142b43;color:white}}
h1{{margin:0;font-size:36px}}h2{{margin:30px 0 10px}}.status{{color:#bce9d9;font-weight:700;letter-spacing:.08em}}
.metrics{{display:grid;grid-template-columns:repeat(auto-fit,minmax(125px,1fr));gap:12px;margin:18px 0}}
.metric{{border:1px solid #dbe3ea;background:white;padding:18px;border-radius:12px}}
.metric span{{display:block;color:#526579;font-size:13px}}.metric strong{{font-size:34px}}
.scroll{{overflow:auto;border:1px solid #dbe3ea;background:white;border-radius:12px}}
table{{border-collapse:collapse;width:100%;text-align:left}}td,th{{padding:12px;border-bottom:1px solid #e5eaf0;vertical-align:top;overflow-wrap:anywhere}}
th{{background:#e8eef4;font-size:12px}}td{{max-width:310px}}code{{overflow-wrap:anywhere;font-size:11px}}.caption{{color:#536676}}
</style><main><header><p class="status">{status}</p><h1>AuditLens</h1>
<p>Deterministic data quality audit • exact rules, traceable evidence</p></header>
<div class="metrics">{cards}</div>
<p class="caption">A warning is a review signal, not proof of bad data. Valid records have no hard rule errors.</p>
<h2>Finding counts</h2><div class="scroll"><table><thead><tr><th>Rule</th><th>Count</th></tr></thead><tbody>{findings}</tbody></table></div>
<h2>Field profiles</h2><div class="scroll"><table><thead><tr><th>Field</th><th>Parsed</th><th>Missing</th><th>Type failures</th><th>Domain failures</th></tr></thead><tbody>{profiles}</tbody></table></div>
<h2>Evidence</h2><p class="caption">{e(report['omitted_examples'])} additional findings omitted from examples; totals remain complete.</p>
<div class="scroll"><table><thead><tr><th>Record</th><th>Line</th><th>Field</th><th>Severity</th><th>Code</th><th>Reason</th><th>Value preview</th></tr></thead><tbody>{examples}</tbody></table></div>
<h2>Reproducibility</h2><p>CSV SHA-256: <code>{e(report['input_sha256'])}</code></p><p>Contract SHA-256: <code>{e(report['contract_sha256'])}</code></p>
</main></html>"""


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path)
    parser.add_argument("contract", type=Path)
    parser.add_argument("--json", type=Path, help="write complete machine-readable report")
    parser.add_argument("--html", type=Path, help="write standalone evidence report")
    parser.add_argument("--max-examples", type=int, default=MAX_EXAMPLES)
    args = parser.parse_args(argv)
    try:
        inputs = {args.csv.resolve(), args.contract.resolve()}
        outputs = [x.resolve() for x in (args.json,args.html) if x is not None]
        if len(set(outputs)) != len(outputs) or any(x in inputs for x in outputs):
            raise InputError("outputs must be distinct and must not overwrite inputs")
        report = audit(read_bytes(args.csv), read_bytes(args.contract), args.max_examples)
        serialized = json.dumps(report, ensure_ascii=True, sort_keys=True, indent=2)
        if args.json:
            args.json.write_text(serialized+"\n", encoding="utf-8")
        else:
            print(serialized)
        if args.html:
            args.html.write_text(render_html(report), encoding="utf-8")
        return 0 if report["passed"] else 1
    except (InputError, OSError, UnicodeError) as exc:
        print(f"auditlens: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

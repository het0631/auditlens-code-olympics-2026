# AuditLens
**A reproducible data-contract auditor that keeps evidence instead of silently cleaning data.**

Code Olympics Winter Championship 2026 · **Precision** discipline

CSV files are deceptively fragile: a missing value can become zero, a malformed quote can shift columns, and binary floating-point rounding can change boundary decisions. AuditLens checks explicitly stated rules, distinguishes provable rule failures from statistical review signals, and points reviewers to the exact source records. It returns the same report from the same input bytes and contract.

## Try it in 60 seconds

Requirements: Python **3.10+**, no dependencies, account, API key or network access. Run in the repository root.

```bash
python -m unittest discover -s tests -v
python auditlens.py examples/sensors.csv examples/contract.json --json audit.json --html audit.html
```

The second command intentionally exits **1** because the synthetic demonstration data contains errors. Open `audit.html` in a browser. See the included [sample report](examples/demo-report.html) and [machine-readable evidence](examples/demo-report.json).

**Executable build:** `python dist/auditlens.pyz examples/sensors.csv examples/contract.json --html audit.html` (same interface; pure-Python zip application).

Exit status is stable:
- **0** — no hard rule violations (warnings may exist)
- **1** — one or more hard rule violations; complete audit report is available
- **2** — malformed, over-limit or inaccessible input/output; do not treat this as a successful audit

Keep any real data and exported reports private: evidence previews may contain original values. The included sample is fictional and generated for this project.

## Example: what the demo exposes

The 15 synthetic environmental sensor records contain 5 invalid records, 8 hard findings and 1 statistical warning. A record may trigger multiple rules. For example, humidity above 100 fails an explicit domain constraint, while a high but allowed temperature triggers a statistical review signal. The latter does not make an otherwise valid record invalid.

| Rule | Findings |
|---|---:|
| Duplicate key | 1 |
| Above maximum | 2 |
| Impossible field ordering | 1 |
| Missing required value | 1 |
| Invalid type | 3 |
| Statistical outlier (warning) | 1 |

## Data contracts

```json
{
  "columns": {
    "id": {"type": "integer", "required": true},
    "value": {"type": "decimal", "min": "0", "max": "100", "anomaly": true},
    "start": {"type": "date"},
    "end": {"type": "date"}
  },
  "unique": [["id"]],
  "ordered": [["start", "end"]],
  "allow_extra": false
}
```

- Column types: `text`, `integer`, `decimal`, `boolean`, `date`. Boolean literals are exactly `true` and `false`; dates are strict Gregorian YYYY-MM-DD; numerics are finite, signed base-10 plain literals, without exponent/whitespace. Integer and decimal components are limited to 100 digits.
- Header names are exact, not normalized. All declared columns must exist. Extra headers are rejected unless explicitly allowed. Empty strings are missing; whitespace and strings like "NA" are not silently converted.
- `required` makes a missing cell an error. `min` and `max` are inclusive and apply to dates and numerics. `allowed` is an optional list of typed literal strings. Numeric constraints must be expressed as strings to avoid accidental JSON float conversion.
- `unique` is a list of one- or multi-field keys. The first parsed complete key is retained; subsequent duplicates cite its logical record number. Missing / unparseable key parts are skipped. Typed aliases such as 1 and 1.00 compare exactly equal for a decimal key.
- `ordered` specifies pairs for which left must be less than or equal to right; applicable to dates or numeric pairs. Missing/unparseable operands skip the comparison.
- `anomaly` enables a **warning** only. For at least 8 domain-valid numeric values, exact quartiles use linear interpolation (R-7) and classify observations outside Q1 − 1.5×IQR and Q3 + 1.5×IQR. A zero IQR or smaller sample skips the rule explicitly. No warning is a claim that a value is incorrect.

## Design decisions for Precision

```
CSV bytes ───────> Strict CSV lexer ──> Record + physical start line ──┐
Contract bytes ──> Strict JSON schema ─> Typed rule definitions ──────┼─> Exact audit
                                                                       ├─> JSON evidence
                                                                       └─> Escaped HTML report
```

1. **A strict lexer rather than silent CSV coercion.** UTF-8 (optional BOM), escaped quotes, quoted commas and multiline cells, LF/CR/CRLF are supported. Malformed quotation, NUL and invalid UTF-8 fail closed. Row width mismatches are findings rather than accidental truncation. Header-level problems reject the input.
2. **Exact arithmetic.** Python's arbitrary-precision integers and rational numbers make bounds, comparisons, duplicate keys and quantile interpolation independent of binary-float rounding. Dates are parsed using Python's Gregorian calendar.
3. **Evidence, not destructive cleanup.** Logical records start at 1 after the header, and the physical line locates the record in the input file. Counts remain complete even if evidence previews are capped. Source data is never altered. SHA-256 hashes identify the exact data and contract used.
4. **Explicit refusal and bounded processing.** Each file is capped at 8 MiB, 100,000 data records, 128 fields, 16,384 characters per field, and a combined million work units for record/contract validation. Contracts permit up to 128 unique and 128 ordering rules, with maximum key width 16. These are practical safeguards, not a streaming big-data engine. Evidence examples default to 100 and can be set from 0 to 1,000.
5. **No hidden network or model dependency.** The tool is deterministic and local. The standalone HTML report escapes all values, does not execute JavaScript, and does not make external requests.

## Verification

One command runs the full tests:

```bash
python -m unittest discover -s tests -v
```

The tests cover:

- Randomized round-trips with the independent Python CSV writer (180 deterministic cases), malformed quote cases, escaped commas/quotes, embedded CRLF and physical line evidence.
- Invalid UTF-8, NUL, empty files, fields/row/work limits, duplicate/missing/extra headers and invalid contracts, including duplicate JSON properties.
- Exact long decimal inequalities and typed keys, invalid numeric forms, leap years, inclusive bounds, missing values, domain constraints, cross-field rules, statistical warning thresholds and zero-IQR handling.
- Bounded example retention, complete findings, deterministic hashes, HTML escaping, no input overwrite, and CLI process exit codes.
- A 20,000-record deterministic dataset with unique IDs and exact numeric bounds.

Tests were run locally on Python 3.12.16. The sample report was generated from the included contract and CSV rather than hand-authored.

## Limitations

- CSV only (comma delimiter, UTF-8); no Excel workbooks, dialect detection, schema inference, fuzzy matching, data repairs or database integration.
- Uniqueness, cross-field comparisons and anomaly detection run only on values that meet the parsing prerequisites stated above. A syntactically valid but domain-invalid value can still participate in a key or ordered rule.
- Outliers are exploratory, univariate and sensitive to ties or skew; not a fraud detector or an inferential hypothesis test.
- Field profiles exclude structurally mismatched rows. Record-level totals include them.
- HTML previews are capped and values are shortened; see the JSON flag `value_truncated` and original CSV for complete evidence.
- Very wide or large combinations can be intentionally refused by the work budget. Processing is memory-bound within caps; no absolute memory/performance guarantee for adversarial datasets.
- Output writing is not transactional. If an output fails, the CLI returns 2; disregard any partial output. Do not point output at a hard link to an input.

## AI collaboration disclosure

ChatGPT assisted extensively with initial design, implementation, tests, debugging, documentation and the synthetic demo during the competition's permitted build window. The submission is not represented as unaided human-written code. All runtime validation, test inputs and demonstration results are deterministic, and the project does not call an AI service. The entrant must review the code and be able to explain its behavior, limits and design tradeoffs before submitting.

All project code was newly developed for the event. No prior project repository was reused. No third-party runtime packages or private data are included. No license is added; the competition rules allow participants to retain rights.

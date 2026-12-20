"""The tests assert independent expected outcomes, not snapshots of implementation."""
import csv
from fractions import Fraction
import io
import json
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from auditlens import audit, csv_rows, parse_contract, parse_value, quantile, render_html, InputError


def contract(columns, **kwargs):
    return json.dumps({"columns": columns, **kwargs}).encode()


def col(kind="text", **kwargs):
    return {"type": kind, **kwargs}


class CSVTests(unittest.TestCase):
    def test_quoted_multiline_and_line_numbers(self):
        self.assertEqual(list(csv_rows(b'a,b\r\n"x,\r\ny","a""b"\r\n1,2')),
                         [(1, ["a","b"]), (2,["x,\r\ny",'a"b']), (4,["1","2"])])
    def test_empty_and_trailing_fields(self):
        self.assertEqual(list(csv_rows(b"a,b\n,\nlast,")),
                         [(1,["a","b"]),(2,["",""]),(3,["last",""])])
    def test_bom_and_standalone_cr(self):
        self.assertEqual(list(csv_rows(b"\xef\xbb\xbfa\r1\r")), [(1,["a"]),(2,["1"])])
    def test_bad_quoting(self):
        for data in (b'a\n"bad', b'a\nb"ad', b'a\n"x" ', b'a\n"x"z'):
            with self.subTest(data=data), self.assertRaises(InputError):
                list(csv_rows(data))
    def test_invalid_bytes(self):
        for data in (b"",b"a\n\xff",b"a\n\x00"):
            with self.subTest(data=data), self.assertRaises(InputError):
                list(csv_rows(data))
    def test_cell_limit(self):
        with patch("auditlens.MAX_CELL", 3):
            self.assertEqual(list(csv_rows(b"a\n123")),[(1,["a"]),(2,["123"])])
            with self.assertRaises(InputError):
                list(csv_rows(b"a\n1234"))
    def test_column_limit(self):
        with patch("auditlens.MAX_COLUMNS", 2), self.assertRaises(InputError):
            list(csv_rows(b"a,b,c"))
    def test_random_round_trip_against_stdlib(self):
        rng = random.Random(42)
        alphabet = ['a', ',', '"', '\r', '\n', '漢', ' ', '0']
        for _ in range(180):
            expected = [["".join(rng.choice(alphabet) for _ in range(rng.randrange(12)))
                         for _ in range(rng.randrange(1,7))] for _ in range(rng.randrange(1,8))]
            out = io.StringIO(newline="")
            csv.writer(out, lineterminator="\r\n").writerows(expected)
            actual = [row for _,row in csv_rows(out.getvalue().encode())]
            self.assertEqual(actual, expected)
    def test_random_malformed_quotes(self):
        rng = random.Random(9)
        for _ in range(60):
            junk = "".join(rng.choice("xyz,012") for _ in range(20)).encode()
            with self.assertRaises(InputError):
                list(csv_rows(b'a\n"' + junk))


class ContractTests(unittest.TestCase):
    def test_duplicate_json_keys(self):
        with self.assertRaises(InputError):
            parse_contract(b'{"columns":{"a":{"type":"text","type":"date"}}}')
    def test_json_nan_and_invalid_byte(self):
        for raw in (b'{"columns":NaN}', b'\xff'):
            with self.assertRaises(InputError):
                parse_contract(raw)
    def test_non_object(self):
        for value in (None, [], 2, "x"):
            with self.assertRaises(InputError):
                parse_contract(json.dumps(value).encode())
    def test_unknown_fields(self):
        for spec in ({"type":"text","requried":True}, {"type":"wrong"}):
            with self.assertRaises(InputError):
                parse_contract(contract({"a":spec}))
    def test_strict_boolean_settings(self):
        with self.assertRaises(InputError):
            parse_contract(contract({"a":col(required=1)}))
    def test_invalid_bounds(self):
        for spec in (col("decimal",min="2",max="1"),col("decimal",min=2),col("text",min="a")):
            with self.assertRaises(InputError):
                parse_contract(contract({"a":spec}))
    def test_invalid_rules(self):
        for rules in ({"unique":[["missing"]]}, {"unique":[["a","a"]]},
                      {"unique":[["a"],["a"]]}, {"ordered":[["a"]]},
                      {"ordered":[["a","b"]]}, {"unique":[[{}]]}):
            with self.subTest(rules=rules), self.assertRaises(InputError):
                parse_contract(contract({"a":col(),"b":col()},**rules))
    def test_anomaly_requires_numeric(self):
        with self.assertRaises(InputError):
            parse_contract(contract({"a":col(anomaly=True)}))
    def test_allow_extra_boolean(self):
        with self.assertRaises(InputError):
            parse_contract(contract({"a":col()},allow_extra="yes"))


class ValueTests(unittest.TestCase):
    def test_exact_decimal(self):
        self.assertEqual(parse_value("0.1000000000000000000000001","decimal"),
                         Fraction(1000000000000000000000001,10**25))
        self.assertEqual(parse_value("+.50","decimal"),Fraction(1,2))
    def test_numeric_aliases(self):
        self.assertEqual(parse_value("+001","integer"),parse_value("1.0","decimal"))
    def test_forbidden_numeric_forms(self):
        for raw in ("NaN","Infinity","1e3"," 1","1 ","1_000","１","." ,"1." ,"1"*101):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                parse_value(raw,"decimal")
    def test_leap_year(self):
        self.assertEqual(str(parse_value("2000-02-29","date")),"2000-02-29")
        for raw in ("1900-02-29","2026-02-30","20261201","2026-1-01","0000-01-01"):
            with self.assertRaises(ValueError):
                parse_value(raw,"date")
    def test_boolean(self):
        self.assertIs(parse_value("false","boolean"),False)
        with self.assertRaises(ValueError):
            parse_value("False","boolean")
    def test_exact_quantile(self):
        xs=[Fraction(x) for x in (0,1,2,3)]
        self.assertEqual(quantile(xs,1,4),Fraction(3,4))
        self.assertEqual(quantile(xs,3,4),Fraction(9,4))


class AuditTests(unittest.TestCase):
    def test_pass(self):
        r=audit(b"a,b\n1,2024-02-29\n2,2024-03-01",
                contract({"a":col("integer"),"b":col("date")}))
        self.assertTrue(r["passed"])
        self.assertEqual((r["valid_records"],r["errors"]),(2,0))
    def test_width_and_missing_not_double_counted(self):
        r=audit(b"a,b\n1\n,not-an-int\n2,3",
                contract({"a":col("integer",required=True),"b":col("integer")}))
        self.assertEqual(r["findings"],{"ROW_WIDTH":1,"REQUIRED":1,"TYPE":1})
        self.assertEqual((r["invalid_records"],r["valid_records"]),(2,1))
    def test_domain_inclusive_exact(self):
        r=audit(b"a\n0.1\n0.2\n0.10000000000000000000000001\n0.20000000000000000000000001",
                contract({"a":col("decimal",min="0.1",max="0.2")}))
        self.assertEqual(r["findings"],{"MAX":1})
    def test_numeric_unique_and_composite(self):
        r=audit(b"a,b\n1,x\n1.00,y\n+01.0,x\n,x",
                contract({"a":col("decimal"),"b":col()},unique=[["a","b"]]))
        self.assertEqual(r["findings"],{"DUPLICATE":1})
        self.assertIn("record 1",r["examples"][0]["detail"])
    def test_typed_allowed(self):
        r=audit(b"a\n1.00\n2\n3",contract({"a":col("decimal",allowed=["1","2.0"])}))
        self.assertEqual(r["findings"],{"ALLOWED":1})
    def test_cross_field_comparison(self):
        r=audit(b"start,end\n2024-01-01,2024-01-01\n2024-01-02,2024-01-01\n,2024-01-01",
                contract({"start":col("date"),"end":col("date")},ordered=[["start","end"]]))
        self.assertEqual(r["findings"],{"ORDER":1})
    def test_outlier_warning_not_invalid(self):
        data=b"a\n0\n1\n2\n3\n4\n5\n6\n100"
        r=audit(data,contract({"a":col("decimal",anomaly=True)}))
        self.assertEqual(r["findings"],{"OUTLIER":1})
        self.assertEqual(r["anomaly_fences"]["a"]["q1"],"7/4")
        self.assertEqual(r["anomaly_fences"]["a"]["q3"],"21/4")
        self.assertTrue(r["passed"])
    def test_insufficient_and_zero_iqr(self):
        for raw,status in ((b"a\n1\n2","insufficient sample"),
                           (b"a\n1\n1\n1\n1\n1\n1\n1\n99","zero IQR; skipped")):
            r=audit(raw,contract({"a":col("decimal",anomaly=True)}))
            self.assertEqual(r["anomaly_fences"]["a"]["status"],status)
            self.assertEqual(r["warnings"],0)
    def test_anomaly_excludes_domain_invalid(self):
        raw=b"a\n0\n1\n2\n3\n4\n5\n6\n100"
        r=audit(raw,contract({"a":col("decimal",anomaly=True,max="10")}))
        self.assertEqual(r["anomaly_fences"]["a"]["n"],7)
        self.assertEqual(r["findings"],{"MAX":1})
    def test_header_errors(self):
        for raw in (b"a,a\n1,2",b"b\n1",b"a,\n1,2",b"a,b\n1,2",b"a\n"):
            with self.subTest(raw=raw), self.assertRaises(InputError):
                audit(raw,contract({"a":col()}))
    def test_extra_column_allowed(self):
        r=audit(b"a,b\n1,2",contract({"a":col()},allow_extra=True))
        self.assertTrue(r["passed"])
    def test_evidence_cap_and_exact_totals(self):
        raw=b"a\n"+b"bad\n"*300
        r=audit(raw,contract({"a":col("integer")}),max_examples=3)
        self.assertEqual((r["errors"],len(r["examples"]),r["omitted_examples"]),(300,3,297))
        self.assertEqual(r["invalid_records"],300)
    def test_zero_examples(self):
        r=audit(b"a\nbad",contract({"a":col("integer")}),0)
        self.assertEqual(r["examples"],[])
        self.assertEqual(r["omitted_examples"],1)
    def test_work_limits(self):
        with patch("auditlens.MAX_WORK",3):
            with self.assertRaises(InputError):
                audit(b"a\n1\n2",contract({"a":col()}))
        with patch("auditlens.MAX_ROWS", 1):
            with self.assertRaises(InputError):
                audit(b"a\n1\n2",contract({"a":col()}))
    def test_repeatable_and_hash_sensitive(self):
        c=contract({"a":col()})
        a=audit(b"a\n1",c)
        self.assertEqual(a,audit(b"a\n1",c))
        self.assertNotEqual(a["input_sha256"],audit(b"a\n2",c)["input_sha256"])
    def test_html_escaping(self):
        r=audit(b"a\n<script>alert(1)</script>",contract({"a":col("integer")}))
        result=render_html(r)
        self.assertNotIn("<script>",result)
        self.assertIn("&lt;script&gt;",result)
    def test_large_deterministic_input(self):
        rows=20_000
        raw=("id,x\n"+"".join(f"{i},{i%10}\n" for i in range(rows))).encode()
        r=audit(raw,contract({"id":col("integer"),"x":col("integer",min="0",max="9")},unique=[["id"]]))
        self.assertEqual(r["valid_records"],rows)
        self.assertTrue(r["passed"])


class CLITests(unittest.TestCase):
    def run_cli(self,*args):
        return subprocess.run([sys.executable,str(Path(__file__).resolve().parents[1]/"auditlens.py"),*map(str,args)],
                              capture_output=True,text=True)
    def test_exit_codes_and_outputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); data=root/"x.csv"; c=root/"c.json"; out=root/"report.json"; h=root/"report.html"
            c.write_bytes(contract({"a":col("integer")}))
            data.write_bytes(b"a\n1")
            self.assertEqual(self.run_cli(data,c,"--json",out,"--html",h).returncode,0)
            self.assertTrue(json.loads(out.read_text())["passed"])
            self.assertIn("AuditLens",h.read_text())
            data.write_bytes(b"a\nbad")
            self.assertEqual(self.run_cli(data,c).returncode,1)
            data.write_bytes(b'a\n"malformed')
            result=self.run_cli(data,c)
            self.assertEqual(result.returncode,2)
            self.assertNotIn("Traceback",result.stderr)
    def test_refuse_overwrite_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); data=root/"x"; c=root/"c"
            data.write_bytes(b"a\n1"); c.write_bytes(contract({"a":col()}))
            self.assertEqual(self.run_cli(data,c,"--json",data).returncode,2)
            self.assertEqual(data.read_bytes(),b"a\n1")
    def test_bad_path(self):
        self.assertEqual(self.run_cli("missing.csv","missing.json").returncode,2)


if __name__ == "__main__":
    unittest.main()

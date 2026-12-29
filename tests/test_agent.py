import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from agent import Ledger, load_demo_receipts, parse_receipt

SAMPLES = os.path.join(os.path.dirname(__file__), "..", "samples")


def test_parse_indonesian_receipt():
    r = parse_receipt("1", "grab.txt",
                      "Grab\n26 Desember 2026\nTrip kantor\nTotal Rp48.500")
    assert r.merchant == "Grab"
    assert r.when == "2026-12-26"
    assert r.amount == 48500 and r.currency == "IDR"
    assert r.category == "transport"


def test_parse_usd_and_warranty():
    r = parse_receipt("2", "kb.txt",
                      "Keychron\n12 November 2026\nTotal Rp1.250.000\n"
                      "Garansi 1 tahun, warranty until 12 November 2027")
    assert r.amount == 1250000
    assert r.warranty_until == "2027-11-12"


def test_demo_ledger_answers():
    ledger = Ledger(load_demo_receipts(SAMPLES))
    assert ledger.summary()["duplicates"] == 1
    a = ledger.answer("How much did I spend on transport in December 2026?")
    assert "Rp148.500" in a["answer"], a
    assert a["citations"]
    d = ledger.answer("Any duplicates?")
    assert "duplicate" in d["answer"]
    w = ledger.answer("Which warranties do I have?")
    assert "2027-11-12" in w["answer"]
    b = ledger.answer("What was my biggest receipt?")
    assert "Keychron" in b["answer"]


def test_csv():
    csv = Ledger(load_demo_receipts(SAMPLES)).to_csv()
    assert csv.startswith("date,merchant,category")
    assert "Grab" in csv

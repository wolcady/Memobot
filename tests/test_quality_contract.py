"""quality.state vs reason codes: one contract for engine, API, schema and UI."""
import json
import re
from pathlib import Path

import jsonschema

from data_agent import common as C
from data_agent.schema_gen import build
from data_agent.view import symbol_view

from .helpers import BASE, IV, SYM, Feed, candle, drive_bar, prepared_engine, ws_kline

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = json.loads((ROOT / "schema" / "data_packet.schema.json").read_text(encoding="utf-8"))


def check_quality(q):
    assert q["state"] in C.STATES, q
    assert set(q["reason_codes"]) <= set(C.REASON_CODES), q
    assert q["state"] not in q["reason_codes"]


def test_schema_file_is_generated_from_code_constants():
    assert SCHEMA == build()
    assert SCHEMA["properties"]["quality"]["properties"]["state"]["enum"] == list(C.STATES)
    assert C.SOURCE_UNAVAILABLE not in C.STATES and C.SOURCE_UNAVAILABLE in C.REASON_CODES


def test_network_outage_is_state_stale_with_reason_source_unavailable_even_while_warming():
    f = Feed()
    eng = prepared_engine(f, BASE - IV)
    eng.syms[SYM].backfill_done = False                   # still warming up
    eng.process(f.rec("sys.ws_state", {"conn": "market", "state": "down", "detail": "x"}, BASE, symbol=None))
    q = eng.health(eng.syms[SYM], BASE + 1)
    check_quality(q)
    assert q["state"] == C.STALE and C.SOURCE_UNAVAILABLE in q["reason_codes"]
    v = symbol_view(eng, SYM, BASE + 1)                    # API view uses the same split
    check_quality(v["quality"])
    assert v["quality"]["state"] == C.STALE and "SOURCE_UNAVAILABLE" in v["quality"]["reason_codes"]


def test_every_emitted_packet_follows_the_contract_and_schema():
    f = Feed()
    eng = prepared_engine(f, BASE - IV)
    out = drive_bar(f, eng, BASE, until=BASE + IV)
    out += eng.process(f.rec("ws.kline", ws_kline(candle(BASE)), BASE + IV + 100))
    out += eng.tick(BASE + IV + 5000)
    from .helpers import rest_row
    out += eng.process(f.rec("rest.klines", [rest_row(candle(BASE, close="100.5", h="100.5"))], BASE + IV + 9000))
    out += eng.process(f.rec("sys.ws_state", {"conn": "public", "state": "down", "detail": "y"}, BASE + IV + 10_000,
                             symbol=None))
    out += eng.tick(BASE + IV + 12_000)
    kinds = {p["event_type"] for p in out}
    assert {"bar_closed", "data_correction", "health_update"} <= kinds
    for p in out:
        check_quality(p["quality"])
        jsonschema.validate(json.loads(C.dumps(p)), SCHEMA)
        for name, fe in (p.get("features") or {}).items():
            assert fe["reason"] is None or fe["reason"] in C.REASON_CODES, (name, fe["reason"])


def test_ui_uses_the_same_state_list():
    html = (ROOT / "ui" / "index.html").read_text(encoding="utf-8")
    m = re.search(r"const STATES\s*=\s*(\[[^\]]*\])", html)
    assert m, "ui/index.html must declare const STATES"
    assert json.loads(m.group(1)) == list(C.STATES)
    assert "SOURCE_UNAVAILABLE" not in m.group(1)

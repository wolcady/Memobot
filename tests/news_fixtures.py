"""SYNTHETIC TEST FIXTURES ONLY.  Structures mirror the real feeds checked during development
(SEC RSS 2.0 with dc namespace, BLS Atom, Ethereum Foundation RSS 2.0, Bitcoin Core RSS 2.0,
BLS iCalendar with US-Eastern VTIMEZONE, FOMC calendar page).  Titles and texts are invented
for tests and must never be shown as real news."""
from __future__ import annotations

import json

from data_agent.normalize import Rec


def rss(items, title="FIXTURE feed", ns='xmlns:dc="http://purl.org/dc/elements/1.1/"'):
    body = "".join(
        f"<item><title><![CDATA[{t}]]></title><link>{l}</link><guid isPermaLink=\"false\">{g}</guid>"
        f"<pubDate>{d}</pubDate><description><![CDATA[{s}]]></description>"
        + "".join(f"<category>{c}</category>" for c in cats) + "<dc:creator> </dc:creator></item>"
        for (t, l, g, d, s, cats) in items)
    return (f'<?xml version="1.0" encoding="utf-8"?><rss {ns} version="2.0"><channel><title>{title}</title>'
            f"<link>https://example.invalid/</link>{body}</channel></rss>").encode()


def atom(entries, title="FIXTURE atom"):
    body = "".join(
        f'<entry><title>{t}</title><link rel="alternate" href="{l}"/><id>{i}</id><published>{p}</published>'
        f"<updated>{u}</updated><content type=\"html\">{c}</content></entry>" for (t, l, i, p, u, c) in entries)
    return (f'<?xml version="1.0" encoding="utf-8"?><feed xmlns="http://www.w3.org/2005/Atom"><title>{title}</title>'
            f"{body}</feed>").encode()


RDF = b"""<?xml version="1.0"?><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
xmlns="http://purl.org/rss/1.0/" xmlns:dc="http://purl.org/dc/elements/1.1/"><channel rdf:about="x"><title>FIXTURE rdf</title></channel>
<item rdf:about="https://example.invalid/a"><title>FIXTURE RDF item about Bitcoin</title><link>https://example.invalid/a</link>
<dc:date>2026-11-20T15:00:00Z</dc:date><description>text</description></item></rdf:RDF>"""

HTML_ERROR = b"<!DOCTYPE html><html><head><title>503 Service Unavailable</title></head><body>Try later</body></html>"
MALFORMED = b'<?xml version="1.0"?><rss version="2.0"><channel><title>x</title><item><title>broken</item></channel>'
XXE = (b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x SYSTEM "file:///etc/passwd">]>'
       b'<rss version="2.0"><channel><title>&x;</title></channel></rss>')

ICS = """BEGIN:VCALENDAR\r
VERSION:2.0\r
PRODID:-//FIXTURE//BLS-like//EN\r
X-WR-TIMEZONE:US-Eastern\r
BEGIN:VTIMEZONE\r
TZID:US-Eastern\r
BEGIN:DAYLIGHT\r
TZOFFSETFROM:-0500\r
TZOFFSETTO:-0400\r
DTSTART:20070311T020000\r
RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=2SU\r
END:DAYLIGHT\r
BEGIN:STANDARD\r
TZOFFSETFROM:-0400\r
TZOFFSETTO:-0500\r
DTSTART:20071104T020000\r
RRULE:FREQ=YEARLY;BYMONTH=11;BYDAY=1SU\r
END:STANDARD\r
END:VTIMEZONE\r
BEGIN:VEVENT\r
DTSTART;TZID=US-Eastern:20260113T083000\r
DURATION:PT0M\r
SUMMARY:Consumer Price Index for December 2025\r
UID:fixture-cpi-2026-01\r
END:VEVENT\r
BEGIN:VEVENT\r
DTSTART;TZID=US-Eastern:20260310T083000\r
DURATION:PT0M\r
SUMMARY:Consumer Price Index for February 2026\r
UID:fixture-cpi-2026-03\r
END:VEVENT\r
BEGIN:VEVENT\r
DTSTART;TZID=US-Eastern:20261204T083000\r
DURATION:PT0M\r
SUMMARY:The Employment Situation for November\r
UID:fixture-empsit-2026-12\r
END:VEVENT\r
BEGIN:VEVENT\r
DTSTART;VALUE=DATE:20261215\r
SUMMARY:Producer Price Index for November 2026\r
UID:fixture-ppi-date-only\r
END:VEVENT\r
BEGIN:VEVENT\r
DTSTART;TZID=US-Eastern:20261203T100000\r
SUMMARY:Metropolitan Area Employment and Unemployment\r
UID:fixture-irrelevant\r
END:VEVENT\r
END:VCALENDAR\r
""".encode()

FOMC = b"""<html><body><h4>2026 FOMC Meetings</h4>
<div><strong>January</strong><div>27-28</div></div>
<div><strong>March</strong><div>17-18*</div></div>
<div><strong>Apr/May</strong><div>30-1</div></div>
<div><strong>December</strong><div>8-9*</div></div>
<h4>2027 FOMC Meetings</h4><div><strong>January</strong><div>26-27</div></div>
<p>* Meeting associated with a Summary of Economic Projections.</p></body></html>"""

BINANCE_PAGE = b"""<html><body><a href="/en/support/announcement/detail/0123456789abcdef0123456789abcdef">
Binance Will Perform Spot Trading System Maintenance (2026-12-01)</a>
<a href="/en/support/announcement/detail/fedcba9876543210fedcba9876543210">Binance Futures Will Update the
Tick Size of USD\xe2\x93\x88-M BTCUSDT and ETHUSDT Perpetual Contracts (2026-12-03)</a>
<a href="/en/support/announcement/detail/00112233445566778899aabbccddeeff">Binance Will Delist USD\xe2\x93\x88-M
FOOUSDT Perpetual Contract (2026-12-05)</a></body></html>"""


class Clock:
    def __init__(self, start_seq=1):
        self.seq = start_seq - 1

    def fetch(self, source_id, body: bytes | None, recv_ms, http_status=200, failure=None, headers=None):
        self.seq += 1
        p = {"source_id": source_id, "url": "fixture://" + source_id, "http_status": http_status,
             "headers": headers or {}, "latency_ms": 12}
        if failure:
            p["failure"] = failure
            p.pop("http_status")
        elif body is not None:
            import hashlib
            p["body"] = body.decode("utf-8")
            p["body_sha256"] = hashlib.sha256(body).hexdigest()
        return Rec(self.seq, "news", "news.fetch", None, recv_ms, payload=p, payload_text=json.dumps(p))

    def analysis(self, payload, recv_ms):
        self.seq += 1
        return Rec(self.seq, "news", "news.analysis", None, recv_ms, payload=payload, payload_text=json.dumps(payload))


def ok_all(engine, clock, recv_ms, except_ids=()):
    """Mark every required source as checked successfully with an empty feed (fixture)."""
    empty = rss([])
    out = []
    for sid in {s for v in vars(engine.cfg.news.required_sources).values() for s in v}:
        if sid in except_ids:
            continue
        if sid == "fomc_calendar":
            out += engine.process(clock.fetch(sid, FOMC, recv_ms))
        elif sid == "bls_calendar":
            out += engine.process(clock.fetch(sid, ICS, recv_ms))
        elif sid == "binance_announcements":
            out += engine.process(clock.fetch(sid, BINANCE_PAGE, recv_ms))
        elif sid == "tether_news":
            out += engine.process(clock.fetch(sid, b'<html><a href="/news/fixture-tether-corporate-update/">'
                                                   b"Fixture Tether corporate update article</a></html>", recv_ms))
        else:
            out += engine.process(clock.fetch(sid, empty, recv_ms))
    return out

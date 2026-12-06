"""Parsers: RSS 2.0 / RSS 1.0 (RDF) / Atom, iCalendar, FOMC calendar page, keyless listing pages.

Safety: XML with a DOCTYPE or ENTITY declaration is rejected before parsing (no entity
expansion, no external entity resolution); defusedxml is used when installed.  HTML error
pages are never accepted as feeds.  External text is treated as data only.
"""
from __future__ import annotations

import calendar as _cal
import html
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_tz
from html.parser import HTMLParser
from zoneinfo import ZoneInfo

try:                                              # optional hardening library
    from defusedxml import ElementTree as SafeET  # type: ignore
except ImportError:                               # pragma: no cover
    SafeET = None
import xml.etree.ElementTree as ET

NY = ZoneInfo("America/New_York")
TZ_ALIASES = {"US-Eastern": "America/New_York", "US/Eastern": "America/New_York", "Eastern": "America/New_York"}


class ParseError(Exception):
    """kind: html_page | unsafe_xml | malformed_xml | not_a_feed | empty | bad_calendar | no_content"""

    def __init__(self, kind: str, detail: str):
        super().__init__(f"{kind}: {detail}")
        self.kind, self.detail = kind, detail


@dataclass
class TimeValue:
    ms: int | None
    precision: str                  # second | minute | day | none
    raw: str | None = None
    note: str | None = None

    def to_dict(self):
        return {"ms": self.ms, "precision": self.precision, "raw": self.raw, "note": self.note}


@dataclass
class FeedItem:
    guid: str | None
    link: str | None
    title: str
    summary: str
    published: TimeValue
    updated: TimeValue
    categories: list = field(default_factory=list)
    authors: list = field(default_factory=list)
    extra: dict = field(default_factory=dict)


# ------------------------------------------------------------------ helpers
def strip_html(s: str | None) -> str:
    if not s:
        return ""
    s = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", s)
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"\s+", " ", html.unescape(s)).strip()


def looks_like_html(body: bytes | str) -> bool:
    b = body if isinstance(body, str) else body[:4096].decode("utf-8", "replace")
    head = b[:2048].lstrip().lower()
    return head.startswith("<!doctype html") or head.startswith("<html") or "<html" in head[:600] or \
        ("<body" in head and "<rss" not in head and "<feed" not in head)


def parse_time(raw: str | None) -> TimeValue:
    """RFC 822 (RSS) or ISO 8601 (Atom).  Missing/unparseable -> ms=None, never invented."""
    if raw is None or not str(raw).strip():
        return TimeValue(None, "none", None)
    s = str(raw).strip()
    t = parsedate_tz(s)
    if t is not None:
        ts = _cal.timegm(t[:9]) - (t[9] or 0)
        ms = ts * 1000
        note = "time is exactly 00:00:00; source may publish day precision only" if t[3:6] == (0, 0, 0) else None
        return TimeValue(ms, "second", s, note)
    try:
        iso = s.replace("Z", "+00:00")
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", iso):
            d = date.fromisoformat(iso)
            return TimeValue(_cal.timegm(d.timetuple()) * 1000, "day", s, "date only")
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            return TimeValue(None, "none", s, "timestamp without zone; not interpreted")
        return TimeValue(int(dt.timestamp() * 1000), "second", s)
    except ValueError:
        return TimeValue(None, "none", s, "unparseable")


def _safe_root(body: bytes):
    if looks_like_html(body):
        raise ParseError("html_page", "response is an HTML page, not a feed")
    head = body[:4096].decode("utf-8", "replace")
    if re.search(r"<!DOCTYPE|<!ENTITY", head, re.I) or b"<!ENTITY" in body:
        raise ParseError("unsafe_xml", "DOCTYPE/ENTITY declarations are not accepted")
    try:
        return (SafeET or ET).fromstring(body)
    except Exception as e:                       # ParseError, defusedxml exceptions
        raise ParseError("malformed_xml", f"{type(e).__name__}: {e}") from e


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _child(el, *names):
    for c in el:
        if _local(c.tag) in names:
            return c
    return None


def _text(el, *names) -> str | None:
    c = _child(el, *names)
    if c is None:
        return None
    return "".join(c.itertext()).strip() or None


# ------------------------------------------------------------------- feeds
def parse_feed(body: bytes) -> tuple[str, str, list[FeedItem]]:
    """Returns (format, channel_title, items).  Raises ParseError."""
    root = _safe_root(body)
    tag = _local(root.tag).lower()
    items: list[FeedItem] = []
    if tag == "rss":
        ch = _child(root, "channel")
        if ch is None:
            raise ParseError("not_a_feed", "<rss> without <channel>")
        title = _text(ch, "title") or ""
        for it in ch:
            if _local(it.tag) == "item":
                items.append(_rss_item(it))
        return "rss2", title, items
    if tag == "rdf":
        ch = _child(root, "channel")
        title = _text(ch, "title") if ch is not None else ""
        for it in root:
            if _local(it.tag) == "item":
                items.append(_rss_item(it))
        return "rss1", title or "", items
    if tag == "feed":
        title = _text(root, "title") or ""
        for e in root:
            if _local(e.tag) == "entry":
                items.append(_atom_entry(e))
        return "atom", title, items
    raise ParseError("not_a_feed", f"root element <{tag}> is not rss/rdf/feed")


def _rss_item(it) -> FeedItem:
    guid = _text(it, "guid")
    link = _text(it, "link")
    pub = _text(it, "pubDate") or _text(it, "date")          # dc:date in RSS 1.0
    upd = _text(it, "updated")                                 # atom:updated (Cointelegraph)
    cats = [("".join(c.itertext()).strip()) for c in it if _local(c.tag) == "category"]
    authors = [("".join(c.itertext()).strip()) for c in it if _local(c.tag) in ("creator", "author")]
    summary = strip_html(_text(it, "description") or _text(it, "encoded") or "")
    return FeedItem(guid, link, strip_html(_text(it, "title") or ""), summary[:4000], parse_time(pub),
                    parse_time(upd), [c for c in cats if c], [a for a in authors if a])


def _atom_entry(e) -> FeedItem:
    link = None
    for c in e:
        if _local(c.tag) == "link" and c.get("rel", "alternate") == "alternate" and c.get("href"):
            link = c.get("href")
            break
    cats = [c.get("term") or "".join(c.itertext()).strip() for c in e if _local(c.tag) == "category"]
    authors = [(_text(c, "name") or "") for c in e if _local(c.tag) == "author"]
    summary = strip_html(_text(e, "summary") or _text(e, "content") or "")
    return FeedItem(_text(e, "id"), link, strip_html(_text(e, "title") or ""), summary[:4000],
                    parse_time(_text(e, "published")), parse_time(_text(e, "updated")),
                    [c for c in cats if c], [a for a in authors if a])


# ---------------------------------------------------------------- calendars
@dataclass
class CalendarEntry:
    key: str                       # stable id within the source
    title: str
    start: TimeValue               # planned time (UTC ms) with precision
    end: TimeValue
    local_time: str | None         # e.g. "2026-12-10 08:30 America/New_York"
    attrs: dict = field(default_factory=dict)


def _unfold(text: str) -> list[str]:
    out = []
    for line in text.replace("\r\n", "\n").split("\n"):
        if line[:1] in (" ", "\t") and out:
            out[-1] += line[1:]
        else:
            out.append(line)
    return out


def parse_ics(body: bytes) -> list[CalendarEntry]:
    text = body.decode("utf-8", "replace")
    if looks_like_html(text):
        raise ParseError("html_page", "calendar URL returned HTML")
    if "BEGIN:VCALENDAR" not in text:
        raise ParseError("bad_calendar", "no VCALENDAR")
    out, cur = [], None
    for line in _unfold(text):
        if line == "BEGIN:VEVENT":
            cur = {}
        elif line == "END:VEVENT" and cur is not None:
            e = _ics_event(cur)
            if e:
                out.append(e)
            cur = None
        elif cur is not None and ":" in line:
            k, v = line.split(":", 1)
            name, *params = k.split(";")
            cur[name.upper()] = (v, dict(p.split("=", 1) for p in params if "=" in p))
    return out


def _ics_time(v, params) -> tuple[TimeValue, str | None]:
    raw = v
    if params.get("VALUE") == "DATE" or re.fullmatch(r"\d{8}", v):
        d = datetime.strptime(v, "%Y%m%d").date()
        return TimeValue(_cal.timegm(d.timetuple()) * 1000, "day", raw, "date only; no time given"), d.isoformat()
    if v.endswith("Z"):
        dt = datetime.strptime(v, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        return TimeValue(int(dt.timestamp() * 1000), "second", raw), dt.strftime("%Y-%m-%d %H:%M UTC")
    tzid = params.get("TZID")
    if not tzid:
        return TimeValue(None, "none", raw, "floating time without TZID; not interpreted"), None
    zone = ZoneInfo(TZ_ALIASES.get(tzid, tzid))
    local = datetime.strptime(v, "%Y%m%dT%H%M%S").replace(tzinfo=zone)      # DST via zoneinfo
    return TimeValue(int(local.timestamp() * 1000), "minute", raw), local.strftime(f"%Y-%m-%d %H:%M {zone.key}")


def _ics_event(ev: dict) -> CalendarEntry | None:
    if "DTSTART" not in ev or "SUMMARY" not in ev:
        return None
    start, local = _ics_time(*ev["DTSTART"])
    end = _ics_time(*ev["DTEND"])[0] if "DTEND" in ev else TimeValue(None, "none")
    title = ev["SUMMARY"][0].replace("\\,", ",").replace("\\;", ";").strip()
    uid = ev.get("UID", (None,))[0] or f"{title}|{ev['DTSTART'][0]}"
    status = (ev.get("STATUS", ("",))[0] or "").upper()
    return CalendarEntry(uid, title, start, end, local, {"status": status})


_MONTHS = {m.lower(): i for i, m in enumerate(
    ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
     "November", "December"], 1)}
_MON_ABBR = {k[:3]: v for k, v in _MONTHS.items()}


class _TextCollector(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.links, self._a = [], [], None

    def handle_starttag(self, tag, attrs):
        if tag in ("br", "p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "strong", "b", "td", "span"):
            self.parts.append("\n")
        if tag == "a":
            self._a = [dict(attrs).get("href") or "", ""]

    def handle_endtag(self, tag):
        if tag == "a" and self._a is not None:
            self.links.append((self._a[0], re.sub(r"\s+", " ", self._a[1]).strip()))
            self._a = None
        if tag in ("p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "strong", "b", "td", "span"):
            self.parts.append("\n")

    def handle_data(self, data):
        self.parts.append(data)
        if self._a is not None:
            self._a[1] += data


def html_text_and_links(body: bytes) -> tuple[list[str], list[tuple[str, str]]]:
    p = _TextCollector()
    p.feed(body.decode("utf-8", "replace"))
    lines = [re.sub(r"\s+", " ", x).strip() for x in "".join(p.parts).split("\n")]
    return [x for x in lines if x], p.links


def parse_fomc(body: bytes) -> list[CalendarEntry]:
    """FOMC calendar page: '<year> FOMC Meetings' headings, then month names and day ranges
    such as '27-28', '17-18*', '30-1' (spans months) or '22 (notation vote)'.  Only dates are
    published there, so entries have day precision; no statement time is invented."""
    lines, _ = html_text_and_links(body)
    out, year, month = [], None, None
    for ln in lines:
        m = re.match(r"^(\d{4}) FOMC Meetings$", ln)
        if m:
            year, month = int(m.group(1)), None
            continue
        if year is None:
            continue
        low = ln.lower().rstrip(":")
        if low in _MONTHS or re.fullmatch(r"[a-z]{3}/[a-z]{3}", low):
            month = low
            continue
        dm = re.match(r"^(\d{1,2})(?:-(\d{1,2}))?(\*)?\s*(\((?:notation vote|unscheduled|cancelled)\))?$", ln, re.I)
        if dm and month:
            d1, d2 = int(dm.group(1)), int(dm.group(2) or dm.group(1))
            if "/" in month:                       # e.g. "Apr/May" + "30-1": the range crosses months
                ma, mb = (_MON_ABBR[x] for x in month.split("/"))
                m1, m2 = (ma, mb) if d2 < d1 else (ma, ma)
            else:
                m1 = m2 = _MONTHS[month]
                if d2 < d1:
                    m2 = m1 % 12 + 1
            try:
                start, end = date(year, m1, d1), date(year if m2 >= m1 else year + 1, m2, d2)
            except ValueError:
                continue
            kind = (dm.group(4) or "").strip("()").lower()
            out.append(CalendarEntry(
                f"fomc-{start.isoformat()}", "FOMC meeting" + (f" ({kind})" if kind else ""),
                TimeValue(_cal.timegm(start.timetuple()) * 1000, "day", ln, "meeting start date; no time published"),
                TimeValue(_cal.timegm(end.timetuple()) * 1000, "day", ln,
                          "meeting end date; statement time not published on this page"),
                None, {"sep": bool(dm.group(3)), "kind": kind or "scheduled",
                       "date_range": f"{start.isoformat()}..{end.isoformat()}"}))
    if not out:
        raise ParseError("no_content", "no FOMC meetings found in page")
    return out


# ------------------------------------------------------------ listing pages
def parse_binance_page(body: bytes, base: str = "https://www.binance.com") -> list[FeedItem]:
    """Keyless adapter for the public announcement page.  Undocumented page structure:
    only anchors to /support/announcement/(detail/)<32 hex> are used.  A date in the title
    '(YYYY-MM-DD)' is kept as an event-date hint, not as publish time."""
    if not body.strip():
        raise ParseError("empty", "empty page")
    _, links = html_text_and_links(body)
    seen, out = set(), []
    for href, text in links:
        m = re.search(r"/support/announcement/(?:detail/)?(?:[a-z0-9-]*-)?([0-9a-f]{32})\b", href or "")
        if not m or not text or len(text) < 8:
            continue
        aid = m.group(1)
        if aid in seen:
            continue
        seen.add(aid)
        hint = re.search(r"\((\d{4}-\d{2}-\d{2})\)|- (\d{4}-\d{2}-\d{2})$", text)
        d = hint.group(1) or hint.group(2) if hint else None
        url = href if href.startswith("http") else base + href
        out.append(FeedItem(aid, url, text, "", TimeValue(None, "none", None, "page shows no publish time"),
                            TimeValue(None, "none"), [], [],
                            {"title_date": d, "access": "public page (undocumented structure)"}))
    if not out:
        raise ParseError("no_content", "no announcement links found (page may be script-rendered)")
    return out


def parse_tether_page(body: bytes, base: str = "https://tether.io") -> list[FeedItem]:
    if not body.strip():
        raise ParseError("empty", "empty page")
    _, links = html_text_and_links(body)
    seen, out = set(), []
    for href, text in links:
        m = re.match(r"^(?:https://tether\.io)?/news/([a-z0-9][a-z0-9-]{8,})/?$", href or "")
        if not m or len(text) < 12 or m.group(1) in seen:
            continue
        seen.add(m.group(1))
        url = href if href.startswith("http") else base + href
        out.append(FeedItem(url, url, text, "", TimeValue(None, "none", None, "listing shows no machine-readable time"),
                            TimeValue(None, "none"), [], [], {"access": "public page (undocumented structure)"}))
    if not out:
        raise ParseError("no_content", "no news links found on page")
    return out


def parse_binance_ws_message(text: str) -> FeedItem | None:
    """Official announcement WebSocket (documented): {"type":"DATA","topic":"com_announcement_en",
    "data":"<json string with catalogId, catalogName, publishDate, title, body, disclaimer>"}"""
    import json
    msg = json.loads(text)
    if msg.get("type") != "DATA":
        return None
    d = json.loads(msg["data"]) if isinstance(msg.get("data"), str) else msg.get("data") or {}
    pub = d.get("publishDate")
    tv = TimeValue(int(pub), "second", str(pub)) if isinstance(pub, (int, float)) else TimeValue(None, "none")
    title = strip_html(d.get("title") or "")
    key = f"ws-{d.get('catalogId')}-{pub}-{title[:80]}"
    return FeedItem(key, None, title, strip_html(d.get("body") or "")[:4000], tv, TimeValue(None, "none"),
                    [d.get("catalogName")] if d.get("catalogName") else [], [],
                    {"catalog_id": d.get("catalogId"), "access": "official WebSocket"})

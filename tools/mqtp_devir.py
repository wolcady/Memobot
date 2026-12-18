"""MQTP: devir dizini - bir görevde ertelenen / başka göreve atılan işlerin hedef göreve göre listesi.

Kaynaklar (metinden toplanır, kod çalıştırmaz):
  1. MQTP_TASK_REGISTER.json: görevin `deferred_to` alanı ([{task, item}], açık kayıt) ve existing/result/decision
     metninde başka görev kodu geçen cümleler (örtük).
  2. MQTP_*.md: ok (-> / →) sonrası görev kodu geçen satırlar; tablo satırında son görev kodlu hücre hedeftir
     (ör. MQTP_AUD005_REFERANS.md teknik borç tablosu).
Çıktı: MQTP_DEVIR.md (hedef görev -> kaynak, not, hedefin durumu).  Her görev başında o görevin bölümü okunur.
Dizin güncel değilse CI kırılır (tests/test_mqtp_devir.py):  python -m tools.mqtp_devir
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = "MQTP_DEVIR.md"
PHASES = ("AUD", "DATA", "RES", "VAL", "VOL", "REG", "PROB", "RISK", "ALPHA", "STAT", "PORT", "ML", "NEWS", "EXEC",
          "ORCH", "AUTO", "INFRA", "REP", "LIVE")
CODE = re.compile(r"\b(" + "|".join(PHASES) + r")-(\d{3})\b")
ARROW = re.compile(r"->|→")
SKIP_MD = {OUT, "MQTP_MASTER_PLAN.md"}


def _codes(text: str) -> list[str]:
    out = []
    for m in CODE.finditer(text):
        c = f"{m.group(1)}-{m.group(2)}"
        if c not in out:
            out.append(c)
    return out


def _sentence(text: str, code: str, width: int = 240) -> str:
    for part in re.split(r"(?<=[.;])\s+|\n", text):
        if code in part:
            p = " ".join(part.split())
            return p if len(p) <= width else p[: width - 1] + "…"
    return ""


def collect(root: Path = ROOT) -> tuple[dict, list]:
    reg = json.loads((root / "MQTP_TASK_REGISTER.json").read_text(encoding="utf-8"))
    tasks = {t["code"]: t for t in reg["tasks"]}
    rows = []                                                 # (target, source, kind, note)
    for t in reg["tasks"]:
        for d in t.get("deferred_to") or []:
            rows.append((d["task"], t["code"], "kayıt (açık)", d.get("item", "")))
        explicit = {d["task"] for d in t.get("deferred_to") or []}
        for k in ("existing", "result", "decision"):
            txt = str(t.get(k) or "")
            for c in _codes(txt):
                if c != t["code"] and c not in explicit:
                    rows.append((c, t["code"], f"kayıt ({k})", _sentence(txt, c)))
    for md in sorted(root.glob("MQTP_*.md")):
        if md.name in SKIP_MD:
            continue
        for i, line in enumerate(md.read_text(encoding="utf-8").splitlines(), 1):
            s = line.strip()
            if s.startswith("|") and s.endswith("|"):
                cells = [c for c in s.strip("|").split("|")]
                tcell = next((c for c in reversed(cells) if _codes(c)), None)
                if tcell is None or set(tcell.strip()) <= set("-: "):
                    continue
                targets = _codes(tcell)
                if not targets or len(cells) < 2 or _codes(cells[0]) == targets:
                    continue                                  # satırın kendisi o görevi anlatıyor (ör. | DATA-001 | ...)
            else:
                m = ARROW.search(s)
                if not m:
                    continue
                targets = _codes(s[m.end():])
            note = " ".join(s.split())
            note = note if len(note) <= 240 else note[:239] + "…"
            for c in targets:
                rows.append((c, f"{md.name}:{i}", "belge", note))
    by: dict = {}
    for target, src, kind, note in rows:
        by.setdefault(target, []).append({"source": src, "kind": kind, "note": note})
    unknown = sorted(c for c in by if c not in tasks)
    return {c: {"status": (tasks.get(c) or {}).get("status"), "title": (tasks.get(c) or {}).get("title"),
                "items": by[c]} for c in by}, unknown


def _order(code: str):
    p, n = code.split("-")
    return (PHASES.index(p), int(n))


def render(root: Path = ROOT) -> str:
    by, unknown = collect(root)
    out = ["# MQTP devir dizini (otomatik: `python -m tools.mqtp_devir`; elle düzenleme)", "",
           "Bir görevde ertelenen ya da başka göreve atılan işler, **hedef göreve** göre. Her görev başında o görevin",
           "bölümü okunur; iş yapılınca ya da reddedilince hedef görevin kaydına yazılır (kaynak satır kalır = iz).",
           "Açık devir için kaynak görevin kaydına `deferred_to: [{task, item}]` eklenir.", ""]
    if unknown:
        out += ["**Kayıtta olmayan hedef kodlar:** " + ", ".join(unknown), ""]
    for code in sorted(by, key=_order):
        d = by[code]
        out.append(f"## {code} — {d['title'] or '?'}  ·  durum: {d['status'] or '?'}")
        for it in d["items"]:
            out.append(f"- `{it['source']}` ({it['kind']}): {it['note']}")
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def main(argv=None) -> int:
    text = render()
    (ROOT / OUT).write_text(text, encoding="utf-8")
    n = text.count("\n## ")
    print(f"{n} hedef görev -> {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

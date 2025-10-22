#!/usr/bin/env python3
"""
Scrapes multiple Booth Research Workshop pages (table or narrative style)
and outputs a combined CSV, JSON, ICS, and index.html.
"""

import os, re, json, csv, requests
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from bs4 import BeautifulSoup
from dateutil import parser as dparser
from pathlib import Path
from typing import List, Dict, Tuple, Optional

TZ = ZoneInfo("America/Chicago")

# --- CONFIG ---
WORKSHOP_URLS = [
    "https://www.chicagobooth.edu/faculty/research-workshops/ai-workshop",
    "https://www.chicagobooth.edu/research/roman/events/workshops",
]

OUT_DIR = Path("build")
OUT_DIR.mkdir(parents=True, exist_ok=True)
HEADERS = {"User-Agent": "Booth-RA-Scraper/1.0 (+contact@example.com)"}


def fetch_html(url: str) -> str:
    print(f"Fetching {url}")
    r = requests.get(url, headers=HEADERS, timeout=30)
    r.raise_for_status()
    return r.text


def normalize_dt(date_phrase: str, time_range_or_single: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    """Turn human date/time into ISO strings in America/Chicago."""
    try:
        if time_range_or_single:
            t = time_range_or_single.replace("–", "-")
            parts = re.split(r"\s*-\s*", t)
            s_raw, e_raw = (parts + [None])[:2]
        else:
            s_raw, e_raw = None, None
        start_dt = dparser.parse(f"{date_phrase} {s_raw}" if s_raw else date_phrase, fuzzy=True)
        if start_dt.tzinfo is None:
            start_dt = start_dt.replace(tzinfo=TZ)
        else:
            start_dt = start_dt.astimezone(TZ)
        if e_raw:
            end_dt = dparser.parse(f"{date_phrase} {e_raw}", fuzzy=True)
            if end_dt.tzinfo is None:
                end_dt = end_dt.replace(tzinfo=TZ)
            else:
                end_dt = end_dt.astimezone(TZ)
        else:
            end_dt = start_dt + timedelta(minutes=60)
        return start_dt.isoformat(), end_dt.isoformat()
    except Exception:
        return None, None


def parse_default_block(soup: BeautifulSoup) -> Dict[str, str]:
    """Extract default time and room from a 'Workshop Details' section."""
    defaults = {}
    for h in soup.find_all(["h2", "h3"]):
        if "Workshop Details" in h.get_text(" ", strip=True):
            block_texts, sib = [], h.find_next_sibling()
            for _ in range(8):
                if not sib or sib.name in ["h1", "h2", "h3"]:
                    break
                block_texts.append(sib.get_text(" ", strip=True))
                sib = sib.find_next_sibling()
            text = " ".join(block_texts)
            t = re.search(
                r'(\d{1,2}:\d{2}\s*(?:a\.m\.|p\.m\.|am|pm)?)\s*[-–]\s*(\d{1,2}:\d{2}\s*(?:a\.m\.|p\.m\.|am|pm)?)',
                text, re.I)
            if t:
                defaults["time_range"] = f"{t.group(1)} - {t.group(2)}"
            r = re.search(r'(Classroom\s+[A-Z]?\d{2,3}|HC\s*C\d{2,3}|C\d{2,3})', text, re.I)
            if r:
                defaults["room"] = r.group(1)
            break
    return defaults


def detect_has_tables(soup: BeautifulSoup) -> bool:
    return bool(soup.select("table tr"))


def adapter_table_page(url: str, soup: BeautifulSoup) -> List[Dict]:
    out = []
    for section in soup.select("h2"):
        header = section.get_text(strip=True)
        m = re.search(r'(Spring|Summer|Autumn|Fall|Winter)\s+(\d{4})', header, re.I)
        year_hint = int(m.group(2)) if m else None

        sib = section.find_next_sibling()
        while sib and sib.name != "h2":
            # collect tables that are either this node itself or nested under it
            tables = []
            if getattr(sib, "name", None) == "table":
                tables.append(sib)
            tables.extend(sib.select("table"))
            for tbl in tables:
                rows = tbl.select("tr")
                if not rows:
                    continue
                header_cells = [c.get_text(" ", strip=True) for c in rows[0].select("th,td")]
                for r in rows[1:]:
                    cells = [c.get_text(" ", strip=True) for c in r.select("td")]
                    if not cells:
                        continue

                    def pick(label, idx):
                        for i, h in enumerate(header_cells):
                            if label.lower() in h.lower():
                                return cells[i] if i < len(cells) else ""
                        return cells[idx] if idx < len(cells) else ""

                    date_raw = pick("date", 0)
                    time_raw = pick("time", 1)
                    room     = pick("room", 2)
                    topic    = pick("topic", 3)
                    speaker  = pick("speaker", 4)
                    inst     = pick("institution", 5)

                    yr = year_hint if year_hint and not re.search(r"\d{4}", date_raw) else None
                    date_phrase = f"{date_raw} {yr}" if yr else date_raw
                    start, end = normalize_dt(date_phrase, time_raw)

                    out.append({
                        "workshop_url": url,
                        "season_header": header,
                        "date_raw": date_raw,
                        "time_raw": time_raw,
                        "room": room,
                        "topic": topic,
                        "speaker": speaker,
                        "institution": inst,
                        "start": start, "end": end
                    })
            sib = sib.find_next_sibling()
    return out


def adapter_narrative_page(url: str, soup: BeautifulSoup) -> List[Dict]:
    """Parse Behavioral Science-style narrative workshop pages."""
    out = []
    defaults = parse_default_block(soup)
    for h3 in soup.find_all("h3"):
        date_text = h3.get_text(" ", strip=True)
        p1 = h3.find_next_sibling("p")
        p2 = p1.find_next_sibling("p") if p1 else None
        speaker, inst, title = "", "", ""
        if p1:
            lines = [t.strip() for t in p1.get_text("\n", strip=True).split("\n") if t.strip()]
            if lines:
                speaker = lines[0]
            if len(lines) > 1:
                inst = lines[1]
        if p2:
            t = p2.get_text(" ", strip=True)
            m = re.search(r'“([^”]+)”|"([^"]+)"', t)
            title = m.group(1) or m.group(2) if m else (t if len(t) <= 180 else "")
        time_raw = defaults.get("time_range")
        room = defaults.get("room", "")
        start, end = normalize_dt(date_text, time_raw)
        out.append({
            "workshop_url": url,
            "season_header": None,
            "date_raw": date_text,
            "time_raw": time_raw,
            "room": room,
            "topic": title,
            "speaker": speaker,
            "institution": inst,
            "start": start, "end": end
        })
    return out


def parse_page_multi(url: str, html: str) -> List[Dict]:
    soup = BeautifulSoup(html, "html.parser")
    if detect_has_tables(soup):
        rows = adapter_table_page(url, soup)
        if rows:
            return rows
    return adapter_narrative_page(url, soup)


def write_csv(rows: List[Dict], path: Path) -> None:
    fields = ["start", "end", "date_raw", "time_raw", "topic",
              "speaker", "institution", "room", "workshop_url", "season_header"]
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for r in rows:
            writer.writerow({k: r.get(k, "") for k in fields})


def write_json(rows: List[Dict], path: Path) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, indent=2)


def write_index_html(rows: List[Dict], path: Path) -> None:
    html = f"""<!doctype html>
<html lang="en"><meta charset="utf-8"><title>Booth Workshops</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
body{{font-family:system-ui,-apple-system,Segoe UI,Roboto,Arial;margin:20px}}
input[type=search]{{padding:8px 10px;border:1px solid #ccc;border-radius:8px;min-width:260px}}
table{{border-collapse:collapse;width:100%}}
th,td{{border-bottom:1px solid #eee;padding:8px;vertical-align:top}}
th{{text-align:left;position:sticky;top:0;background:#fff}}
small{{color:#666}}
</style>
<h1 style="margin-top:0">Booth Research Workshops</h1>
<p><small>Built from live pages. Times in America/Chicago.</small></p>
<p><a href="workshops.json">Download JSON</a> • <a href="workshops.csv">Download CSV</a></p>
<input id="q" type="search" placeholder="Filter by person, topic, institution, room...">
<table id="t"><thead><tr>
<th>Date</th><th>Time</th><th>Topic</th><th>Speaker</th><th>Institution</th><th>Room</th><th>Source</th>
</tr></thead><tbody></tbody></table>
<script>
const rows = {json.dumps(rows)};
const tbody = document.querySelector("#t tbody");
const fmtDate = new Intl.DateTimeFormat(undefined, {{weekday:"short", month:"short", day:"numeric", year:"numeric"}});
const fmtTime = new Intl.DateTimeFormat(undefined, {{hour:"numeric", minute:"2-digit"}});
rows.sort((a,b)=> (a.start||"").localeCompare(b.start||""));
function render(){{
  tbody.innerHTML = rows.map(r=>{{
    const d = r.start ? new Date(r.start) : null;
    const e = r.end ? new Date(r.end) : null;
    const date = d ? fmtDate.format(d) : (r.date_raw||"");
    const time = d ? fmtTime.format(d) + (e? " - " + fmtTime.format(e):"") : (r.time_raw||"");
    const src = r.workshop_url ? `<a href="${{r.workshop_url}}">link</a>` : "";
    return `<tr data-text="${{[date,time,r.topic||"",r.speaker||"",r.institution||"",r.room||""].join(" ").toLowerCase().replaceAll('"','&quot;')}}">
      <td>${{date}}</td><td>${{time}}</td><td>${{r.topic||""}}</td>
      <td>${{r.speaker||""}}</td><td>${{r.institution||""}}</td><td>${{r.room||""}}</td><td>${{src}}</td>
    </tr>`;
  }}).join("");
}}
render();
document.getElementById("q").addEventListener("input", e=>{{
  const needle = e.target.value.toLowerCase();
  for (const tr of tbody.querySelectorAll("tr")){{
    tr.style.display = tr.getAttribute("data-text").includes(needle) ? "" : "none";
  }}
}});
</script>
</html>"""
    path.write_text(html, encoding="utf-8")


# --- main entrypoint ---
if __name__ == "__main__":
    all_rows = []
    for url in WORKSHOP_URLS:
        html = fetch_html(url)
        rows = parse_page_multi(url, html)
        all_rows.extend(rows)

    write_csv(all_rows, OUT_DIR / "workshops.csv")
    write_json(all_rows, OUT_DIR / "workshops.json")
    write_index_html(all_rows, OUT_DIR / "index.html")

    print(f"✅ Done. {len(all_rows)} events scraped → {OUT_DIR}")


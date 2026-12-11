#!/usr/bin/env python3
"""
Сборщик IPTV-плейлиста для Lampa (и любых M3U-плееров).

Берёт открытые данные проекта iptv-org, отбирает нужные страны, убирает 18+,
geo-blocked и потоки со спец. заголовками, ПРОВЕРЯЕТ каждый поток на живость
и пишет playlist.m3u с категориями на русском. Только стандартная библиотека.

Примеры:
  python build_playlist.py                       # RU, UA, BY, KZ с проверкой
  python build_playlist.py --countries RU,DE     # другие страны
  python build_playlist.py --no-check            # без проверки (быстро)
"""
import argparse
import calendar
import collections
import concurrent.futures as cf
import gzip
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from urllib.parse import urljoin
from xml.sax.saxutils import escape as xesc

RAW = "https://raw.githubusercontent.com/iptv-org"
UA = "Mozilla/5.0 (Linux; Android 11) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"

COUNTRY_NAMES = {
    "RU": "Россия", "UA": "Украина", "BY": "Беларусь", "KZ": "Казахстан",
    "DE": "Германия", "LV": "Латвия", "LT": "Литва", "EE": "Эстония",
    "MD": "Молдова", "AM": "Армения", "AZ": "Азербайджан", "GE": "Грузия",
    "UZ": "Узбекистан", "KG": "Киргизия", "TJ": "Таджикистан", "IL": "Израиль",
    "PL": "Польша", "US": "США", "GB": "Великобритания",
}

CATS = {
    "news": "Новости", "legislative": "Новости", "weather": "Новости",
    "general": "Общие", "public": "Общие",
    "entertainment": "Развлекательные", "comedy": "Развлекательные", "lifestyle": "Развлекательные",
    "cooking": "Развлекательные", "auto": "Развлекательные", "relax": "Развлекательные",
    "movies": "Кино", "classic": "Кино", "series": "Сериалы",
    "documentary": "Познавательные", "science": "Познавательные", "education": "Познавательные",
    "culture": "Познавательные", "travel": "Познавательные", "outdoor": "Познавательные",
    "kids": "Детские", "animation": "Детские", "family": "Детские",
    "music": "Музыка", "sports": "Спорт", "business": "Бизнес", "religious": "Религия",
    "radio": "Радио", "shop": "Прочее", "interactive": "Прочее",
}
CAT_ORDER = ["Общие", "Новости", "Кино", "Сериалы", "Развлекательные", "Познавательные",
             "Спорт", "Детские", "Музыка", "Бизнес", "Религия", "Радио", "Прочее"]


# ---------------------------------------------------------------- сеть
def get(url, timeout=90, tries=3):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(2 * (i + 1))


REQUIRE_HTTPS = True    # для режима --browser: страница Lampa по https не загрузит http-поток


def _open(url, timeout, origin=None):
    headers = {"User-Agent": UA, "Accept": "*/*"}
    if origin:
        headers["Origin"] = origin              # так делает браузер
    return urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout)


def _browser_ok(r, origin):
    """Ответ пригоден для hls.js в браузере: https и разрешён CORS."""
    if not origin:
        return True
    if REQUIRE_HTTPS and not r.geturl().lower().startswith("https://"):
        return False
    return (r.headers.get("Access-Control-Allow-Origin") or "").strip() in ("*", origin)


def _looks_html(chunk):
    head = chunk.lstrip()[:20].lower()
    return head.startswith(b"<!doctype") or head.startswith(b"<html")


def _check_hls(url, text, timeout, depth=0, origin=None):
    """Плейлист HLS: доходим до медиа-плейлиста и пробуем скачать сегмент."""
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    for i, l in enumerate(lines):
        if l.startswith("#EXT-X-STREAM-INF"):          # мастер-плейлист
            if depth >= 2:
                return False
            for nxt in lines[i + 1:]:
                if not nxt.startswith("#"):
                    sub = urljoin(url, nxt)
                    with _open(sub, timeout, origin) as r:
                        if not _browser_ok(r, origin):
                            return False
                        body = r.read(400_000).decode("utf-8", "replace")
                    return _check_hls(sub, body, timeout, depth + 1, origin)
            return False
    segs = [l for l in lines if not l.startswith("#")]
    if not segs:
        return False
    with _open(urljoin(url, segs[-1]), timeout, origin) as r:  # свежий сегмент
        if not _browser_ok(r, origin):
            return False
        chunk = r.read(1880)
    return len(chunk) > 0 and not _looks_html(chunk)


def check_stream(url, timeout=8, origin=None):
    """True, если поток реально отдаёт данные. Две попытки.
    С origin (режим --browser) дополнительно нужны https, CORS и именно HLS."""
    for _ in range(2):
        try:
            with _open(url, timeout, origin) as r:
                if not _browser_ok(r, origin):
                    return False                 # повтор не поможет
                ctype = (r.headers.get("Content-Type") or "").lower()
                first = r.read(1024)
                if not first:
                    continue
                if first.lstrip(b"\xef\xbb\xbf \r\n\t").startswith(b"#EXTM3U"):
                    body = first + r.read(400_000)
                    if _check_hls(r.geturl(), body.decode("utf-8", "replace"), timeout, 0, origin):
                        return True
                    continue
                if "text/html" in ctype or _looks_html(first):
                    continue
                return not origin                # сырой TS / аудио: в браузере не играет
        except Exception:
            pass
    return False


# ---------------------------------------------------------------- данные
def parse_streams(text):
    out, cur = [], None
    for ln in text.splitlines():
        ln = ln.strip()
        if ln.startswith("#EXTINF"):
            m = re.search(r'tvg-id="([^"]*)"', ln)
            cur = {"tid": m.group(1) if m else "", "name": ln.rsplit(",", 1)[-1].strip(), "opt": False}
        elif ln.startswith("#EXTVLCOPT") and cur:
            cur["opt"] = True
        elif ln.lower().startswith("http") and cur:
            cur["url"] = ln
            out.append(cur)
            cur = None
    return out


def pick_logo(logos, cid):
    ls = [l for l in logos.get(cid, []) if l.get("format") in ("PNG", "SVG", "JPEG")
          and str(l.get("url", "")).startswith("http")]
    if not ls:
        return ""
    ls.sort(key=lambda l: (not l.get("in_use"), l.get("feed") is not None))
    return ls[0]["url"]


def collect_candidates(countries, log, include_geo=False):
    log("Скачиваю базу каналов и логотипов…")
    channels = {c["id"]: c for c in json.loads(get(f"{RAW}/api/gh-pages/channels.json"))}
    logos = collections.defaultdict(list)
    for l in json.loads(get(f"{RAW}/api/gh-pages/logos.json")):
        logos[l["channel"]].append(l)

    entries = []
    for cc in countries:
        try:
            text = get(f"{RAW}/iptv/master/streams/{cc.lower()}.m3u").decode("utf-8", "replace")
        except Exception as e:
            log(f"  ! streams/{cc.lower()}.m3u не загрузился: {e}")
            continue
        found = parse_streams(text)
        log(f"  {cc}: {len(found)} потоков")
        entries += found

    skipped = collections.Counter()
    seen_urls, cands = set(), collections.defaultdict(list)
    for e in entries:
        cid = e["tid"].split("@")[0]
        c = channels.get(cid)
        if not c:
            skipped["нет в базе"] += 1
        elif c.get("is_nsfw") or c.get("closed"):
            skipped["18+ / закрыт"] += 1
        elif c["country"] not in countries:
            skipped["другая страна"] += 1
        elif e["opt"]:
            skipped["нужны спец. заголовки"] += 1
        elif not include_geo and re.search(r"geo-?blocked", e["name"], re.I):
            skipped["geo-blocked"] += 1
        elif e["url"] in seen_urls:
            skipped["дубль"] += 1
        else:
            seen_urls.add(e["url"])
            res = re.search(r"\((\d{3,4})[pi]\)", e["name"])
            e["res"] = int(res.group(1)) if res else 0
            e["https"] = e["url"].startswith("https")
            cands[cid].append(e)
    log("Отсеяно: " + ", ".join(f"{k} — {v}" for k, v in skipped.items()))
    return channels, logos, cands


# ---------------------------------------------------------------- свой список каналов (lineup)
def load_lineup(path):
    """Файл: «# Группа» задаёт группу, строка «Название | алиас1, алиас2» — канал.
    -> [(порядок, группа, [ключи для сопоставления], название)]"""
    out, group = [], "Каналы"
    for ln in open(path, encoding="utf-8-sig"):
        ln = ln.strip()
        if not ln:
            continue
        if ln.startswith("#"):
            group = ln.lstrip("#").strip() or group
            continue
        name, _, rest = ln.partition("|")
        keys = {norm(name)} | {norm(a) for a in rest.split(",")}
        keys.discard("")
        if keys:
            out.append((len(out), group, keys, name.strip()))
    return out


_CIRCLED = re.compile("[\u24b6-\u24e9]")      # значки-пометки Free-TV: Ⓢ, Ⓖ, Ⓨ ...


# как страны называются в группах Free-TV (group-title)
EXTRA_GROUPS = {"RU": "Russia", "UA": "Ukraine", "BY": "Belarus", "KZ": "Kazakhstan", "DE": "Germany",
                "LV": "Latvia", "LT": "Lithuania", "EE": "Estonia", "MD": "Moldova", "AM": "Armenia",
                "AZ": "Azerbaijan", "GE": "Georgia", "UZ": "Uzbekistan", "KG": "Kyrgyzstan", "TJ": "Tajikistan",
                "IL": "Israel", "PL": "Poland"}


def load_extra(urls, include_geo, https_only, log, groups=None):
    """Дополнительные плейлисты (например, Free-TV/IPTV) -> {ключ названия: [{название, лого, записи}]}.
    Нужны только вместе с --lineup: ими закрываются каналы списка, которых нет в iptv-org.
    groups: названия групп (стран) в плейлисте; каналы других стран не берутся, чтобы по совпадению
    названия не подтянуть, например, платный канал из чужой страны."""
    out = collections.defaultdict(list)
    for u in urls:
        try:
            text = get(u, timeout=120).decode("utf-8-sig", "replace")
        except Exception as e:
            log(f"  ! доп. плейлист {u}: {e}")
            continue
        found, cur = 0, None
        by_key = {}
        for ln in text.splitlines():
            ln = ln.strip()
            if ln.startswith("#EXTINF"):
                raw = ln.rsplit(",", 1)[-1].strip()
                attrs = parse_attrs(ln)
                cur = {"geo": "\u24bc" in raw, "name": re.sub(r"\s+", " ", _CIRCLED.sub("", raw)).strip(),
                       "logo": attrs.get("tvg-logo", ""), "group": attrs.get("group-title", "")}
            elif ln.lower().startswith("http") and cur:
                url, c, cur = ln, cur, None
                if re.match(r"https?://(www\.)?youtube\.com", url, re.I) or not c["name"]:
                    continue                                   # Lampa не играет ссылки YouTube
                if groups is not None and c["group"] not in groups:
                    continue
                if (c["geo"] and not include_geo) or (https_only and not url.lower().startswith("https://")):
                    continue
                res = re.search(r"\((\d{3,4})[pi]\)", c["name"])
                key = norm(c["name"])
                if not key:
                    continue
                item = by_key.get(key)
                if not item:
                    item = by_key[key] = {"name": re.sub(r"\s*\(\d{3,4}[pi]\)", "", c["name"]).strip(),
                                         "logo": c["logo"], "entries": []}
                    out[key].append(item)
                item["entries"].append({"name": c["name"], "url": url, "opt": False, "https": url.lower().startswith("https://"),
                                        "res": int(res.group(1)) if res else 0})
                found += 1
        log(f"Доп. плейлист: {found} потоков ({u.rsplit('/', 3)[-3] if u.count('/') > 3 else u})")
    return out


def apply_lineup(lineup, channels, cands, log, extra=None):
    """Оставляет только каналы из списка. -> {id канала: [(порядок, группа, название из списка), ...]}."""
    index = collections.defaultdict(list)           # ключ -> каналы, у которых есть потоки
    for cid in cands:
        c = channels[cid]
        for n in [c["name"], cid.split(".")[0]] + list(c.get("alt_names") or []):
            index[norm(n)].append(cid)
    extra = extra or {}
    picked, missing, filled = {}, [], 0
    for order, group, keys, name in lineup:
        found = [cid for k in keys for cid in index.get(k, [])]
        ext = [x for k in keys for x in extra.get(k, [])]
        if found:
            best = max(set(found), key=lambda cid: (norm(channels[cid]["name"]) in keys, len(cands[cid])))
            have = {e["url"] for e in cands[best]}          # резервные потоки из доп. плейлистов
            for x in ext:
                for e in x["entries"]:
                    if e["url"] not in have:
                        have.add(e["url"])
                        cands[best].append(dict(e, tid=best, cid=best))
        elif ext:                                           # канала нет в iptv-org: берём из доп. плейлиста
            best = "extra." + norm(ext[0]["name"])
            if best not in channels:
                channels[best] = {"id": best, "name": ext[0]["name"], "alt_names": [], "country": "RU",
                                  "categories": [], "logo": ext[0]["logo"]}
                cands[best] = [dict(e, tid=best, cid=best) for x in ext for e in x["entries"]]
                filled += 1
        else:
            missing.append(name)
            continue
        picked.setdefault(best, []).append((order, group, name))
    log(f"Список каналов: найдено {len(lineup) - len(missing)} из {len(lineup)}"
        + (f" (из доп. плейлистов добавлено каналов: {filled})" if filled else ""))
    if missing:
        log("  нет бесплатного потока (первые 40): " + ", ".join(missing[:40]))
    return picked


# ---------------------------------------------------------------- проверка
def run_checks(urls, workers, timeout, log, origin=None):
    results, done = {}, 0
    t0 = time.time()
    with cf.ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(check_stream, u, timeout, origin): u for u in urls}
        for f in cf.as_completed(futs):
            results[futs[f]] = bool(f.result())
            done += 1
            if done % 100 == 0:
                log(f"  проверено {done}/{len(urls)}")
    log(f"Проверка заняла {time.time() - t0:.0f} с")
    return results


def load_state(path):
    try:
        return json.load(open(path, encoding="utf-8"))
    except Exception:
        return {}


# ---------------------------------------------------------------- EPG
_TR = dict(zip("абвгдезийклмнопрстуфыэ", "abvgdezijklmnoprstufye"))
_TR.update({"ё": "e", "ж": "zh", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch",
            "ъ": "", "ь": "", "ю": "yu", "я": "ya", "і": "i", "ї": "i", "є": "e", "ґ": "g", "ў": "u"})


def norm(s):
    """Название канала -> ключ для сопоставления.
    «Первый канал HD», «первый канал» и «Pervyj kanal» сводятся к одному виду
    (регистр, скобки, HD/SD и транслитерация кириллицы)."""
    s = (s or "").casefold()
    s = re.sub(r"[\(\[\{][^\)\]\}]*[\)\]\}]", " ", s)
    s = re.sub(r"\b(hd|sd|fhd|uhd|4k|hevc|h265)\b", " ", s)
    s = "".join(_TR.get(ch, ch) for ch in s)
    s = s.replace("yj", "y").replace("ij", "y").replace("iy", "y").replace("ii", "y")
    return re.sub(r"[\W_]+", "", s)


def xt(s):
    """Время XMLTV ('20261210183000 +0300') -> unix-время UTC."""
    m = re.match(r"\s*(\d{12,14})\s*([+-]\d{4})?", s or "")
    if not m:
        return None
    digits = m.group(1).ljust(14, "0")
    try:
        t = calendar.timegm(time.strptime(digits, "%Y%m%d%H%M%S"))
    except ValueError:
        return None
    if m.group(2):
        sign = 1 if m.group(2)[0] == "+" else -1
        t -= sign * (int(m.group(2)[1:3]) * 3600 + int(m.group(2)[3:5]) * 60)
    return t


DEFAULT_EPG = "https://iptvx.one/epg/epg.xml.gz"


def epg_scan(src, chs, aliases, now, hi, log):
    """Один источник XMLTV -> {id канала: [[начало, конец, название, описание], ...]}.
    Для каналов с архивом (chs[id]["back"] > 0, в сутках) хранится и прошедшая программа."""
    log(f"EPG: загружаю {src} …")
    raw = open(src, "rb").read() if os.path.exists(src) else get(src, timeout=300)

    def stream():
        bio = io.BytesIO(raw)
        return gzip.GzipFile(fileobj=bio) if raw[:2] == b"\x1f\x8b" else bio

    # проход 1: каналы источника
    by_name, src_ids = collections.defaultdict(set), set()
    for ev, el in ET.iterparse(stream(), events=("start", "end")):
        if ev == "start" and el.tag == "programme":
            break
        if ev == "end" and el.tag == "channel":
            sid = el.get("id")
            if sid:
                src_ids.add(sid)
                by_name[norm(sid)].add(sid)
                for dn in el.findall("display-name"):
                    if dn.text:
                        by_name[norm(dn.text)].add(sid)
            el.clear()
    by_name.pop("", None)
    if not src_ids:
        raise RuntimeError("в источнике нет списка каналов")

    # сопоставление: канал плейлиста -> каналы источника
    want, cand = collections.defaultdict(set), collections.defaultdict(set)
    for cid, c in chs.items():
        keys = {norm(c["name"]), norm(cid.split(".")[0])}
        keys |= {norm(n) for n in c.get("alt_names") or []}
        keys |= {norm(n) for n in aliases.get(cid, [])}
        keys.discard("")
        sids = set()
        for k in keys:
            sids |= by_name.get(k, set())
        if cid in src_ids:
            sids.add(cid)
        for s in sids:
            want[s].add(cid)
            cand[cid].add(s)

    back = lambda cid: max(3600, int(chs[cid].get("back", 0) * 86400))   # сколько секунд прошлого хранить
    lo_sid = {s: now - max(back(c) for c in cids) for s, cids in want.items()}

    # проход 2: программа
    prog, root, n = collections.defaultdict(list), None, 0
    for ev, el in ET.iterparse(stream(), events=("start", "end")):
        if ev == "start":
            if root is None:
                root = el
            continue
        if el.tag != "programme":
            continue
        sid = el.get("channel")
        if sid in want:
            s, e = xt(el.get("start")), xt(el.get("stop"))
            title = (el.findtext("title") or "").strip()
            if s and e and title and e > lo_sid[sid] and s < hi:
                prog[sid].append([s, e, title, (el.findtext("desc") or "").strip()[:200]])
        el.clear()
        n += 1
        if n % 5000 == 0:
            root.clear()

    result = {}
    for cid, sids in cand.items():
        best = max(sids, key=lambda s: len(prog.get(s, [])))
        lst = sorted({(p[0], p[1]): p for p in prog.get(best, []) if p[1] > now - back(cid)}.values())
        if lst:
            result[cid] = lst
    return result


def build_epg(chs, args, json_path, xml_path, log):
    """chs: {id канала: {"name", "alt_names", "back"}}. Пишет epg.json и epg.xml.gz.
    Источников может быть несколько: для каждого канала берётся тот, где программы больше."""
    aliases = {}
    if os.path.exists(args.aliases):
        aliases = json.load(open(args.aliases, encoding="utf-8"))

    now = int(time.time())
    hi = now + int(args.epg_hours * 3600)
    merged = {}
    for src in args.epg_source or [DEFAULT_EPG]:
        try:
            res = epg_scan(src, chs, aliases, now, hi, log)
        except Exception as e:
            log(f"  ! {src}: {e}")
            continue
        log(f"  программа найдена для {len(res)} каналов")
        for cid, lst in res.items():
            if len(lst) > len(merged.get(cid, [])):
                merged[cid] = lst

    missing = [c["name"] for cid, c in chs.items() if cid not in merged]
    log(f"EPG: программа есть у {len(merged)} из {len(chs)} каналов")
    if missing:
        log("  без программы (первые 25): " + ", ".join(missing[:25]))
    if not merged:
        raise RuntimeError("не нашлось ни одного совпадения каналов")

    with open(json_path, "w", encoding="utf-8") as f:
        json.dump({"generated": now, "ch": merged}, f, ensure_ascii=False, separators=(",", ":"))

    q = lambda s: xesc(s, {'"': "&quot;"})
    fmt = lambda t: time.strftime("%Y%m%d%H%M%S +0000", time.gmtime(t))
    parts = ['<?xml version="1.0" encoding="UTF-8"?>', '<tv generator-info-name="build_playlist.py">']
    for cid in merged:
        parts.append(f'<channel id="{q(cid)}"><display-name>{xesc(chs[cid]["name"])}</display-name></channel>')
    for cid, lst in merged.items():
        for s, e, title, desc in lst:
            parts.append(f'<programme start="{fmt(s)}" stop="{fmt(e)}" channel="{q(cid)}">'
                         f'<title>{xesc(title)}</title>' + (f'<desc>{xesc(desc)}</desc>' if desc else "") + "</programme>")
    parts.append("</tv>")
    with gzip.open(xml_path, "wt", encoding="utf-8") as f:
        f.write("\n".join(parts))
    log(f"EPG: записаны {json_path} ({os.path.getsize(json_path) // 1024} КБ) и {xml_path} ({os.path.getsize(xml_path) // 1024} КБ)")


# ---------------------------------------------------------------- свой плейлист (с архивом)
def parse_attrs(line):
    return {k.lower(): v for k, v in re.findall(r'([\w-]+)="([^"]*)"', line)}


def catchup_days(a, g):
    """Сколько суток архива у канала (0 = нет). Правила те же, что в плагине."""
    typ = (a.get("catchup") or ("default" if a.get("catchup-source") else "")
           or g.get("catchup") or ("default" if g.get("catchup-source") else "")).lower()
    if not typ or typ in ("disabled", "none"):
        return 0
    d, h = a.get("catchup-days") or a.get("timeshift") or a.get("tvg-rec"), a.get("catchup-hours")
    try:
        days = float(d) if d else float(h) / 24 if h else float(g["catchup-days"]) if g.get("catchup-days") else 3
    except ValueError:
        days = 3
    return max(days, 0)


def run_from_m3u(args, log):
    """Берёт ваш плейлист (например, от провайдера), добавляет к нему программу передач.
    Потоки не проверяются и не фильтруются; строки плейлиста (в т. ч. catchup-*) остаются как есть."""
    src = args.from_m3u
    text = (open(src, encoding="utf-8-sig", errors="replace").read() if os.path.exists(src)
            else get(src, timeout=120).decode("utf-8-sig", "replace"))
    lines = text.splitlines()
    if not lines or not lines[0].lstrip().upper().startswith("#EXTM3U"):
        log("Это не M3U-плейлист")
        return 2
    g = parse_attrs(lines[0])

    chs = {}
    for ln in lines:
        if not ln.startswith("#EXTINF"):
            continue
        a, name = parse_attrs(ln), ln.rsplit(",", 1)[-1].strip()
        key = a.get("tvg-id") or a.get("tvg-name") or name      # тот же ключ использует плагин
        if not key or key in chs:
            continue
        days = catchup_days(a, g)
        chs[key] = {
            "id": key, "name": name,
            "alt_names": [a.get("tvg-name", ""), re.sub(r"^\s*[A-Za-zА-Яа-я]{2,3}\s*[:|]\s*", "", name)],
            "back": min(days, args.epg_back_days) if days else 0,
        }
    with_arch = sum(1 for c in chs.values() if c["back"])
    log(f"Плейлист: {len(chs)} каналов, из них с архивом: {with_arch}")

    if not args.epg_source:
        urls = [u.strip() for u in (g.get("x-tvg-url") or g.get("url-tvg") or "").split(",") if u.strip()]
        args.epg_source = urls or [DEFAULT_EPG]
        log("Источник EPG: " + ", ".join(args.epg_source) + (" (из шапки плейлиста)" if urls else " (по умолчанию)"))

    out = args.out if args.out != "playlist.m3u" else "provider.m3u"
    stem = os.path.splitext(out)[0]
    json_path, xml_path = stem + "_epg.json", stem + "_epg.xml.gz"
    build_epg(chs, args, json_path, xml_path, log)

    head = lines[0]
    if args.base_url and "x-epg-json" not in head:
        head += f' x-epg-json="{args.base_url.rstrip("/")}/{os.path.basename(json_path)}"'
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join([head] + lines[1:]) + "\n")
    log(f"Готово: {out}, {json_path}, {xml_path}")
    if not args.base_url:
        log("Совет: без --base-url ссылка на EPG не попадёт в плейлист; укажите её в настройках плагина вручную.")
    return 0


# ---------------------------------------------------------------- сборка
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--countries", default="RU,UA,BY,KZ", help="коды стран через запятую")
    ap.add_argument("--out", default="playlist.m3u")
    ap.add_argument("--state", default="state.json", help="файл с историей проверок")
    ap.add_argument("--keep", type=int, default=2, help="сколько потоков хранить на канал (основной + резерв)")
    ap.add_argument("--workers", type=int, default=40)
    ap.add_argument("--timeout", type=float, default=8)
    ap.add_argument("--grace", type=int, default=2,
                    help="поток, который раньше работал, удаляется после N неудач подряд")
    ap.add_argument("--min-alive", type=float, default=0.10,
                    help="если живых потоков меньше этой доли — файл не перезаписывается")
    ap.add_argument("--no-check", action="store_true", help="не проверять потоки")
    ap.add_argument("--keep-unverified", action="store_true",
                    help="не выбрасывать потоки, не прошедшие проверку, а ставить их после проверенных "
                         "(нужно, если смотрите из России, а сборка идёт на серверах GitHub в США)")
    ap.add_argument("--include-geoblocked", action="store_true",
                    help="не отбрасывать потоки с пометкой geo-blocked (играют только из своей страны; используйте с --no-check или запускайте из России)")
    ap.add_argument("--extra-m3u", action="append", default=None,
                    help="доп. плейлист (URL) для --lineup, например Free-TV/IPTV; можно повторять")
    ap.add_argument("--lineup", default="",
                    help="файл со списком и порядком каналов (см. lineup_tricolor.txt); берутся только они")
    ap.add_argument("--browser", action="store_true",
                    help="плейлист для Lampa в браузере: только https-потоки HLS с разрешённым CORS")
    ap.add_argument("--browser-origin", default="https://lampa.mx",
                    help="с какого адреса веб-Lampa запрашивает потоки (для проверки CORS)")
    ap.add_argument("--epg", action="store_true", help="собрать программу передач (epg.json, epg.xml.gz)")
    ap.add_argument("--epg-source", action="append", default=None,
                    help="XMLTV (URL или файл, .xml/.xml.gz); можно повторять. По умолчанию iptvx.one")
    ap.add_argument("--epg-back-days", type=float, default=3,
                    help="сколько суток прошлой программы хранить для каналов с архивом")
    ap.add_argument("--from-m3u", default="",
                    help="не собирать из iptv-org, а добавить EPG к вашему плейлисту (URL или файл)")
    ap.add_argument("--epg-hours", type=float, default=48, help="на сколько часов вперёд хранить программу")
    ap.add_argument("--aliases", default="aliases.json",
                    help='ручные соответствия: {"id.канала": ["название в EPG", ...]}')
    ap.add_argument("--base-url", default="",
                    help="где лежат файлы (https://raw.githubusercontent.com/USER/REPO/main), нужно для ссылки на EPG в плейлисте")
    args = ap.parse_args(argv)

    log = lambda s: print(s, flush=True)
    if args.from_m3u:
        return run_from_m3u(args, log)
    countries = [c.strip().upper() for c in args.countries.split(",") if c.strip()]
    names = {c: COUNTRY_NAMES.get(c, c) for c in countries}

    channels, logos, cands = collect_candidates(countries, log, args.include_geoblocked)
    origin = args.browser_origin if args.browser else None
    if args.browser:
        before = sum(len(v) for v in cands.values())
        cands = {c: [e for e in v if e["https"]] for c, v in cands.items()}
        cands = {c: v for c, v in cands.items() if v}
        log(f"Режим браузера: оставлено {sum(len(v) for v in cands.values())} из {before} потоков (только https)")
    lineup_map = {}
    if args.lineup:
        groups = {EXTRA_GROUPS[c] for c in countries if c in EXTRA_GROUPS}
        extra = load_extra(args.extra_m3u or [], args.include_geoblocked, args.browser, log, groups or None)
        lineup_map = apply_lineup(load_lineup(args.lineup), channels, cands, log, extra)
        cands = {c: v for c, v in cands.items() if c in lineup_map}
    all_urls = [e["url"] for lst in cands.values() for e in lst]
    log(f"Кандидатов: {len(all_urls)} потоков, {len(cands)} каналов")

    new_state = {}
    if args.no_check:
        alive = {u: True for u in all_urls}
    else:
        log(f"Проверяю потоки ({args.workers} параллельно, таймаут {args.timeout:g} с)…")
        res = run_checks(all_urls, args.workers, args.timeout, log, origin)
        ratio = sum(res.values()) / max(1, len(res))
        log(f"Живых: {sum(res.values())} из {len(res)} ({ratio:.0%})")
        if ratio < (0.01 if args.browser else args.min_alive):
            log("Слишком мало живых потоков: похоже на проблему сети. Плейлист НЕ перезаписан.")
            return 2
        old = load_state(args.state)
        alive = {}
        for u, ok in res.items():
            prev = old.get(u, {})
            if ok:
                new_state[u] = {"fails": 0, "ok": True}
                alive[u] = True
            else:
                fails = prev.get("fails", 0) + 1
                new_state[u] = {"fails": fails, "ok": bool(prev.get("ok"))}
                alive[u] = bool(prev.get("ok")) and fails < args.grace   # даём шанс «моргнувшим»

    keep_unv = args.keep_unverified and not args.browser    # в браузере непроверенный CORS всё равно не сыграет
    rows = []
    for cid, lst in cands.items():
        c = channels[cid]
        good = [e for e in lst if alive.get(e["url"]) or keep_unv]
        good.sort(key=lambda e: (not alive.get(e["url"]), -e["https"], -e["res"]))   # проверенные первыми
        cat = next((CATS[x] for x in c.get("categories") or [] if x in CATS), "Прочее")
        # со списком: порядок, группы и русские названия берутся из файла
        for order, grp, disp in (lineup_map[cid] if lineup_map else [(None, cat, c["name"])]):
            for i, e in enumerate(good[:args.keep]):
                key = (0, order) if lineup_map else (countries.index(c["country"]), CAT_ORDER.index(grp))
                rows.append((key[0], key[1], c["name"].lower(), i, c, grp, e, disp))
    rows.sort(key=lambda r: r[:4])

    if not rows:
        log("Нет ни одного канала. Плейлист НЕ перезаписан.")
        return 2

    out_dir = os.path.dirname(args.out) or "."
    epg_json, epg_xml = os.path.join(out_dir, "epg.json"), os.path.join(out_dir, "epg.xml.gz")
    header = "#EXTM3U"
    if args.epg:
        try:
            build_epg({r[4]["id"]: r[4] for r in rows}, args, epg_json, epg_xml, log)
        except Exception as e:                      # сбой EPG не должен ломать плейлист
            log(f"  ! EPG не обновлён: {e}")
    if os.path.exists(epg_json) and args.base_url:
        base = args.base_url.rstrip("/")
        header += f' x-tvg-url="{base}/epg.xml.gz" x-epg-json="{base}/epg.json"'
    lines = [header]
    for _, _, _, i, c, cat, e, disp in rows:
        title = disp.replace(",", " ") + (" (резерв)" if i else "")
        group = cat if lineup_map else f"{names[c['country']]} · {cat}"
        lines.append(f'#EXTINF:-1 tvg-id="{c["id"]}" tvg-logo="{pick_logo(logos, c["id"]) or c.get("logo", "")}" '
                     f'group-title="{group}",{title}')
        lines.append(e["url"])

    tmp = args.out + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(tmp, args.out)
    if not args.no_check:
        with open(args.state, "w", encoding="utf-8") as f:
            json.dump(new_state, f, ensure_ascii=False, indent=0)

    chans = len({r[4]["id"] for r in rows})
    groups = collections.Counter(f"{names.get(r[4]['country'], r[4]['country'])} · {r[5]}" for r in rows if r[3] == 0)
    summary = [f"**Плейлист обновлён:** {chans} каналов, {len(rows)} потоков, {len(groups)} групп."]
    summary += [f"- {g}: {n}" for g, n in sorted(groups.items())]
    log("\n".join(summary).replace("**", ""))
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write("\n".join(summary) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

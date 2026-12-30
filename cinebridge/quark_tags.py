"""Resolve original languages, genres and film series from public work IDs."""

import json
import re
import time

import httpx

from .quark_sources import IMDB, LABELS, UNAVAILABLE

URL = "https://query.wikidata.org/sparql"
BATCH = 40
DOUBAN = re.compile(r"[0-9]{1,16}")
ENTITY = re.compile(r"Q[0-9]{1,12}")
FILM_SERIES = {"Q24856", "Q56884562", "Q13593818"}
TTL = 30 * 86400
LANGUAGE = {
    "en": "英语",
    "fr": "法语",
    "de": "德语",
    "zh": "中文",
    "ja": "日语",
    "ko": "韩语",
    "es": "西班牙语",
    "ar": "阿拉伯语",
    "ru": "俄语",
    "it": "意大利语",
    "pt": "葡萄牙语",
    "hi": "印地语",
    "nl": "荷兰语",
    "sv": "瑞典语",
    "th": "泰语",
    "pl": "波兰语",
    "tr": "土耳其语",
    "ta": "泰米尔语",
    "da": "丹麦语",
    "fi": "芬兰语",
    "he": "希伯来语",
    "vi": "越南语",
    "id": "印尼语",
    "fa": "波斯语",
    "cs": "捷克语",
    "no": "挪威语",
    "yue": "粤语",
    "cmn": "普通话",
    "nan": "闽南语",
    "wuu": "吴语",
    "hak": "客家话",
    "zxx": "无对白",
}
CHINESE = {"普通话", "粤语", "闽南语", "吴语", "客家话", "汉语", "现代标准汉语", "廣東話", "官话"}


def language_names(code, label):
    name = LANGUAGE.get(code) or {
        "无对话": "无对白",
        "无声": "无对白",
        "美国英语": "英语",
        "广州话": "粤语",
        "粵語": "粤语",
        "官话": "普通话",
        "现代标准汉语": "普通话",
        "英国英语": "英语",
        "汉语普通话": "普通话",
        "臺灣華語": "普通话",
        "台湾话": "闽南语",
        "台湾华语": "普通话",
        "中华民国国语": "普通话",
        "标准汉语": "普通话",
    }.get(label, label)
    if not re.fullmatch(r"[\u3400-\u9fffA-Za-z ·-]{1,24}", name):
        return []
    if name in {"汉语", "中文"}:
        return ["中文"]
    if name in CHINESE:
        return ["中文", name]
    return [name]


def pending(items):
    result = {}
    for item in items:
        uid = (item.get("match") or {}).get("subject") or ""
        if item.get("section") == "creator" or not (IMDB.fullmatch(uid) or DOUBAN.fullmatch(uid)):
            continue
        if time.time() - item.get("tags", {}).get("checked", 0) > TTL:
            result[uid] = True
    return list(result)


def _rows(query):
    try:
        with httpx.stream(
            "GET",
            URL,
            params={"query": query, "format": "json"},
            headers={
                "Accept": "application/sparql-results+json",
                "User-Agent": "Cue/2.1 (https://github.com/JuliusJu572/Cue) personal media catalogue",
            },
            timeout=httpx.Timeout(32, connect=8),
            trust_env=False,
            follow_redirects=False,
        ) as res:
            if res.status_code != 200 or "json" not in res.headers.get("content-type", ""):
                raise ValueError(UNAVAILABLE)
            body = bytearray()
            for part in res.iter_bytes(65536):
                body.extend(part)
                if len(body) > 1024 * 1024:
                    raise ValueError(UNAVAILABLE)

        rows = json.loads(body)["results"]["bindings"]
        if not isinstance(rows, list):
            raise ValueError(UNAVAILABLE)
        return rows
    except (KeyError, AttributeError, TypeError, ValueError, httpx.HTTPError, OSError):
        raise ValueError(UNAVAILABLE) from None


def _id(row, name):
    value = row.get(name, {}).get("value", "").rpartition("/")[-1]
    return value if ENTITY.fullmatch(value) else ""


def _genre(name):
    # Match the existing short Chinese genre names whenever possible. Do
    # not turn every specialist taxonomy on Wikidata into another menu item.
    tag = re.sub(r"(?:电影|电视剧|影视|片)$", "", name)
    tag = {"动画片": "动画", "记录": "纪录片", "纪录": "纪录片", "剧情类": "剧情"}.get(tag, tag)
    for en, zh in LABELS.items():
        if tag in (zh, en, en.lower(), en.lower() + " film"):
            return zh
    return ""


def _labels(ids):
    return _rows(
        "SELECT ?item ?code ?itemLabel WHERE { VALUES ?item { "
        + " ".join("wd:" + uid for uid in sorted(ids))
        + " } OPTIONAL { ?item wdt:P218 ?code } "
        'SERVICE wikibase:label { bd:serviceParam wikibase:language "zh-hans,zh,en". } }'
    )


def _batch(subjects, prop):
    values = " ".join(f'"{sid}"' for sid in subjects)
    rows = _rows(
        "SELECT ?id ?work ?lang ?series ?genre WHERE { VALUES ?id { " + values + " } "
        "?work wdt:" + prop + " ?id. OPTIONAL { ?work wdt:P364 ?lang. } "
        "OPTIONAL { ?work wdt:P179 ?series. } OPTIONAL { ?work wdt:P136 ?genre. } }"
    )
    out = {sid: {"checked": int(time.time()), "languages": [], "genres": []} for sid in subjects}
    rows = [r for r in rows if r["id"]["value"] in out and _id(r, "work")]
    # P179 can also point to broad lists of unrelated works. Only use a
    # series explicitly typed as a film series, animated series or trilogy.
    series = {uid for r in rows if (uid := _id(r, "series"))}
    films = set()
    if series:
        try:
            types = _rows(
                "SELECT ?item ?type WHERE { VALUES ?item { "
                + " ".join("wd:" + uid for uid in sorted(series))
                + " } ?item wdt:P31 ?type. }"
            )
            films = {_id(r, "item") for r in types if _id(r, "type") in FILM_SERIES}
        except ValueError:
            pass
    langs = {uid for r in rows if (uid := _id(r, "lang"))}
    genres = {uid for r in rows if (uid := _id(r, "genre"))}
    terms = langs | genres | films
    try:
        labels = _labels(terms) if terms else []
    except ValueError:
        if not langs or terms == langs:
            raise
        labels = _labels(langs)
    names = {}
    for label in labels:
        uid = _id(label, "item")
        if uid and uid in terms:
            names[uid] = (label.get("code", {}).get("value", ""), label.get("itemLabel", {}).get("value", ""))
    conflicts = set()
    for row in rows:
        sid = row["id"]["value"]
        item = out[sid]
        work = _id(row, "work")
        if "work" in item and item["work"] != work:
            conflicts.add(sid)
            continue
        item["work"] = work
        lang, genre, group = (_id(row, k) for k in ("lang", "genre", "series"))
        for name in language_names(*names.get(lang, ("", ""))):
            if name not in item["languages"] and len(item["languages"]) < 16:
                item["languages"].append(name)
        tag = _genre(names.get(genre, ("", ""))[1])
        if tag and tag not in item["genres"] and len(item["genres"]) < 8:
            item["genres"].append(tag)
        if group in films and "series" not in item:
            name = names.get(group, ("", ""))[1]
            if name and len(name) <= 72 and not ENTITY.fullmatch(name):
                item["series"] = {"id": group, "title": name}
    for sid in conflicts:
        out[sid] = {"checked": int(time.time()), "languages": [], "genres": []}
    return out


def fetch(subjects):
    if (
        not subjects
        or len(subjects) > BATCH
        or not all(
            isinstance(sid, str) and (IMDB.fullmatch(sid) or DOUBAN.fullmatch(sid)) for sid in subjects
        )
    ):
        return {}
    out = {}
    for pattern, prop in ((IMDB, "P345"), (DOUBAN, "P4529")):
        selected = [sid for sid in subjects if pattern.fullmatch(sid)]
        if not selected:
            continue
        try:
            out.update(_batch(selected, prop))
        except (KeyError, AttributeError, TypeError, IndexError, ValueError):
            raise ValueError(UNAVAILABLE) from None
    return out

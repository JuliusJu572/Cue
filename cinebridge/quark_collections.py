"""Local presentation only. A movie can belong to both a series and a director."""

import re
import unicodedata
import uuid
from collections import Counter, defaultdict

from .quark_titles import natural

DIRECTORS = {
    "makoto shinkai": "新海诚",
    "shinkai makoto": "新海诚",
    "新海誠": "新海诚",
    "hayao miyazaki": "宫崎骏",
    "宮崎駿": "宫崎骏",
    "isao takahata": "高畑勋",
    "goro miyazaki": "宫崎吾朗",
    "hiromasa yonebayashi": "米林宏昌",
    "mamoru oshii": "押井守",
    "hirokazu koreeda": "是枝裕和",
    "hirokazu kore eda": "是枝裕和",
    "christopher nolan": "克里斯托弗·诺兰",
    "yimou zhang": "张艺谋",
    "zhang yimou": "张艺谋",
    "denis villeneuve": "丹尼斯·维伦纽瓦",
    "quentin tarantino": "昆汀·塔伦蒂诺",
    "james cameron": "詹姆斯·卡梅隆",
    "rian johnson": "莱恩·约翰逊",
    "robert zemeckis": "罗伯特·泽米吉斯",
    "lana wachowski": "拉娜·沃卓斯基",
    "lilly wachowski": "莉莉·沃卓斯基",
}
# Some sequels have a completely different English title. Handle common
# exceptions without turning a coincidental prefix into a franchise.
SERIES = (
    ("沙丘", r"(?:沙丘|dune)(?:电影)?(?:\s*(?:[123]|[一二三]|ii|iii|part\s*(?:one|two|three)))?"),
    ("黑客帝国", r"(?:黑客帝国|the matrix)(?:\s*(?:[1-4]|reloaded|revolutions|resurrections))?"),
    ("终结者", r"(?:终结者|(?:the )?terminator)(?:\s*(?:20(?:09|18)|[1-6]|salvation|genisys))?"),
    ("利刃出鞘", r"(?:利刃出鞘[1-3]?|knives out|glass onion|wake up dead man)"),
    ("回到未来", r"(?:回到未来|back to the future)(?:\s*(?:[1-3]|part i{1,3}))?"),
    ("指环王", r"(?:指环王|魔戒|the lord of the rings)\s*[1-3]?"),
    ("哈利·波特", r"(?:哈利·?波特|harry potter)(?:[1-8]|与.{2,30}| and the .{2,48})?"),
    ("星球大战", r"(?:星球大战|star wars)(?:[1-9]| episode [ivx]+)?"),
)


def director_name(name):
    key = re.sub(r"[-_]+", " ", name.casefold().strip())
    key = "".join(c for c in unicodedata.normalize("NFD", key) if not unicodedata.combining(c))
    return DIRECTORS.get(key, name.strip())


def facets(item, shelf):
    info = item.get("extra", {})
    directors = [
        director_name(n) for n in re.split(r"、|,\s*| / | & ", info.get("director") or "") if n.strip()
    ]
    tags, custom = item.get("tags", {}), item.get("custom_tags", {})
    info = info.get("info") or ""
    # Some localized summaries combine country, runtime and genre on one line.
    genres = [n.strip() for n in re.split(r"[·、,/]", info) if n.strip()]
    genres = [v for v in genres if len(v) < 15 and not re.search(r"\d|分钟|地区|上映|导演", v)]
    if (item.get("match") or {}).get("subject", "").isdecimal():
        genres = tags.get("genres") or [
            v
            for v in genres
            if v.endswith("片")
            or v
            in {
                "动作",
                "剧情",
                "爱情",
                "喜剧",
                "动画",
                "冒险",
                "犯罪",
                "惊悚",
                "历史",
                "恐怖",
                "科幻",
                "悬疑",
                "战争",
                "奇幻",
                "家庭",
            }
        ]
    return {
        "shelf": item["kind"] if shelf == "animation" else shelf,
        "directors": list(dict.fromkeys(directors))[:6],
        "languages": custom.get("languages") or tags.get("languages", []),
        "custom": custom,
        "genres": custom.get("genres")
        or ((genres or tags.get("genres", []))[:8] if shelf != "creator" else []),
        "franchise": tags.get("series", {}) if item["kind"] == "movie" else {},
    }


def franchise(movie):
    title = re.split(r"[:：]", movie["title"])[0].strip()
    original = re.split(r"[:：]", movie.get("original", ""))[0].strip()
    for label, pattern in SERIES:
        if re.fullmatch(pattern, title, re.I) or (original and re.fullmatch(pattern, original, re.I)):
            return label
    # A suffix must delimit a part, never a year or the whole numeric title.
    base = re.sub(
        r"(?i)(?:\s+part\s+[ivx]+|\s+[ivx]{1,5}|(?<!\d)\s*[1-9]|第[一二三四五六七八九\d]部)$", "", title
    )
    return base.strip() if len(base.strip()) >= 2 else title


def groups(cards):
    """Group public series first. Fill gaps only when a title stem is unambiguous."""
    bins = defaultdict(list)
    stems = defaultdict(set)
    movies = [i for i in cards if i["shelf"] == "movie" and i["matched"]]
    bases = {m["id"]: franchise(m) for m in movies}
    for item in movies:
        series = item.get("franchise") or {}
        if series.get("id"):
            stems[bases[item["id"]].casefold()].add(series["id"])
    for item in movies:
        base = bases[item["id"]]
        key = base.casefold()
        group = (item.get("franchise") or {}).get("id")
        if not group and len(stems[key]) == 1:
            group = next(iter(stems[key]))
        if group or (len(key) >= 2 and not stems[key]):
            bins["saga", group or key].append(item)
        for director in item["directors"]:
            bins["director", director].append(item)
    results = []
    for (kind, key), children in bins.items():
        if len(children) < 2:
            continue
        members = sorted(children, key=lambda m: (m.get("year") or 9999, natural(m["title"])))
        if kind == "saga":
            if len({m["title"].casefold() for m in members}) < 2:
                continue
            stems_used = Counter(bases[m["id"]] for m in members)
            name, count = stems_used.most_common(1)[0]
            if count == 1:
                name = next((m["franchise"]["title"] for m in members if m.get("franchise")), name)
            name = re.sub(r"(?i)(?:电影系列|系列(?:电影)?| film series| trilogy)$", "", name).strip() + "系列"
            # Keep established routes stable when online data fills in later.
            if len(stems_used) == 1 and len(stems[next(iter(stems_used)).casefold()]) <= 1:
                key = next(iter(stems_used)).casefold()
        else:
            name = key
        results.append(
            {
                "id": uuid.uuid5(uuid.NAMESPACE_URL, f"cue-collection/{kind}/{key}").hex,
                "type": kind,
                "title": name,
                "members": [m["id"] for m in members],
            }
        )
    return sorted(results, key=lambda g: (g["type"] != "saga", -len(g["members"]), g["title"]))

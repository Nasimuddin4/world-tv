"""Build the World TV static site from iptv-org API dumps.

  python build.py            build from raw/*.json
  python build.py --fetch    download fresh iptv-org data first
Env WTV_BASE overrides the public base URL (canonical/sitemap).
"""
import datetime, html, json, os, re, shutil, sys, urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
RAW, SITE = os.path.join(ROOT, "raw"), os.path.join(ROOT, "site")
BASE = os.environ.get("WTV_BASE", "https://world-tv-ebon.vercel.app").rstrip("/")
FILES = ["streams", "channels", "logos", "countries", "categories"]
# Free/official cricket channels present in the iptv-org list (exact channel names).
FREETV_URL = "https://raw.githubusercontent.com/Free-TV/IPTV/master/playlist.m3u8"  # official free channels only
CRICKET = {"DD Sports", "Willow", "Willow Sports", "PTV Sports", "T Sports", "Cricket Gold"}

os.makedirs(RAW, exist_ok=True)
if "--fetch" in sys.argv:
    for f in FILES:
        urllib.request.urlretrieve(f"https://iptv-org.github.io/api/{f}.json", os.path.join(RAW, f + ".json"))
    urllib.request.urlretrieve(FREETV_URL, os.path.join(RAW, "freetv.m3u8"))

load = lambda n: json.load(open(os.path.join(RAW, n + ".json"), encoding="utf-8"))
streams, channels, logos, countries, cats = (load(f) for f in FILES)

ch = {c["id"]: c for c in channels}
logo = {}
for l in logos:
    if l["channel"] and l["channel"] not in logo and l["url"].startswith("https"):
        logo[l["channel"]] = l["url"]

qrank = lambda q: int((q or "0p").rstrip("pi") or 0) if (q or "").rstrip("pi").isdigit() else 0
groups = {}
for s in streams:
    u = s["url"]
    if not u.startswith("https://") or s.get("referrer") or s.get("user_agent"):
        continue
    c = ch.get(s["channel"]) if s["channel"] else None
    if c and (c["is_nsfw"] or c["closed"]):
        continue
    key = s["channel"] or s["title"]
    g = groups.setdefault(key, {"c": c, "title": s["title"], "urls": []})
    g["urls"].append((qrank(s["quality"]), s["quality"] or "", u))

# ---------- Free-TV/IPTV (github.com/Free-TV/IPTV): only officially free channels ----------
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/130 Safari/537.36", "Cookie": "CONSENT=YES+1; SOCS=CAI"}


def yt_resolve(u):
    """Return an official embed URL for a YouTube/Dailymotion live link, or None."""
    m = re.search(r"dailymotion\.com/video/([a-zA-Z0-9]+)", u)
    if m:
        return f"https://geo.dailymotion.com/player.html?video={m.group(1)}"
    m = re.search(r"youtube\.com/watch\?v=([\w-]{11})", u) or re.search(r"youtu\.be/([\w-]{11})", u)
    if m:
        return f"https://www.youtube-nocookie.com/embed/{m.group(1)}?autoplay=1"
    m = re.search(r"youtube\.com/channel/(UC[\w-]{22})", u)
    if not m:
        try:
            page = urllib.request.urlopen(urllib.request.Request(re.sub(r"/live/?$", "", u), headers=UA), timeout=15).read().decode("utf-8", "ignore")
            m = re.search(r'<link rel="canonical" href="https://www\.youtube\.com/channel/(UC[\w-]{22})"', page) or re.search(r'"externalId":"(UC[\w-]{22})"', page)
        except Exception:
            m = None
    return f"https://www.youtube-nocookie.com/embed/live_stream?channel={m.group(1)}&autoplay=1" if m else None


# Resolved embed URLs are cached in a committed file so a CI run where YouTube blocks lookups keeps them.
YT_CACHE = os.path.join(ROOT, "embed_cache.json")
yt_cache = json.load(open(YT_CACHE, encoding="utf-8")) if os.path.exists(YT_CACHE) else {}


def yt_cached(u):
    r = yt_resolve(u)
    return r or yt_cache.get(u)


ftv_path = os.path.join(RAW, "freetv.m3u8")
ftv_added = ftv_new = 0
if os.path.exists(ftv_path):
    import concurrent.futures as cf
    lines = open(ftv_path, encoding="utf-8").read().splitlines()
    ents, inf = [], None
    for l in lines:
        if l.startswith("#EXTINF"):
            inf = l
        elif inf and l.strip() and not l.startswith("#"):
            ents.append((inf, l.strip())); inf = None
    attr = lambda inf, k: (re.search(k + r'="([^"]*)"', inf) or [None, ""])[1]
    ents = [e for e in ents if e[1].startswith("https://") and not attr(e[0], "group-title").startswith("VOD")]
    embeds = [e[1] for e in ents if re.search(r"youtu|dailymotion", e[1])]
    with cf.ThreadPoolExecutor(16) as ex:
        emb = dict(zip(embeds, ex.map(yt_cached, embeds)))
    json.dump({k: v for k, v in sorted(emb.items()) if v}, open(YT_CACHE, "w", encoding="utf-8"), indent=0)
    code_ok = {c["code"] for c in countries}
    by_name = {}
    for k, g in groups.items():
        nm = (g["c"]["name"] if g["c"] else g["title"]).lower()
        by_name.setdefault((nm, g["c"]["country"] if g["c"] else ""), k)
    known_urls = {x[2] for g in groups.values() for x in g["urls"]}
    for inf, u in ents:
        raw_name = inf.rsplit(",", 1)[-1]
        geo, sd = "Ⓖ" in raw_name, "Ⓢ" in raw_name
        name = re.sub(r"[①-⓿]", "", re.sub(r"\s*\[[^\]]*\]", "", raw_name)).strip()
        if u in emb:
            u, q, rank = emb[u], ("Dailymotion" if "dailymotion" in u else "YouTube"), -1
            if not u:
                continue
        elif ".m3u8" in u:
            q, rank = ("SD" if sd else ""), 0
        else:
            continue
        if geo:
            q = (q + " geo").strip()
        if u in known_urls:
            continue
        tid = attr(inf, "tvg-id")
        cc = attr(inf, "tvg-country").split(";")[0].upper()
        cc = cc if cc in code_ok else ""
        if tid in ch:
            if ch[tid]["is_nsfw"] or ch[tid]["closed"]:
                continue
            key = tid
            groups.setdefault(key, {"c": ch[tid], "title": name, "urls": []})
        else:
            key = by_name.get((name.lower(), cc))
            if not key:
                grp = attr(inf, "group-title").lower()
                key = f"ftv:{cc}:{name}"
                by_name[(name.lower(), cc)] = key
                groups[key] = {"c": {"name": name, "country": cc, "categories": [grp] if grp in {c["id"] for c in cats} else [],
                                     "is_nsfw": False, "closed": False}, "title": name, "urls": []}
                logo_url = attr(inf, "tvg-logo")
                if logo_url.startswith("https"):
                    logo[key] = logo_url
                ftv_new += 1
        groups[key]["urls"].append((rank, q, u))
        known_urls.add(u)
        ftv_added += 1

cat_ids = [c["id"] for c in cats]
cidx = {c: i for i, c in enumerate(cat_ids)}
items = []
for key, g in groups.items():
    c = g["c"]
    seen, urls = set(), []
    for x in sorted(g["urls"], key=lambda x: -x[0]):
        if x[2] not in seen:
            seen.add(x[2]); urls.append(x)
    is_sport = bool(c and "sports" in c["categories"])
    urls = urls[: 25 if is_sport else 10]
    items.append([
        c["name"] if c else g["title"],
        c["country"] if c else "",
        [cidx[x] for x in (c["categories"] if c else []) if x in cidx],
        logo.get(key, "") if c else "",
        [[q, u] for _, q, u in urls],
    ])
items.sort(key=lambda x: x[0].lower())
used = {i[1] for i in items}
country_list = [[c["code"], c["name"], c["flag"]] for c in countries if c["code"] in used]
cat_names = [c["name"] for c in cats]
combo = {}
for i in items:
    for x in i[2]:
        if i[1] and cat_names[x] != "XXX":
            combo.setdefault((i[1], x), []).append(i)
combo = {k: v for k, v in combo.items() if len(v) >= 8}  # country + category pages worth having
data = {
    "combos": [f"{c}:{x}" for c, x in sorted(combo)],
    "countries": country_list,
    "categories": cat_names,
    "cricket": sorted({i[0] for i in items if i[0] in CRICKET}),
    "channels": items,
}

# ---------- write site ----------
for d in ("country", "category", "cricket"):
    shutil.rmtree(os.path.join(SITE, d), ignore_errors=True)
os.makedirs(SITE, exist_ok=True)
json.dump(data, open(os.path.join(SITE, "data.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))

TPL = open(os.path.join(ROOT, "template.html"), encoding="utf-8").read()
E = lambda s: html.escape(s, quote=True)
slug = lambda s: re.sub(r"^-|-$", "", re.sub(r"[^a-z0-9]+", "-", s.lower()))
cname = {c[0]: (c[1], c[2]) for c in country_list}
today = datetime.date.today().isoformat()
ccount = {}
for i in items:
    ccount[i[1]] = ccount.get(i[1], 0) + 1
catcount = {}
for i in items:
    for x in i[2]:
        catcount[x] = catcount.get(x, 0) + 1
live_cats = [(i, n) for i, n in enumerate(cat_names) if catcount.get(i) and n != "XXX"]

cat_links = "".join(f'<li><a href="/category/{slug(n)}/">{E(n)} TV</a></li>' for i, n in live_cats)
cat_links += '<li><a href="/cricket/">Cricket TV</a></li>'
country_links = "".join(
    f'<li><a href="/country/{code.lower()}/">{flag} {E(name)}</a></li>'
    for code, name, flag in sorted(country_list, key=lambda c: c[1]))


def card(c):
    co = cname.get(c[1])
    meta = (f"{co[1]} {E(co[0])}" if co else "🌐") + (" · " + E(", ".join(cat_names[x] for x in c[2])) if c[2] else "")
    lg = f'<img loading="lazy" src="{E(c[3])}" alt="{E(c[0])} logo">' if c[3] else f'<div class="ph">{E(c[0][:1] or "?")}</div>'
    return f'<div class="card"><div class="lg">{lg}</div><h3 class="n">{E(c[0])}</h3><div class="m">{meta}</div></div>'


def links(pairs):
    return "".join(f'<a href="{p}">{E(t)}</a>' for p, t in pairs)


def page(path, title, desc, h1, intro, chans, preset, popular="", about="", crumb=None):
    url = BASE + path
    ld = [{"@context": "https://schema.org", "@type": "WebSite", "name": "World TV", "url": BASE + "/",
           "potentialAction": {"@type": "SearchAction", "target": BASE + "/?q={search_term_string}",
                               "query-input": "required name=search_term_string"}}]
    if path != "/":
        ld.append({"@context": "https://schema.org", "@type": "CollectionPage", "name": h1, "url": url, "description": desc,
                   "breadcrumb": {"@type": "BreadcrumbList", "itemListElement": [
                       {"@type": "ListItem", "position": 1, "name": "World TV", "item": BASE + "/"},
                       *([{"@type": "ListItem", "position": 2, "name": crumb[1], "item": BASE + crumb[0]}] if crumb else []),
                       {"@type": "ListItem", "position": 3 if crumb else 2, "name": h1, "item": url}]}})
    preset = dict(preset, path=path, title=title)
    out = TPL
    for k, v in {
        "TITLE": E(title), "DESC": E(desc), "CANON": url, "BASE": BASE, "H1": E(h1), "INTRO": E(intro),
        "COUNT": f"{len(chans):,} channels", "CARDS": "".join(card(c) for c in chans[:120]),
        "CATLINKS": cat_links, "COUNTRYLINKS": country_links, "UPDATED": today, "POPULAR": popular, "ABOUT": about,
        "JSONLD": json.dumps(ld, ensure_ascii=False).replace("</", "<\\/"),
        "PRESET": json.dumps(preset, ensure_ascii=False).replace("</", "<\\/"),
    }.items():
        out = out.replace("{{" + k + "}}", v)
    fp = os.path.join(SITE, path.strip("/"), "index.html")
    os.makedirs(os.path.dirname(fp), exist_ok=True)
    open(fp, "w", encoding="utf-8").write(out)
    return path


def names(chans, n=5):
    return ", ".join(c[0] for c in chans[:n])


by_src = lambda L: sorted(L, key=lambda c: (-len(c[4]), c[0].lower()))
paths = []
catslug = lambda i: slug(cat_names[i])
top_c = [c for c in sorted(ccount, key=lambda c: -ccount[c]) if c in cname]
top_cats = [n for n in ("News", "Sports", "Movies", "Music", "Kids", "Entertainment", "Documentary", "Religious") if catcount.get(cat_names.index(n))]
home_links = links([(f"/category/{slug(n)}/", f"{n} live TV") for n in top_cats] + [("/cricket/", "Cricket live TV")]
                   + [(f"/country/{c.lower()}/", f"{cname[c][0]} live TV") for c in dict.fromkeys(top_c[:12] + ["BD", "PK"]) if c in cname])
home_about = f"""<section class="about"><h2>About live TV on World TV</h2>
<p>World TV is a free live TV guide and player. It brings {len(items):,} publicly available channels from {len(country_list)} countries into one page, so you can watch live TV online in your browser on a phone, tablet, laptop or smart TV.</p>
<h3>How do I watch live TV online for free?</h3><p>Search for a channel, or choose a country or category, then tap the channel to start the live stream. There is nothing to install and no account to create.</p>
<h3>Which live TV channels can I watch?</h3><p>News, sports, cricket, movies, music, kids, documentary, religious and general channels. The list is refreshed every day.</p>
<h3>Why is a channel not playing?</h3><p>Some broadcasters stop their stream for a while or limit it to their own country. When a channel has more than one source, the player tries the next one automatically.</p></section>"""
paths.append(page("/", f"Live TV – Watch {len(items):,} Free TV Channels Online | World TV",
                  f"Watch live TV online free: {len(items):,} channels from {len(country_list)} countries. Live news, sports, cricket, movies, kids and music. No sign-up.",
                  "Watch Live TV Online Free",
                  f"Stream {len(items):,} free, publicly available live TV channels from {len(country_list)} countries in your browser. Search by name or browse by country and category.",
                  items, {}, home_links, home_about))
for code, name, flag in country_list:
    L = [i for i in items if i[1] == code]
    mine = sorted((x for c, x in combo if c == code), key=lambda x: -len(combo[code, x]))
    paths.append(page(f"/country/{code.lower()}/", f"{name} Live TV – Watch {len(L):,} Free Channels Online | World TV" if len(L) > 1 else f"{name} Live TV – Watch Online Free | World TV",
                      f"Watch {name} live TV online free: {names(L)}{' and more' if len(L) > 5 else ''}. Free streaming, no sign-up.",
                      f"{name} Live TV Channels",
                      f"Watch {len(L):,} free {name} TV channel{'s' if len(L) > 1 else ''} live online, including {names(L)}.",
                      L, {"country": code},
                      links((f"/country/{code.lower()}/{catslug(x)}/", f"{name} {cat_names[x].lower()} TV") for x in mine)))
for (code, x), L in sorted(combo.items()):
    name, n = cname[code][0], cat_names[x]
    others = [y for c, y in combo if c == code and y != x]
    paths.append(page(f"/country/{code.lower()}/{catslug(x)}/", f"{name} {n} Live TV – {len(L):,} Free Channels | World TV",
                      f"Watch {len(L):,} {name} {n.lower()} TV channels live online free: {names(L)} and more. No sign-up.",
                      f"{name} {n} Live TV Channels",
                      f"{len(L):,} free {n.lower()} channels from {name}, including {names(L)}.",
                      L, {"country": code, "cat": x},
                      links([(f"/country/{code.lower()}/", f"All {name} TV"), (f"/category/{catslug(x)}/", f"All {n.lower()} TV")]
                            + [(f"/country/{code.lower()}/{catslug(y)}/", f"{name} {cat_names[y].lower()} TV") for y in others]),
                      crumb=(f"/country/{code.lower()}/", f"{name} Live TV Channels")))
for i, n in live_cats:
    L = [c for c in items if i in c[2]]
    if n == "Sports":
        L = by_src(L)
    mine = sorted((c for c, x in combo if x == i), key=lambda c: -len(combo[c, i]))[:24]
    paths.append(page(f"/category/{slug(n)}/", f"{n} Live TV – Watch {len(L):,} Free Channels Online | World TV",
                      f"Watch {n.lower()} live TV online free: {len(L):,} channels from around the world, including {names(L)}.",
                      f"{n} Live TV Channels",
                      f"Free live {n.lower()} TV from around the world, including {names(L)}.",
                      L, {"cat": i}, links((f"/country/{c.lower()}/{slug(n)}/", f"{cname[c][0]} {n.lower()} TV") for c in mine)))
L = by_src([c for c in items if c[0] in CRICKET])
paths.append(page("/cricket/", f"Live Cricket TV Channels – Watch Free Cricket TV Online | World TV",
                  f"Watch free live cricket TV channels online: {names(L, 6)}. Free, official streams in your browser.",
                  "Live Cricket TV Channels",
                  f"Free and official live cricket channels: {names(L, 6)}. Live match coverage depends on each broadcaster's rights in your country.",
                  L, {"cricket": 1}, links([("/category/sports/", "All sports TV")] + [(f"/country/{c.lower()}/", f"{cname[c][0]} live TV") for c in ("IN", "PK", "BD") if c in cname])))

sm = ['<?xml version="1.0" encoding="UTF-8"?>', '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
for p in paths:
    pr = "1.0" if p == "/" else "0.8" if p.startswith(("/category", "/cricket")) else "0.6"
    sm.append(f"<url><loc>{BASE}{p}</loc><lastmod>{today}</lastmod><changefreq>daily</changefreq><priority>{pr}</priority></url>")
sm.append("</urlset>")
open(os.path.join(SITE, "sitemap.xml"), "w", encoding="utf-8").write("\n".join(sm))
open(os.path.join(SITE, "robots.txt"), "w", encoding="utf-8").write(f"User-agent: *\nAllow: /\n\nSitemap: {BASE}/sitemap.xml\n")
open(os.path.join(SITE, "favicon.svg"), "w", encoding="utf-8").write(
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect x="4" y="12" width="56" height="38" rx="8" fill="#141821" stroke="#4f8cff" stroke-width="4"/>'
    '<path d="M24 58h16M32 50v8" stroke="#4f8cff" stroke-width="4" stroke-linecap="round"/><circle cx="32" cy="31" r="7" fill="#ff4d5e"/></svg>')

json.dump({"name": "World TV – Live TV", "short_name": "World TV", "description": "Free live TV channels from around the world",
           "start_url": "/", "display": "standalone", "background_color": "#0b0d12", "theme_color": "#0b0d12",
           "icons": [{"src": f"/icon-{s}.png", "sizes": f"{s}x{s}", "type": "image/png"} for s in (192, 512)]},
          open(os.path.join(SITE, "manifest.webmanifest"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
for s in (192, 512):
    ip = os.path.join(SITE, f"icon-{s}.png")
    if not os.path.exists(ip):
        try:
            from PIL import Image, ImageDraw
            im = Image.new("RGB", (512, 512), "#0b0d12")
            dr = ImageDraw.Draw(im)
            dr.rounded_rectangle((80, 130, 432, 350), 40, fill="#141821", outline="#4f8cff", width=24)
            dr.line((256, 350, 256, 400), fill="#4f8cff", width=24)
            dr.line((180, 405, 332, 405), fill="#4f8cff", width=24)
            dr.ellipse((214, 198, 298, 282), fill="#ff4d5e")
            im.resize((s, s), Image.LANCZOS).save(ip, optimize=True)
        except ImportError:
            pass

og = os.path.join(SITE, "og.png")
if not os.path.exists(og):
    try:
        from PIL import Image, ImageDraw, ImageFont
        im = Image.new("RGB", (1200, 630), "#0b0d12")
        dr = ImageDraw.Draw(im)
        try:
            big, sm_f = ImageFont.truetype("arialbd.ttf", 120), ImageFont.truetype("arial.ttf", 46)
        except OSError:
            big = sm_f = ImageFont.load_default()
        dr.ellipse((110, 225, 170, 285), fill="#ff4d5e")
        dr.text((200, 185), "World TV", font=big, fill="#e8ebf2")
        dr.text((112, 360), "Free live TV channels from around the world", font=sm_f, fill="#8b93a7")
        dr.text((112, 430), "News · Sports · Cricket · Movies · Kids · Music", font=sm_f, fill="#4f8cff")
        im.save(og, optimize=True)
    except ImportError:
        pass

print("Free-TV: +%d sources, %d new channels" % (ftv_added, ftv_new))
print(len(items), "channels,", len(country_list), "countries,", len(paths), "pages,",
      os.path.getsize(os.path.join(SITE, "data.json")) // 1024, "KB data")

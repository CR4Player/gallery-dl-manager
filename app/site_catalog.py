"""Single source of truth for site metadata (label, domains, aliases).

Historically label/domain/alias knowledge lived in four places:
``app/insights.py``'s ``BUILTIN_EXTRACTORS``/``SITE_DOMAINS``,
``app/static/js/util.js``'s mirror of both, ``app/site_schema.py``'s alias
assignments, and ``app/static/js/site-icons.js``'s ``SITE_ALIASES``.  Keeping
them in sync by hand drifted (e.g. ``x`` and ``e926`` were curated but had no
catalog entry, and unlisted extractors got a guessed ``<key>.com`` domain).

Everything now derives from this module.  ``GET /api/site-schemas`` publishes
it to the browser so the frontend never needs a hardcoded copy.
"""

from __future__ import annotations

from typing import Any

#: site key -> {"label": str, "domains": [str, ...], "aliases": [str, ...]}
#:
#: ``aliases`` are alternative gallery-dl extractor keys accepted by
#: gallery-dl that should be treated as this site everywhere in the UI.
SITE_CATALOG: dict[str, dict[str, Any]] = {
    "twitter": {
        "label": "Twitter / X",
        "domains": ["twitter.com", "x.com", "mobile.twitter.com", "pbs.twimg.com", "t.co"],
        "aliases": ["x"],
    },
    "bluesky": {
        "label": "Bluesky",
        "domains": ["bsky.app", "bsky.social"],
        "aliases": ["bsky"],
    },
    "pixiv": {"label": "Pixiv", "domains": ["pixiv.net", "pximg.net"], "aliases": []},
    "fanbox": {"label": "Pixiv FANBOX", "domains": ["fanbox.cc"], "aliases": ["pixivfanbox"]},
    "patreon": {"label": "Patreon", "domains": ["patreon.com"], "aliases": []},
    "rule34": {"label": "Rule34", "domains": ["rule34.xxx"], "aliases": []},
    "instagram": {"label": "Instagram", "domains": ["instagram.com"], "aliases": []},
    "deviantart": {"label": "DeviantArt", "domains": ["deviantart.com"], "aliases": []},
    "danbooru": {"label": "Danbooru", "domains": ["danbooru.donmai.us"], "aliases": []},
    "kemonoparty": {
        "label": "Kemono",
        "domains": ["kemono.su", "kemono.party", "coomer.su"],
        "aliases": ["kemono", "coomer"],
    },
    "reddit": {"label": "Reddit", "domains": ["reddit.com", "redd.it"], "aliases": []},
    "tumblr": {"label": "Tumblr", "domains": ["tumblr.com"], "aliases": []},
    "weibo": {"label": "微博 Weibo", "domains": ["weibo.com", "weibo.cn"], "aliases": ["sinaweibo"]},
    "gelbooru": {"label": "Gelbooru", "domains": ["gelbooru.com"], "aliases": []},
    "e621": {"label": "e621", "domains": ["e621.net"], "aliases": ["e926"]},
    "misskey": {"label": "Misskey", "domains": ["misskey.io"], "aliases": []},
    "bilibili": {"label": "Bilibili", "domains": ["bilibili.com", "b23.tv"], "aliases": []},
    "artstation": {"label": "ArtStation", "domains": ["artstation.com"], "aliases": []},
    "behance": {"label": "Behance", "domains": ["behance.net"], "aliases": []},
    "bunkr": {"label": "Bunkr", "domains": ["bunkr.si", "bunkr.cr"], "aliases": []},
    "catbox": {"label": "Catbox", "domains": ["catbox.moe"], "aliases": []},
    "civitai": {"label": "Civitai", "domains": ["civitai.com"], "aliases": []},
    "cyberdrop": {"label": "Cyberdrop", "domains": ["cyberdrop.me"], "aliases": []},
    "derpibooru": {"label": "Derpibooru", "domains": ["derpibooru.org"], "aliases": []},
    "ehentai": {"label": "E-Hentai", "domains": ["e-hentai.org"], "aliases": []},
    "exhentai": {"label": "ExHentai", "domains": ["exhentai.org"], "aliases": []},
    "fantia": {"label": "Fantia", "domains": ["fantia.jp"], "aliases": []},
    "flickr": {"label": "Flickr", "domains": ["flickr.com"], "aliases": []},
    "furaffinity": {"label": "Fur Affinity", "domains": ["furaffinity.net"], "aliases": []},
    "hentaifoundry": {"label": "Hentai Foundry", "domains": ["hentai-foundry.com"], "aliases": []},
    "hitomi": {"label": "Hitomi.la", "domains": ["hitomi.la"], "aliases": []},
    "imgur": {"label": "Imgur", "domains": ["imgur.com"], "aliases": []},
    "inkbunny": {"label": "Inkbunny", "domains": ["inkbunny.net"], "aliases": []},
    "iwara": {"label": "Iwara", "domains": ["iwara.tv"], "aliases": []},
    "lofter": {"label": "LOFTER", "domains": ["lofter.com"], "aliases": []},
    "mangadex": {"label": "MangaDex", "domains": ["mangadex.org"], "aliases": []},
    "mastodon": {"label": "Mastodon", "domains": ["mastodon.social"], "aliases": []},
    "nhentai": {"label": "nhentai", "domains": ["nhentai.net"], "aliases": []},
    "nijie": {"label": "Nijie", "domains": ["nijie.info"], "aliases": []},
    "paheal": {"label": "Rule34 Paheal", "domains": ["rule34.paheal.net"], "aliases": []},
    "pinterest": {"label": "Pinterest", "domains": ["pinterest.com"], "aliases": []},
    "plurk": {"label": "Plurk", "domains": ["plurk.com"], "aliases": []},
    "poipiku": {"label": "Poipiku", "domains": ["poipiku.com"], "aliases": []},
    "rule34us": {"label": "Rule34.us", "domains": ["rule34.us"], "aliases": []},
    "rule34xyz": {"label": "Rule34.xyz", "domains": ["rule34.xyz"], "aliases": []},
    "safebooru": {"label": "Safebooru", "domains": ["safebooru.org"], "aliases": []},
    "sankaku": {"label": "Sankaku Complex", "domains": ["chan.sankakucomplex.com", "sankaku.app"], "aliases": []},
    "skeb": {"label": "Skeb", "domains": ["skeb.jp"], "aliases": []},
    "subscribestar": {"label": "SubscribeStar", "domains": ["subscribestar.adult", "subscribestar.com"], "aliases": []},
    "threads": {"label": "Threads", "domains": ["threads.net"], "aliases": []},
    "tiktok": {"label": "TikTok", "domains": ["tiktok.com"], "aliases": []},
    "tsumino": {"label": "Tsumino", "domains": ["tsumino.com"], "aliases": []},
    "unsplash": {"label": "Unsplash", "domains": ["unsplash.com"], "aliases": []},
    "vk": {"label": "VK", "domains": ["vk.com"], "aliases": []},
    "wallhaven": {"label": "Wallhaven", "domains": ["wallhaven.cc"], "aliases": []},
    "weasyl": {"label": "Weasyl", "domains": ["weasyl.com"], "aliases": []},
    "xfolio": {"label": "Xfolio", "domains": ["xfolio.jp"], "aliases": []},
    "yandere": {"label": "yande.re", "domains": ["yande.re"], "aliases": []},
    "zerochan": {"label": "Zerochan", "domains": ["zerochan.net"], "aliases": []},
}

#: alias -> canonical site key, generated once.
SITE_ALIASES: dict[str, str] = {
    alias: key for key, entry in SITE_CATALOG.items() for alias in entry["aliases"]
}

#: canonical key -> domains, for the code paths that want a plain mapping.
SITE_DOMAINS: dict[str, list[str]] = {key: list(entry["domains"]) for key, entry in SITE_CATALOG.items()}

#: canonical key -> display label.
SITE_LABELS: dict[str, str] = {key: entry["label"] for key, entry in SITE_CATALOG.items()}


def canonical_site(site: str) -> str:
    """Map an extractor alias (``x``, ``e926``, ``kemono``) to its canonical key."""
    key = str(site or "").strip().lower()
    return SITE_ALIASES.get(key, key)


def get_site_label(site: str) -> str:
    """Display label for a site key, falling back to the raw key."""
    key = canonical_site(site)
    return SITE_LABELS.get(key) or str(site or "").strip().lower()


def domain_candidates_for_site(site: str) -> list[str]:
    """Domains for a site key.

    Returns a bare list (no guessed ``<key>.com``) so callers can tell a known
    site from an unknown one; an empty list means "no catalog entry".
    """
    key = canonical_site(site)
    return list(SITE_DOMAINS.get(key) or [])

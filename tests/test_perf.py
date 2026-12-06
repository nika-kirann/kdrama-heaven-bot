"""Performance work: lighter MyDramaList thumbs, gzip, long-lived versioned asset cache, indexes."""
import gzip
import urllib.request

from sqlalchemy import inspect, text

from tests.test_admin_web import web  # noqa: F401
from tests.test_public_site import raw, seed
from web import public as P


def _open(web, path, headers=None):
    req = urllib.request.Request(web.base + path, headers=headers or {}, method="GET")
    op = urllib.request.build_opener()
    try:
        with op.open(req, timeout=5) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def test_poster_src_rewrites_large_mdl_only():
    big = "https://i.mydramalist.com/JjB60o_4f.jpg"
    mid = "https://i.mydramalist.com/JjB60o_4e.jpg"
    card = "https://i.mydramalist.com/JjB60o_4c.jpg"
    tiny = "https://i.mydramalist.com/JjB60o_4t.jpg"
    raw_u = "https://i.mydramalist.com/JkD8Xf.jpg"
    other = "https://img.example/p.jpg?a=1"
    assert P.poster_src(big, "card") == card
    assert P.poster_src(mid, "card") == card
    assert P.poster_src(card, "card") == card
    assert P.poster_src(tiny, "card") == tiny
    assert P.poster_src(raw_u, "card") == raw_u
    assert P.poster_src(other, "card") == other
    assert P.poster_src(big, "blur") == tiny
    assert P.poster_src(card, "blur") == tiny
    assert P.poster_src(raw_u, "blur") == raw_u
    assert P.poster_src(other, "blur") == other
    assert P.poster_src(None) == ""
    assert P.ASSET_V == "14"


def test_pages_use_card_and_blur_thumbs_with_dimensions(web):
    url = "https://i.mydramalist.com/JjB60o_4f.jpg"
    d = web.db.add_drama(title="Huge Poster Show", status="Ongoing", year=2025,
                         web_poster_url=url, episodes={1: [("720p", "https://x/1.mkv", "part")]})
    P.invalidate()
    home = raw(web, "/")[2]
    page = raw(web, f"/drama/{d.id}")[2]
    # cards / hero tile use the 4c thumb; blur backdrops use the tiny 4t thumb
    assert "JjB60o_4c.jpg" in home and "JjB60o_4t.jpg" in home
    assert "JjB60o_4c.jpg" in page and "JjB60o_4t.jpg" in page
    assert 'class="bgimg" src="https://i.mydramalist.com/JjB60o_4t.jpg"' in home
    assert 'class="bgimg" src="https://i.mydramalist.com/JjB60o_4t.jpg"' in page
    assert 'class="bgimg" src="https://i.mydramalist.com/JjB60o_4f.jpg"' not in home + page
    # stored / Open Graph URL stays the original so share previews stay sharp
    assert 'property="og:image" content="https://i.mydramalist.com/JjB60o_4f.jpg"' in page
    assert 'width="400" height="600"' in home
    assert 'width="160" height="240"' in home and 'width="160" height="240"' in page
    api = raw(web, "/api/search?q=Huge+Poster")[2]
    assert "JjB60o_4c.jpg" in api and "JjB60o_4f.jpg" not in api


def test_versioned_css_js_are_immutable_and_gzipped(web):
    st, hdrs, body = raw(web, f"/static/public.css?v={P.ASSET_V}")
    # raw() does not send Accept-Encoding, so the body stays plain text
    assert st == 200 and "max-age=31536000" in hdrs["Cache-Control"] and "immutable" in hdrs["Cache-Control"]
    assert "content-visibility" in body and "skel-card" in body
    st, hdrs, js = raw(web, f"/static/public.js?v={P.ASSET_V}")
    assert st == 200 and "max-age=31536000" in hdrs["Cache-Control"]
    assert "onScreen" in js and "IntersectionObserver" in js

    st, hdrs, raw_bytes = _open(web, f"/static/public.css?v={P.ASSET_V}",
                                headers={"Accept-Encoding": "gzip"})
    assert st == 200 and hdrs.get("Content-Encoding") == "gzip"
    assert "Accept-Encoding" in hdrs.get("Vary", "")
    plain = gzip.decompress(raw_bytes).decode()
    assert "content-visibility" in plain
    assert len(raw_bytes) < len(plain)

    # Cloudflare already compresses at the edge — don't pre-gzip
    st, hdrs, raw_bytes = _open(web, f"/static/public.css?v={P.ASSET_V}",
                                headers={"Accept-Encoding": "gzip", "CF-Ray": "test-ray"})
    assert st == 200 and "gzip" not in (hdrs.get("Content-Encoding") or "")
    assert raw_bytes.decode().startswith("/*") or "skel-card" in raw_bytes.decode()

    # images keep the existing week-long cache and are never gzipped
    st, hdrs, _ = raw(web, f"/static/logo.webp?v={P.ASSET_V}")
    assert st == 200 and hdrs["Content-Type"].startswith("image/webp")
    assert "max-age=604800" in hdrs["Cache-Control"]


def test_html_gzip_and_home_keeps_cta(web):
    a, b = seed(web.db)
    st, hdrs, data = _open(web, "/", headers={"Accept-Encoding": "gzip"})
    assert st == 200 and hdrs.get("Content-Encoding") == "gzip"
    html = gzip.decompress(data).decode()
    assert 'id="hero"' in html and "Watch latest episode" not in html
    body = raw(web, f"/drama/{b.id}")[2]
    assert "Start EP 1" in body and "Watch latest episode" not in body
    assert "<h1>Squid Game</h1>" in body and "Squid Game (2021)" not in body


def test_sqlite_perf_indexes_exist(web):
    names = {ix["name"] for ix in inspect(web.db.engine).get_indexes("dramas")}
    assert "ix_dramas_deleted_updated" in names
    names = {ix["name"] for ix in inspect(web.db.engine).get_indexes("episodes")}
    assert "ix_episodes_created_at" in names
    names = {ix["name"] for ix in inspect(web.db.engine).get_indexes("episode_links")}
    assert "ix_episode_links_episode_id" in names
    # IF NOT EXISTS stays idempotent when migrate runs again
    web.db._ensure_indexes()
    with web.db.engine.begin() as c:
        rows = c.execute(text("SELECT name FROM sqlite_master WHERE type='index' AND name LIKE 'ix_%'")).all()
    assert {r[0] for r in rows} >= {
        "ix_dramas_deleted_updated", "ix_episodes_created_at", "ix_episode_links_episode_id",
    }

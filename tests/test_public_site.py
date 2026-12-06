"""Public catalog website: home, search API, drama page quality picker, link redirects, 404, escaping."""
import json
import re
import urllib.request

import pytest

from tests.test_admin_web import web  # noqa: F401  (fixture: server + db + fake bot)
from web import public as P


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def raw(web, path):
    op = urllib.request.build_opener(NoRedirect)
    try:
        with op.open(web.base + path, timeout=5) as r:
            return r.status, dict(r.headers), r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read().decode("utf-8", "replace")


def seed(db):
    a = db.add_drama(title="Lovely Runner", status="Completed", year=2024, genres="Romance, Fantasy",
                     total_episodes=2, synopsis="Time travel romance.",
                     episodes={1: [("720p", "https://cdn.x/lr1-720.mkv", "part")],
                               2: [("720p", "https://cdn.x/lr2-720.mkv", "part")]})
    b = db.add_drama(title="Squid Game", status="Ongoing", year=2021, total_episodes=9,
                     episodes={1: [("480p", "https://cdn.x/sg1-480.mkv", "part"),
                                   ("1080p", "https://cdn.x/sg1-1080-p1.mkv", "part"),
                                   ("1080p", "https://cdn.x/sg1-1080-p2.mkv", "part"),
                                   ("1080p", "https://mirror.x/sg1-1080.mkv", "mirror")]})
    db.update_drama(b.id, next_ep_date="2099-11-11", air_time="20:00")
    P.invalidate()
    return a, b


def test_home_lists_rows_and_full_next_date(web):
    a, b = seed(web.db)
    st, hdrs, body = raw(web, "/")
    assert st == 200 and hdrs["Content-Type"].startswith("text/html")
    for s in ("New this week", "Ongoing", "Completed", "Lovely Runner", "Squid Game", 'href="/drama/'):
        assert s in body
    assert 'id="continue" hidden' in body and "Continue watching" in body
    assert "Trending this week" not in body  # no clicks yet
    assert "Latest updates" not in body      # weekly activity replaces this row
    assert "November 11, 2099" in body and "days" not in body.lower().split("<body")[1].replace("holidays", "")
    assert 'og:title' in body and 'rel="icon"' in body and "/static/public.css?v=" in body
    assert 'alt="Kdrama Heaven"' in body
    assert f"/static/logo.webp?v={P.ASSET_V}" in body and f"/static/logo.png?v={P.ASSET_V}" in body
    assert f"/static/favicon-32.png?v={P.ASSET_V}" in body
    assert "t.me/kdrama_heaven" in body and "start=request" in body
    assert 'loading="lazy"' in body or "pst-ph" in body
    # status filter tabs (no category system)
    st, _, body = raw(web, "/?status=ongoing")
    grid = body.split('id="browse"')[1]
    assert "Squid Game" in grid and "Lovely Runner" not in grid.split("cta-band")[0]
    assert "genre" not in body.lower().replace("gchip", "")
    # admin + health untouched
    st, _, body = raw(web, "/healthz")
    assert st == 200 and json.loads(body)["ok"] is True
    st, hdrs, _ = raw(web, "/admin")
    assert st == 303 and hdrs["Location"] == "/admin/login"


def test_search_api_and_page(web):
    seed(web.db)
    st, hdrs, body = raw(web, "/api/search?q=squid")
    j = json.loads(body)
    assert st == 200 and hdrs["Content-Type"].startswith("application/json")
    assert [r["title"] for r in j["results"]] == ["Squid Game"]
    assert set(j["results"][0]) == {"id", "title", "year", "status", "poster", "url", "eps", "h", "i"}
    assert json.loads(raw(web, "/api/search?q=LOVELY")[2])["results"][0]["title"] == "Lovely Runner"
    assert json.loads(raw(web, "/api/search?q=squd%20game")[2])["results"][0]["title"] == "Squid Game"  # typo
    assert json.loads(raw(web, "/api/search?q=")[2])["results"] == []
    st, _, body = raw(web, "/search?q=lovely")
    assert st == 200 and "Lovely Runner" in body and "Squid Game" not in body.split("<main")[1].split("</main>")[0]
    st, _, body = raw(web, "/search?q=zzzz")
    assert "No dramas found" in body and "start=request" in body


def test_search_api_rate_limited(web, monkeypatch):
    seed(web.db)
    monkeypatch.setattr(P, "RATE_N", 3)
    P._rate.clear()
    codes = [raw(web, "/api/search?q=lo")[0] for _ in range(5)]
    assert codes[:3] == [200, 200, 200] and codes[-1] == 429
    P._rate.clear()


def test_drama_page_quality_buttons_and_links(web):
    a, b = seed(web.db)
    st, _, body = raw(web, f"/drama/{b.id}")
    assert st == 200 and "<h1>Squid Game</h1>" in body and "Squid Game (2021)" not in body
    panel = body.split('id="ep-1-1"')[1].split('class="ep-help"')[0]
    assert ">480p<" in panel and ">1080p<" in panel and "720p" not in panel
    assert "Part 2" in panel and "Mirror" in panel
    assert "November 11, 2099" in body and "start=report_%d" % b.id in body and "start=request" in body
    assert "start=drama_%d" % b.id in body
    # quality links go through /go/<id> and land on the same URL the bot gives
    hrefs = re.findall(r'href="(/go/\d+)"', panel)
    st, hdrs, _ = raw(web, hrefs[0])
    assert st == 302 and hdrs["Location"] == "https://cdn.x/sg1-480.mkv"
    assert hdrs.get("X-Robots-Tag") == "noindex, nofollow"
    targets = {raw(web, h)[1]["Location"] for h in hrefs}
    assert targets == {"https://cdn.x/sg1-480.mkv", "https://cdn.x/sg1-1080-p1.mkv",
                       "https://cdn.x/sg1-1080-p2.mkv", "https://mirror.x/sg1-1080.mkv"}
    # first part of each quality counts as one click in the bot's stats
    from db import Click
    with web.db.session() as s:
        qs = sorted(c.quality for c in s.query(Click).filter(Click.drama_id == b.id))
    assert qs == ["1080p", "480p", "480p"]  # 480p opened twice above; parts 2 / mirrors not counted
    # slug URLs work; single-season page has no season switcher
    assert raw(web, f"/drama/{a.id}-lovely-runner")[0] == 200
    assert 'class="seasons"' not in raw(web, f"/drama/{a.id}")[2]


def test_non_http_link_uses_bot_deep_link_and_seasons(web):
    d = web.db.add_drama(title="Storage Show", status="Ongoing",
                         episodes={1: [("720p", "tg-storage:12345", "part")]})
    web.db.add_season(d.id, 4)
    web.db.add_episodes(d.id, {1: [("1080p", "https://x/s2e1", "part")]}, season=2)
    P.invalidate()
    body = raw(web, f"/drama/{d.id}?s=1")[2]
    href = re.search(r'id="ep-1-1".*?href="(/go/\d+)"', body, re.S).group(1)
    assert raw(web, href)[1]["Location"] == f"https://t.me/kdrama_heaven_bot?start=drama_{d.id}"
    assert 'class="seasons"' in body and "Season 2" in body
    assert 'id="ep-2-1"' in raw(web, f"/drama/{d.id}?s=2")[2]


def test_404_and_deleted(web):
    a, _ = seed(web.db)
    for path in ("/nope", "/drama/99999", "/go/99999"):
        st, hdrs, body = raw(web, path)
        assert st == 404 and "went off-air" in body and hdrs["Cache-Control"] == "no-store"
    web.db.mark_deleted(a.id)
    P.invalidate()
    assert raw(web, f"/drama/{a.id}")[0] == 404
    assert "Lovely Runner" not in raw(web, "/")[2]


def test_output_is_escaped_and_no_admin_data(web):
    evil = '<script>alert("x")</script>'
    d = web.db.add_drama(title=evil, status="Ongoing", synopsis="<img src=x onerror=alert(1)>", genres="<b>g</b>",
                         episodes={1: [("720p", 'https://x/1"><script>', "part")]})
    web.db.add_request(777001, "secretuser", "private request text")
    P.invalidate()
    for path in ("/", f"/drama/{d.id}", "/search?q=" + urllib.request.quote(evil)):
        body = raw(web, path)[2]
        assert "<script>alert" not in body and "<img src=x" not in body and "<b>g</b>" not in body
        assert "secretuser" not in body and "private request text" not in body and "777001" not in body
    api = raw(web, "/api/search?q=script")[2]
    assert "</script>" not in api and json.loads(api)["results"][0]["title"] == evil
    st, hdrs, _ = raw(web, "/static/public.css?v=1")
    assert st == 200 and "max-age" in hdrs["Cache-Control"]


def test_logo_and_favicon_assets(web):
    st, hdrs, _ = raw(web, f"/static/logo.webp?v={P.ASSET_V}")
    assert st == 200 and hdrs["Content-Type"].startswith("image/webp")
    assert "max-age=604800" in hdrs["Cache-Control"]
    st, hdrs, _ = raw(web, f"/static/logo.png?v={P.ASSET_V}")
    assert st == 200 and hdrs["Content-Type"].startswith("image/png")
    st, hdrs, body = raw(web, "/favicon.ico")
    assert st == 200 and "image/" in hdrs["Content-Type"] and "max-age=604800" in hdrs["Cache-Control"]
    st, hdrs, _ = raw(web, "/apple-touch-icon.png")
    assert st == 200 and hdrs["Content-Type"].startswith("image/png")
    st, _, body = raw(web, "/admin/login")
    assert st == 200 and 'alt="Kdrama Heaven"' in body and f"/static/logo.webp?v=" in body


# ---------------- posters: streamed, never cached in RAM ----------------
import threading  # noqa: E402
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer  # noqa: E402

FAKE_TOKEN_PATH = "/file/bot123456:SECRETTOKEN/photos/file_7.jpg"
IMG = b"\xff\xd8\xff" + bytes(range(256)) * 800  # ~200 KB "jpeg"


@pytest.fixture
def tg_files():
    hits = {"n": 0, "fail": 0}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            hits["n"] += 1
            if hits["fail"]:
                hits["fail"] -= 1
                self.send_response(404); self.send_header("Content-Length", "0"); self.end_headers(); return
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(IMG)))
            self.end_headers()
            self.wfile.write(IMG)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    hits["url"] = f"http://127.0.0.1:{srv.server_address[1]}{FAKE_TOKEN_PATH}"
    yield hits
    srv.shutdown()


def _wire_get_file(web, tg_files):
    calls = []

    async def get_file(file_id):
        calls.append(file_id)

        class F:
            file_path = tg_files["url"]
        return F()
    web.bot.get_file = get_file
    return calls


@pytest.fixture
def posters_on(web):
    web.cfg.public_posters = True
    P.invalidate()
    yield
    web.cfg.public_posters = False
    P.invalidate()


def test_poster_streamed_with_cache_headers_and_no_token(web, tg_files, posters_on):
    P._paths.clear()
    calls = _wire_get_file(web, tg_files)
    d = web.db.add_drama(title="Poster Show", status="Ongoing", poster="AgACfileid123")
    P.invalidate()
    body = raw(web, f"/drama/{d.id}")[2]
    src = re.search(r'src="(/poster/%d\.jpg\?v=\d+)"' % d.id, body).group(1)
    op = urllib.request.build_opener(NoRedirect)
    with op.open(web.base + src, timeout=5) as r:
        data, hdrs = r.read(), dict(r.headers)
    assert data == IMG and hdrs["Content-Type"] == "image/jpeg"
    assert hdrs["Cache-Control"] == "public, max-age=604800, immutable" and hdrs["ETag"].startswith('"p-')
    assert "SECRETTOKEN" not in json.dumps(hdrs) and "SECRETTOKEN" not in body
    # repeat view with ETag -> 304, Telegram not contacted again
    req = urllib.request.Request(web.base + src, headers={"If-None-Match": hdrs["ETag"]})
    try:
        op.open(req, timeout=5)
        assert False, "expected 304"
    except urllib.error.HTTPError as e:
        assert e.code == 304 and e.headers["ETag"] == hdrs["ETag"]
    assert tg_files["n"] == 1
    # second full fetch reuses the small file_id -> path map (one get_file call total)
    raw(web, src)
    assert calls == ["AgACfileid123"] and tg_files["n"] == 2
    # stale Telegram link -> asks get_file again once
    tg_files["fail"] = 1
    st, _, _ = raw(web, src)
    assert st == 200 and len(calls) == 2
    # nothing image-sized is kept in memory
    assert not hasattr(P, "_posters")
    assert all(isinstance(v[0], str) for v in P._paths.values())


def test_file_path_map_is_bounded():
    P._paths.clear()
    for i in range(P._PATH_MAX + 50):
        P.remember_file_url(f"f{i}", f"https://x/{i}")
    assert len(P._paths) == P._PATH_MAX and "f0" not in P._paths and P.cached_file_url(f"f{P._PATH_MAX + 49}")
    P._paths.clear()


def test_posters_off_by_default_uses_title_tiles(web, tg_files):
    assert web.cfg.public_posters is False          # default: no posters on the public site
    calls = _wire_get_file(web, tg_files)
    d = web.db.add_drama(title="Tiles Only", status="Ongoing", poster="AgACfileid999")
    h = web.db.add_drama(title="Http Poster", status="Ongoing", poster="https://img.example/p.jpg")
    P.invalidate()
    for path in ("/", f"/drama/{d.id}", f"/drama/{h.id}"):
        body = raw(web, path)[2]
        main = body.split("<main")[1].split("</main>")[0]
        assert "<img" not in main and "background-image" not in main
        assert "/poster/" not in body and "img.example" not in body
        # polished tile: per-drama hue, big initial, title on the tile; gradient backdrop
        assert re.search(r'class="pst[^"]*" style="--h:\d+"><span class="pst-ph" aria-hidden="true">[A-Z]</span>'
                         r'<span class="pst-t">', main)
        assert ('class="hero-bg ph" style="--h:' in main) or ('class="dbg ph" style="--h:' in main)
    assert '<span class="pst-t">Tiles Only</span>' in raw(web, f"/drama/{d.id}")[2]
    assert raw(web, f"/poster/{d.id}.jpg")[0] == 404
    r = json.loads(raw(web, "/api/search?q=tiles")[2])["results"][0]
    assert r["poster"] is None and r["i"] == "T" and 290 <= r["h"] < 350
    assert calls == [] and tg_files["n"] == 0


def test_tile_hue_is_stable_and_initial_skips_symbols():
    a = {"id": 7, "title": "\u2018Moving\u2019"}
    assert P.hue(a) == P.hue({"id": 7, "title": "x"}) and 290 <= P.hue(a) < 350
    assert P.initial(a) == "M" and P.initial({"id": 1, "title": ""}) == "?"


def test_catalog_uses_sql_aggregates_not_episode_rows(web, monkeypatch):
    d = web.db.add_drama(title="Agg Show", status="Ongoing", total_episodes=16,
                         episodes={e: [("720p", f"https://x/{e}.mkv", "part")] for e in range(1, 6)})
    monkeypatch.setattr(type(web.db), "list_dramas", lambda *a, **k: (_ for _ in ()).throw(AssertionError("ORM load")))
    P.invalidate()
    x = P.catalog({"db": web.db, "cfg": web.cfg})["by_id"][d.id]
    assert (x["have"], x["total"], x["latest_label"], x["cur"], x["multi"]) == (5, 16, "EP 5", 1, False)
    P.invalidate()


def test_catalog_snapshot_is_bounded(web, monkeypatch):
    for i in range(5):
        web.db.add_drama(title=f"Bounded {i}", status="Ongoing", synopsis="x" * 5000)
    monkeypatch.setattr(P, "CATALOG_MAX", 3)
    P.invalidate()
    cat = P.catalog({"db": web.db, "cfg": web.cfg})
    assert len(cat["items"]) == 3 and all(len(x["synopsis"]) <= P.SYNOPSIS_MAX for x in cat["items"])
    # the cached snapshot is card-level only: episode links are loaded per drama page, never cached
    assert all("seasons" not in x for x in cat["items"])
    P.invalidate()


def test_public_posters_env_flag(monkeypatch):
    from config import Config
    monkeypatch.delenv("PUBLIC_POSTERS", raising=False)
    assert Config().public_posters is False         # off unless explicitly enabled
    monkeypatch.setenv("PUBLIC_POSTERS", "1")
    assert Config().public_posters is True
    monkeypatch.setenv("PUBLIC_POSTERS", "0")
    assert Config().public_posters is False


# ---------------- website-only poster URL (browser loads it; server never fetches) ----------------
def test_web_poster_url_rendered_directly_everywhere(web, tg_files):
    calls = _wire_get_file(web, tg_files)
    url = "https://img.example/p.jpg?a=1&b=2"
    d = web.db.add_drama(title="Web Poster Drama", status="Ongoing", poster="AgACtelegramonly",
                         web_poster_url=url, episodes={1: [("720p", "https://x/1.mkv", "part")]})
    plain = web.db.add_drama(title="Plain Tile Drama", status="Ongoing")
    P.invalidate()
    esc = "https://img.example/p.jpg?a=1&amp;b=2"
    home = raw(web, "/")[2]
    # card + hero tile + hero backdrop: direct <img>, no referrer, removes itself on error (tile fallback).
    # The first hero tile/backdrop may load eagerly; everything else stays lazy.
    imgs = re.findall(r'<img[^>]*src="%s"[^>]*>' % re.escape(esc), home)
    assert len(imgs) >= 3
    assert all(('loading="lazy"' in i or 'loading="eager"' in i) and 'referrerpolicy="no-referrer"' in i and "onerror=" in i for i in imgs)
    assert any('loading="eager"' in i and 'fetchpriority="high"' in i for i in imgs)
    assert any('loading="lazy"' in i for i in imgs)
    assert 'class="hero-bg ph has-img"' in home and 'class="bgimg"' in home
    page = raw(web, f"/drama/{d.id}")[2]
    assert re.search(r'class="dbg ph has-img"[^>]*><span>W</span><img class="bgimg" src="%s"' % re.escape(esc), page)
    assert re.search(r'class="pst dpst"[^>]*><span class="pst-ph"[^>]*>W</span><span class="pst-t">[^<]+</span><img src="%s"' % re.escape(esc), page)
    # no background-image CSS, no /poster proxy, no Telegram contact
    assert "background-image" not in page and "/poster/" not in page + home
    assert calls == [] and tg_files["n"] == 0
    # search suggestions carry the URL for the client to render
    r = json.loads(raw(web, "/api/search?q=web+poster")[2])["results"][0]
    assert r["poster"] == url
    # a drama without one keeps the gradient tile
    pp = raw(web, f"/drama/{plain.id}")[2]
    assert 'class="dbg ph" style="--h:' in pp and "<img" not in pp.split("<main")[1].split("</main>")[0]


def test_web_poster_url_rejects_non_http_and_injection(web):
    bad = ["javascript:alert(1)", "data:image/png;base64,AAA", 'https://x.example/a.jpg" onerror="alert(1)',
           "https://x.example/a b.jpg", "//x.example/a.jpg", "https://", "ftp://x/y.jpg", "https://x/" + "a" * 1001]
    for u in bad:
        assert P.clean_web_poster(u) is None, u
    assert P.clean_web_poster("  HTTPS://x.example/a.jpg  ") == "HTTPS://x.example/a.jpg"
    d = web.db.add_drama(title="Evil Poster", status="Ongoing", web_poster_url='javascript:alert(1)')
    P.invalidate()
    body = raw(web, f"/drama/{d.id}")[2]
    assert "javascript:" not in body and 'class="dbg ph" style="--h:' in body


def test_web_poster_overrides_telegram_streaming_when_both(web, tg_files, posters_on):
    calls = _wire_get_file(web, tg_files)
    d = web.db.add_drama(title="Both Posters", status="Ongoing", poster="AgACboth", web_poster_url="https://img.example/w.jpg")
    P.invalidate()
    body = raw(web, f"/drama/{d.id}")[2]
    assert 'src="https://img.example/w.jpg"' in body and "/poster/" not in body
    assert raw(web, f"/poster/{d.id}.jpg")[0] == 404 and calls == []


# ---------------- continue watching, trending, new this week, share previews ----------------
from datetime import datetime, timedelta, timezone  # noqa: E402
from db import Click, Drama, Episode  # noqa: E402
from sqlalchemy import update  # noqa: E402


def _ago(days: int) -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days)


def _stamp_drama(db, did: int, when: datetime) -> None:
    with db.session() as s:
        s.execute(update(Drama).where(Drama.id == did).values(created_at=when, updated_at=when))
        s.execute(update(Episode).where(Episode.drama_id == did).values(created_at=when))
        s.commit()


def test_continue_watching_hooks_are_client_only(web):
    import html as _html
    a, b = seed(web.db)
    home = raw(web, "/")[2]
    assert 'id="continue" hidden' in home
    assert 'id="continue-track"' in home and "cw-clear" in home
    # no continue cards are server-rendered (localStorage only)
    assert "cw-card" not in home and "Continue EP" not in home
    js = raw(web, f"/static/public.js?v={P.ASSET_V}")[2]
    assert "kdh-continue" in js and "localStorage" in js and "Continue EP" in js
    page = raw(web, f"/drama/{b.id}?ep=1")[2]
    raw_watch = re.search(r'data-watch="([^"]*)"', page).group(1)
    watch = json.loads(_html.unescape(raw_watch))
    assert watch["id"] == b.id and watch["title"] == "Squid Game" and watch["ep"] == 1
    assert watch["url"].startswith(f"/drama/{b.id}")
    assert f"/static/public.js?v={P.ASSET_V}" in page


def test_trending_and_new_this_week_rows(web):
    a, b = seed(web.db)
    stale = web.db.add_drama(title="Old Hit", status="Completed", year=2020,
                             episodes={1: [("720p", "https://cdn.x/old-720.mkv", "part")]})
    brand_new = web.db.add_drama(title="Brand New Title", status="Ongoing")  # no episodes yet
    _stamp_drama(web.db, a.id, _ago(20))
    _stamp_drama(web.db, stale.id, _ago(30))
    # recent clicks on Squid Game (3) and Old Hit (1); Lovely Runner clicks are too old
    with web.db.session() as s:
        for _ in range(3):
            s.add(Click(drama_id=b.id, episode=1, quality="480p", created_at=_ago(1)))
        s.add(Click(drama_id=stale.id, episode=1, quality="720p", created_at=_ago(2)))
        s.add(Click(drama_id=a.id, episode=1, quality="720p", created_at=_ago(20)))
        s.commit()
    P.invalidate()
    body = raw(web, "/")[2]
    assert "Trending this week" in body and "New this week" in body
    assert "Latest updates" not in body
    trend = body.split("Trending this week")[1].split("New this week")[0]
    # ranked by clicks: Squid Game before Old Hit; Lovely Runner's stale click is omitted
    assert trend.find("Squid Game") < trend.find("Old Hit")
    assert "Lovely Runner" not in trend
    fresh = body.split("New this week")[1].split("</section>")[0]
    assert "Squid Game" in fresh and "Brand New Title" in fresh
    assert "Lovely Runner" not in fresh and "Old Hit" not in fresh

    # when nothing happened this week, Latest updates returns and the weekly rows hide
    _stamp_drama(web.db, b.id, _ago(15))
    _stamp_drama(web.db, brand_new.id, _ago(15))
    with web.db.session() as s:
        s.execute(update(Click).values(created_at=_ago(20)))
        s.commit()
    P.invalidate()
    body = raw(web, "/")[2]
    assert "Latest updates" in body and "New this week" not in body and "Trending this week" not in body
    assert "Lovely Runner" in body and "Squid Game" in body


def test_public_origin_uses_base_url_or_forwarded_host(web):
    assert web.cfg.public_base_url == "https://kdramaheaven.in"
    ctx = {"cfg": web.cfg}
    assert P.public_origin(ctx, "") == "https://kdramaheaven.in"
    assert P.public_origin(ctx, "127.0.0.1:8000") == "https://kdramaheaven.in"
    assert P.public_origin(ctx, "localhost") == "https://kdramaheaven.in"
    assert P.public_origin(ctx, "app.koyeb.app") == "https://kdramaheaven.in"
    assert P.public_origin(ctx, "poor-jewel-ananthu4-41c37fdf.apps.mistral.run") == "https://kdramaheaven.in"
    assert P.public_origin(ctx, "kdramaheaven.in") == "https://kdramaheaven.in"
    assert P.public_origin(ctx, "www.kdramaheaven.in") == "https://www.kdramaheaven.in"
    web.cfg.public_base_url = "https://example.test"
    assert P.public_origin(ctx, "foo.koyeb.app") == "https://example.test"
    web.cfg.public_base_url = "https://kdramaheaven.in"

    seed(web.db)
    req = urllib.request.Request(web.base + "/", headers={"X-Forwarded-Host": "www.kdramaheaven.in"})
    op = urllib.request.build_opener(NoRedirect)
    with op.open(req, timeout=5) as r:
        body = r.read().decode("utf-8", "replace")
    assert 'property="og:url" content="https://www.kdramaheaven.in/"' in body
    assert 'property="og:image" content="https://www.kdramaheaven.in/static/og-default.jpg' in body


def test_share_meta_tags_and_default_image(web):
    import io
    from PIL import Image

    a, b = seed(web.db)
    web.db.update_drama(b.id, web_poster_url="https://img.example/sg.jpg")
    P.invalidate()
    body = raw(web, f"/drama/{b.id}")[2]
    assert 'property="og:site_name" content="Kdrama Heaven"' in body
    assert 'property="og:title" content="Watch Squid Game in 480p &amp; 1080p | Kdrama Heaven"' in body
    assert "Squid Game (2021)" not in body
    assert "<title>Watch Squid Game in 480p &amp; 1080p | Kdrama Heaven</title>" in body
    desc = re.search(r'property="og:description" content="([^"]*)"', body).group(1)
    assert "Ongoing" in desc and "EP" in desc and "480p" in desc and "1080p" in desc
    assert 'property="og:image" content="https://img.example/sg.jpg"' in body
    assert 'name="twitter:card" content="summary_large_image"' in body
    assert 'name="twitter:image" content="https://img.example/sg.jpg"' in body
    assert f'property="og:url" content="https://kdramaheaven.in/drama/{b.id}-squid-game"' in body

    # no website poster → branded default share image
    body = raw(web, f"/drama/{a.id}")[2]
    default = f"https://kdramaheaven.in/static/og-default.jpg?v={P.ASSET_V}"
    assert f'property="og:image" content="{default}"' in body
    home = raw(web, "/")[2]
    search = raw(web, "/search?q=squid")[2]
    for page in (home, search):
        assert 'property="og:site_name" content="Kdrama Heaven"' in page
        assert f'property="og:image" content="{default}"' in page
        assert 'name="twitter:card" content="summary_large_image"' in page
    assert 'property="og:url" content="https://kdramaheaven.in/"' in home

    op = urllib.request.build_opener(NoRedirect)
    with op.open(web.base + f"/static/og-default.jpg?v={P.ASSET_V}", timeout=5) as r:
        data, hdrs = r.read(), dict(r.headers)
        st = r.status
    assert st == 200 and hdrs["Content-Type"].startswith("image/jpeg")
    assert "max-age=604800" in hdrs["Cache-Control"]
    assert len(data) < 150_000
    im = Image.open(io.BytesIO(data))
    assert im.size == (1200, 630)


def test_public_base_url_env(monkeypatch):
    from config import Config
    monkeypatch.delenv("PUBLIC_BASE_URL", raising=False)
    assert Config().public_base_url == "https://kdramaheaven.in"
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://www.kdramaheaven.in/")
    assert Config().public_base_url == "https://www.kdramaheaven.in"
    monkeypatch.setenv("PUBLIC_BASE_URL", "")
    assert Config().public_base_url == "https://kdramaheaven.in"


def test_seo_robots_sitemap_titles_and_json_ld(web):
    a, b = seed(web.db)
    web.db.update_drama(b.id, web_poster_url="https://img.example/sg.jpg", synopsis="Deadly games on an island.")
    P.invalidate()

    st, hdrs, body = raw(web, "/robots.txt")
    assert st == 200 and hdrs["Content-Type"].startswith("text/plain")
    assert "User-agent: *" in body and "Allow: /" in body
    assert "Disallow: /admin" in body and "Disallow: /go/" in body and "Disallow: /api/" in body
    assert "Sitemap: https://kdramaheaven.in/sitemap.xml" in body

    st, hdrs, body = raw(web, "/sitemap.xml")
    assert st == 200 and "xml" in hdrs["Content-Type"]
    assert "max-age=3600" in hdrs["Cache-Control"]
    assert "<loc>https://kdramaheaven.in/</loc>" in body
    assert f"<loc>https://kdramaheaven.in/drama/{a.id}-lovely-runner</loc>" in body
    assert f"<loc>https://kdramaheaven.in/drama/{b.id}-squid-game</loc>" in body
    assert "<lastmod>" in body
    web.db.mark_deleted(a.id)
    P.invalidate()
    body = raw(web, "/sitemap.xml")[2]
    assert "lovely-runner" not in body and "squid-game" in body

    # lastmod follows the latest episode when it is newer than the drama row
    from datetime import datetime
    from sqlalchemy import update
    from db import Episode
    with web.db.session() as s:
        s.execute(update(Episode).where(Episode.drama_id == b.id).values(created_at=datetime(2099, 6, 15)))
        s.commit()
    P.invalidate()
    sm = raw(web, "/sitemap.xml")[2]
    chunk = sm.split(f"/drama/{b.id}-squid-game</loc>")[1].split("</url>")[0]
    assert "<lastmod>2099-06-15</lastmod>" in chunk

    body = raw(web, f"/drama/{b.id}")[2]
    assert body.count("<h1") == 1 and "<h1>Squid Game</h1>" in body
    assert "Squid Game (2021)" not in body
    assert "<title>Watch Squid Game in 480p &amp; 1080p | Kdrama Heaven</title>" in body
    assert f'rel="canonical" href="https://kdramaheaven.in/drama/{b.id}-squid-game"' in body
    desc = re.search(r'<meta name="description" content="([^"]*)"', body).group(1)
    assert "2021" in desc and "Ongoing" in desc and "EP" in desc and "Deadly games" in desc
    assert "<h2>Episodes</h2>" in body and "<h3>Episode 1</h3>" in body
    blocks = re.findall(r'<script type="application/ld\+json">(.*?)</script>', body, re.S)
    assert blocks, "expected JSON-LD on the drama page"
    objs = [json.loads(b) for b in blocks]
    types = {o["@type"] for o in objs}
    assert types == {"TVSeries", "BreadcrumbList"}
    tv = next(o for o in objs if o["@type"] == "TVSeries")
    assert tv["name"] == "Squid Game"
    assert tv["image"] == "https://img.example/sg.jpg"
    assert tv["numberOfEpisodes"] == 1
    assert tv["datePublished"] == "2021" and tv["startDate"] == "2021"
    assert tv["url"] == f"https://kdramaheaven.in/drama/{b.id}-squid-game"
    crumbs = next(o for o in objs if o["@type"] == "BreadcrumbList")["itemListElement"]
    assert crumbs[0]["item"] == "https://kdramaheaven.in/" and crumbs[1]["name"] == "Squid Game"

    home = raw(web, "/")[2]
    assert home.count("<h1") == 1 and "Kdrama Heaven" in re.search(r"<h1[^>]*>(.*?)</h1>", home, re.S).group(1)
    assert "google-site-verification" not in home
    assert 'rel="canonical" href="https://kdramaheaven.in/"' in home
    assert "<title>Kdrama Heaven — Watch K-dramas in 480p, 720p &amp; 1080p</title>" in home
    home_ld = json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', home, re.S).group(1))
    assert home_ld["@type"] == "WebSite"
    assert home_ld["url"] == "https://kdramaheaven.in/"
    assert home_ld["potentialAction"]["@type"] == "SearchAction"
    assert home_ld["potentialAction"]["target"] == "https://kdramaheaven.in/search?q={search_term_string}"
    # status filter still canonicalizes to the home URL
    assert 'rel="canonical" href="https://kdramaheaven.in/"' in raw(web, "/?status=ongoing")[2]

    search_q = raw(web, "/search?q=squid")[2]
    assert 'name="robots" content="noindex,follow"' in search_q
    assert "<title>Search: squid · Kdrama Heaven</title>" in search_q
    search = raw(web, "/search")[2]
    assert 'name="robots" content="noindex' not in search
    assert "<title>Search · Kdrama Heaven</title>" in search
    assert 'rel="canonical" href="https://kdramaheaven.in/search"' in search

    login = raw(web, "/admin/login")[2]
    assert 'name="robots" content="noindex,nofollow"' in login

    # www / origin hosts canonicalize to the apex base URL
    req = urllib.request.Request(web.base + f"/drama/{b.id}", headers={"X-Forwarded-Host": "www.kdramaheaven.in"})
    op = urllib.request.build_opener(NoRedirect)
    with op.open(req, timeout=5) as r:
        www = r.read().decode("utf-8", "replace")
    assert f'rel="canonical" href="https://kdramaheaven.in/drama/{b.id}-squid-game"' in www
    assert f'property="og:url" content="https://www.kdramaheaven.in/drama/{b.id}-squid-game"' in www

    # a single-quality title drops the unused ones
    body = raw(web, f"/drama/{b.id}")[2]  # squid has 480p & 1080p; lovely was deleted
    d = web.db.add_drama(title="Only HD", status="Completed", year=2022, total_episodes=1,
                         episodes={1: [("720p", "https://cdn.x/hd.mkv", "part")]})
    P.invalidate()
    only = raw(web, f"/drama/{d.id}")[2]
    assert "<title>Watch Only HD in 720p | Kdrama Heaven</title>" in only
    assert "480p" not in only.split("<title>")[1].split("</title>")[0]


def test_sitemap_is_cached_and_refreshed_on_invalidate(web, monkeypatch):
    seed(web.db)
    first = raw(web, "/sitemap.xml")[2]
    # mutating the DB without invalidate should still serve the cached sitemap
    extra = web.db.add_drama(title="Cache Miss", status="Ongoing",
                             episodes={1: [("480p", "https://cdn.x/cm.mkv", "part")]})
    cached = raw(web, "/sitemap.xml")[2]
    assert cached == first and "cache-miss" not in cached
    P.invalidate()
    fresh = raw(web, "/sitemap.xml")[2]
    assert f"/drama/{extra.id}-cache-miss" in fresh


def test_google_site_verification_env(web, monkeypatch):
    from config import Config
    monkeypatch.delenv("GOOGLE_SITE_VERIFICATION", raising=False)
    assert Config().google_site_verification == ""
    monkeypatch.setenv("GOOGLE_SITE_VERIFICATION", "  abcDEF123_-xyz  ")
    assert Config().google_site_verification == "abcDEF123_-xyz"

    a, b = seed(web.db)
    assert "google-site-verification" not in raw(web, "/")[2]

    web.cfg.google_site_verification = "abcDEF123_-xyz"
    home = raw(web, "/")[2]
    assert '<meta name="google-site-verification" content="abcDEF123_-xyz">' in home
    assert '<meta name="google-site-verification" content="abcDEF123_-xyz">' in raw(web, "/?status=ongoing")[2]
    assert "google-site-verification" not in raw(web, "/search")[2]
    assert "google-site-verification" not in raw(web, f"/drama/{b.id}")[2]

    web.cfg.google_site_verification = '<script>alert(1)</script>'
    assert "google-site-verification" not in raw(web, "/")[2]
    web.cfg.google_site_verification = ""
    assert "google-site-verification" not in raw(web, "/")[2]


def test_season_2_only_has_no_empty_season_1(web):
    d = web.db.add_drama(title="Late Season", status="Ongoing", year=2026,
                         season=2, total_episodes=8,
                         episodes={1: [("720p", "https://x/s2e1", "part")],
                                   2: [("1080p", "https://x/s2e2", "part")]},
                         synopsis="Season 2 is where we start.")
    P.invalidate()
    body = raw(web, f"/drama/{d.id}")[2]
    assert "Season 1" not in body
    assert "Season 2" in body and 'class="seasons"' in body
    assert 'id="ep-2-1"' in body and "Season 2 · Episode 1" in body
    assert 'id="ep-1-1"' not in body
    # default (no ?s=) lands on the existing season, not a missing Season 1
    assert 'id="ep-2-2"' in body or 'id="ep-2-1"' in body
    # requesting the missing season still shows Season 2
    body_s1 = raw(web, f"/drama/{d.id}?s=1")[2]
    assert "Season 1" not in body_s1 and 'id="ep-2-1"' in body_s1
    # sitemap and search still include the drama
    sm = raw(web, "/sitemap.xml")[2]
    assert f"/drama/{d.id}" in sm
    hits = raw(web, "/api/search?q=Late")[2]
    assert "Late Season" in hits


def test_ui_refresh_hero_cards_theme_and_drama_header(web):
    a, b = seed(web.db)
    home = raw(web, "/")[2]
    assert 'id="hero"' in home and 'class="slide on"' in home
    assert ">Watch<" in home or "Watch</a>" in home
    assert 'id="theme-toggle"' in home and "kdh-theme" in home
    assert 'id="theme-color"' in home
    assert f"/static/public.css?v={P.ASSET_V}" in home
    assert 'class="ep-badge"' in home
    assert "Ongoing" in home and "Completed" in home
    assert 'class="spill live"' in home and 'class="spill done"' in home
    # two dramas → dots, auto-advance is client-side
    assert 'class="dot on"' in home
    js = raw(web, f"/static/public.js?v={P.ASSET_V}")[2]
    assert "prefers-reduced-motion" in js and "kdh-theme" in js
    assert "IntersectionObserver" in js and "touchstart" in js
    css = raw(web, f"/static/public.css?v={P.ASSET_V}")[2]
    assert "data-theme" in css and "skel-card" in css and "ep-badge" in css
    # drama header: blurred backdrop, Start EP 1 (original CTA), no NAME (YEAR)
    body = raw(web, f"/drama/{b.id}")[2]
    assert 'class="dhero"' in body and 'class="dbg' in body
    assert "Start EP 1" in body and "Watch latest episode" not in body
    assert "<h1>Squid Game</h1>" in body and "Squid Game (2021)" not in body
    assert f"?s=1&amp;ep=1#episodes" in body
    # single-season title still has no season switcher
    assert 'class="seasons"' not in raw(web, f"/drama/{a.id}")[2]


def test_season_tabs_live_in_header_with_original_cta(web):
    d = web.db.add_drama(title="Storage Show", status="Ongoing",
                         episodes={1: [("720p", "https://x/s1e1", "part")],
                                   2: [("720p", "https://x/s1e2", "part")]})
    web.db.add_season(d.id, 4)
    web.db.add_episodes(d.id, {1: [("1080p", "https://x/s2e1", "part")]}, season=2)
    P.invalidate()
    body = raw(web, f"/drama/{d.id}")[2]
    header = body.split('class="dhero"')[1].split('class="dbody"')[0]
    assert 'class="seasons"' in header and "Season 2" in header and "Season 1" in header
    assert "Watch latest episode" not in body
    assert "Start EP 1" in header and 'data-jump="' in header and 'href="#episodes"' in header
    # episodes section no longer repeats the season tabs
    eps = body.split('id="episodes"')[1]
    assert 'class="seasons"' not in eps
    # a season that does not start at EP 1 gets the Episodes jump, not Start EP 1
    d2 = web.db.add_drama(title="Mid Start", status="Ongoing", season=2, total_episodes=8,
                          episodes={5: [("720p", "https://x/s2e5", "part")]})
    P.invalidate()
    mid = raw(web, f"/drama/{d2.id}")[2]
    assert "Start EP 1" not in mid and ">Episodes</a>" in mid and "Watch latest episode" not in mid


def test_resolve_status_and_featured_dramas():
    assert P.resolve_status("Ongoing", None, 3, 16) == "Ongoing"
    assert P.resolve_status("Completed", None, 16, 16) == "Completed"
    assert P.resolve_status("", {"ep": 4}, 3, 16) == "Ongoing"
    assert P.resolve_status(None, None, 16, 16) == "Completed"
    assert P.resolve_status("  ", None, 0, 0) == "Ongoing"
    from datetime import datetime
    items = [
        {"id": 1, "title": "A", "latest_at": datetime(2026, 1, 1)},
        {"id": 2, "title": "B", "latest_at": datetime(2026, 2, 1)},
        {"id": 3, "title": "C", "latest_at": datetime(2026, 3, 1)},
        {"id": 4, "title": "D", "latest_at": datetime(2026, 4, 1)},
        {"id": 5, "title": "E", "latest_at": None},
        {"id": 6, "title": "F", "latest_at": datetime(2026, 5, 1)},
    ]
    cat = {"items": items, "trending": [items[0], items[5]]}
    feat = P.featured_dramas(cat, 5)
    assert [d["id"] for d in feat] == [1, 6, 4, 3, 2]
    assert len(P.featured_dramas({"items": items[:2], "trending": []}, 5)) == 2


def test_pwa_manifest_icons_service_worker_and_install_prompt(web):
    from pathlib import Path
    from PIL import Image
    import io

    seed(web.db)
    st, hdrs, body = raw(web, "/")
    assert st == 200
    assert P.ASSET_V == "14"
    assert 'rel="manifest" href="/manifest.webmanifest"' in body
    assert 'name="apple-mobile-web-app-capable" content="yes"' in body
    assert 'name="mobile-web-app-capable" content="yes"' in body
    assert 'name="apple-mobile-web-app-title" content="Kdrama Heaven"' in body
    assert 'name="apple-mobile-web-app-status-bar-style" content="black-translucent"' in body
    assert 'id="install-bar"' in body and "Install app" in body
    assert f"/static/icon-192.png?v={P.ASSET_V}" in body
    assert f"/static/public.css?v={P.ASSET_V}" in body

    st, hdrs, body = raw(web, "/manifest.webmanifest")
    assert st == 200 and "application/manifest+json" in hdrs.get("Content-Type", "")
    man = json.loads(body)
    assert man["name"] == "Kdrama Heaven"
    assert man["short_name"] == "Kdrama"
    assert man["start_url"] == "/"
    assert man["display"] == "standalone"
    assert man["theme_color"] == "#0b0910" and man["background_color"] == "#0b0910"
    sizes = {i["sizes"]: i for i in man["icons"]}
    assert "192x192" in sizes and "512x512" in sizes
    assert any(i.get("purpose") == "maskable" for i in man["icons"])

    static = Path(__file__).resolve().parents[1] / "web" / "static"
    for name, size in (("icon-192.png", 192), ("icon-512.png", 512), ("icon-maskable-512.png", 512)):
        st, hdrs, _ = raw(web, f"/static/{name}?v={P.ASSET_V}")
        assert st == 200 and "image/png" in hdrs.get("Content-Type", "")
        im = Image.open(static / name)
        assert im.size == (size, size)

    st, hdrs, sw = raw(web, "/sw.js")
    assert st == 200 and "javascript" in hdrs.get("Content-Type", "")
    assert f"kdh-static-v{P.ASSET_V}" in sw
    assert f"?v={P.ASSET_V}" in sw
    assert 'startsWith("/admin")' in sw and 'startsWith("/go/")' in sw and 'startsWith("/api/")' in sw
    assert "network" in sw.lower() and "/offline" in sw
    # HTML navigations must not be written into the cache (network-first, offline fallback only)
    assert "cache.put(req" in sw  # static assets may be cached
    assert "mode === \"navigate\"" in sw or "mode === 'navigate'" in sw

    st, hdrs, off = raw(web, "/offline")
    assert st == 200 and "You're offline" in off
    assert 'name="robots" content="noindex,follow"' in off
    assert 'rel="manifest" href="/manifest.webmanifest"' in off

    js = raw(web, f"/static/public.js?v={P.ASSET_V}")[2]
    assert "serviceWorker.register('/sw.js'" in js
    assert "beforeinstallprompt" in js and "kdh-install-dismissed" in js
    assert "Add to Home Screen" in js

    # admin UI is not a PWA and does not register the service worker
    login = raw(web, "/admin/login")[2]
    assert "/manifest.webmanifest" not in login and "serviceWorker" not in login
    assert 'id="install-bar"' not in login


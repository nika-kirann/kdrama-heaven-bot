"""Web admin panel: auth, CSRF, CRUD via /admin, /healthz still public."""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from http.cookiejar import CookieJar

import pytest

from config import Config
from db import Database
from health import set_context, start_health_server
from services import ChannelService
from tests.conftest import ADMIN, CHANNEL
from tests.fakes import DUMMY_TOKEN, FakeRequest
from web import auth as authlib
from web import html as H


class FakeBot:
    def __init__(self):
        self.sent = []
        self.username = "kdrama_heaven_bot"
        self.blocked = set()

    async def send_message(self, chat_id, text, **kw):
        if chat_id in self.blocked:
            from telegram.error import Forbidden
            raise Forbidden("Forbidden: bot was blocked by the user")
        self.sent.append({"chat_id": chat_id, "text": text, **kw})
        return {"message_id": len(self.sent)}

    async def send_photo(self, chat_id, photo, **kw):
        self.sent.append({"chat_id": chat_id, "photo": True})
        class P:
            file_id = "fid"
        class M:
            photo = [P()]
            message_id = 1
        return M()


@pytest.fixture
def web(tmp_path):
    cfg = Config(bot_token=DUMMY_TOKEN, channel_id=CHANNEL, admin_ids={ADMIN, 99},
                 timezone="Asia/Kolkata", database_url=f"sqlite:///{tmp_path}/w.db",
                 admin_web_password="s3cret", admin_web_secret="test-secret")
    db = Database(cfg.database_url)
    bot = FakeBot()
    # ChannelService needs a PTB bot-like object; use FakeRequest-backed mini stub via Application is heavy.
    # For web mutations we mostly need db + a svc with async methods — build a light wrapper.
    class Svc:
        def __init__(self):
            self.db, self.cfg, self.bot = db, cfg, bot
            self.username = "kdrama_heaven_bot"
        def stats_text(self):
            return "📊 stats"
        def card(self, d, limit=1024):
            from services import drama_card
            return drama_card(d)
        async def persist_poster(self, poster):
            return {"poster": poster}
        async def post_card(self, d):
            bot.sent.append({"post_card": d.id})
            db.add_post(CHANNEL, 1, "card", d.id, is_photo=False)
            return True
        async def refresh_card(self, drama_id, markup=None):
            bot.sent.append({"refresh": drama_id}); return True
        async def set_poster(self, drama_id, poster):
            db.update_drama(drama_id, poster=poster); return db.get_drama(drama_id)
        async def add_episodes(self, drama_id, episodes, start=None, season=None, silent=False):
            nums = db.add_episodes(drama_id, episodes, season=season)
            if not silent and db.get_drama(drama_id).next_ep_date:
                db.update_drama(drama_id, next_ep_date=None, air_time=None)
            if not silent:
                await self.refresh_card(drama_id)
                bot.sent.append({"announce": drama_id, "eps": list(episodes) if isinstance(episodes, dict) else episodes})
            else:
                bot.sent.append({"silent_import": drama_id})
            return nums
        async def new_season(self, drama_id, total_episodes=None, number=None, *, silent=False):
            sea = db.add_season(drama_id, total_episodes, number=number)
            if not silent:
                await self.refresh_card(drama_id)
            return sea
        async def complete(self, drama_id, season=None):
            db.complete_season(drama_id, season)
            await self.refresh_card(drama_id)
        async def delete(self, drama_id):
            db.mark_deleted(drama_id); return True
        async def notify_admins(self, text, markup=None):
            pass

    svc = Svc()
    set_context(cfg=cfg, db=db, svc=svc, bot=bot, loop=None)
    srv = start_health_server(port=0, host="127.0.0.1")
    port = srv.server_address[1]
    base = f"http://127.0.0.1:{port}"
    jar = CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

    class Client:
        def __init__(self):
            self.base, self.db, self.bot, self.cfg, self.auth = base, db, bot, cfg, authlib
            self._opener = opener
            self.jar = jar

        def open(self, path, data=None, method=None, multipart=False):
            headers = {}
            body = None
            if data is not None and multipart:
                boundary = "----TestBoundary7MA4YWxkTrZu0gW"
                chunks = []
                for k, v in data.items():
                    vals = v if isinstance(v, list) else [v]
                    for item in vals:
                        chunks.append(
                            f"--{boundary}\r\nContent-Disposition: form-data; "
                            f'name="{k}"\r\n\r\n{item}\r\n'
                        )
                chunks.append(f"--{boundary}--\r\n")
                body = "".join(chunks).encode()
                headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
            elif data is not None:
                body = urllib.parse.urlencode(data, doseq=True).encode()
                headers["Content-Type"] = "application/x-www-form-urlencoded"
            req = urllib.request.Request(self.base + path, data=body, headers=headers, method=method)
            try:
                with self._opener.open(req, timeout=5) as r:
                    return r.status, r.read().decode(), dict(r.headers)
            except urllib.error.HTTPError as e:
                return e.code, e.read().decode(), dict(e.headers)

        def login_password(self, admin_id=ADMIN, password="s3cret"):
            return self.open("/admin/login", {"mode": "password", "telegram_id": str(admin_id),
                                             "password": password})

        def csrf_from(self, html):
            m = re.search(r'name="csrf" value="([^"]+)"', html)
            assert m, "csrf missing"
            return m.group(1)

    yield Client()
    srv.shutdown()


def test_healthz_still_public(web):
    st, body, _ = web.open("/healthz")
    assert st == 200 and json.loads(body)["ok"] is True
    # no cookie → ends on login page (urllib follows the 303)
    st, body, _ = web.open("/admin")
    assert st == 200 and ("Admin" in body or "Sign in" in body or "Telegram" in body)
    assert "Dashboard" not in body


def test_non_admin_blocked_and_expired_code(web):
    st, body, _ = web.open("/admin/request-code", {"telegram_id": "12345"})
    assert st == 400 and "not an admin" in body.lower()
    # request real code
    st, body, _ = web.open("/admin/request-code", {"telegram_id": str(ADMIN)})
    assert st == 200 and "Code" in body
    from web.app import get_auth
    a = get_auth()
    code, exp = a.codes[ADMIN]
    # expire it
    a.codes[ADMIN] = (code, 0)
    st, body, _ = web.open("/admin/login", {"mode": "code", "telegram_id": str(ADMIN), "code": code})
    assert st == 403 and "Invalid or expired" in body


def test_password_login_session_and_csrf(web):
    st, body, hdrs = web.login_password()
    # 303 redirect to /admin — opener follows, we end on dashboard
    assert st == 200 and "Dashboard" in body
    st, body, _ = web.open("/admin/add")
    csrf = web.csrf_from(body)
    # CSRF missing -> 403
    st, body, _ = web.open("/admin/add", {"title": "X"})
    assert st == 403 and "CSRF" in body
    # page uses structured qualities, not a links textarea
    assert 'id="add-drama-form"' in web.open("/admin/add")[1]
    assert 'name="720p"' in web.open("/admin/add")[1] and "Episode links" not in web.open("/admin/add")[1]
    csrf = web.csrf_from(web.open("/admin/add")[1])
    st, body, _ = web.open("/admin/add", {
        "csrf": csrf, "title": "Web Drama", "year": "2026", "status": "Ongoing",
        "total": "16", "genres": "Romance", "synopsis": "hi",
        "ep_from": "1", "ep_to": "2", "720p": "https://x/{ep}",
    })
    assert st == 200 and ("Web Drama" in body or "Created" in body or "Saved" in body or "drama" in body.lower())
    d = web.db.find_drama("Web Drama")
    assert d is not None and [e.number for e in d.episodes] == [1, 2]


def test_add_edit_addep_newseason_complete_delete(web):
    web.login_password()
    _, body, _ = web.open("/admin/add")
    csrf = web.csrf_from(body)
    web.open("/admin/add", {
        "csrf": csrf, "title": "Season Show", "status": "Ongoing", "total": "2",
        "ep_from": "1", "ep_to": "2", "720p": "https://a/{ep}",
    })
    d = web.db.find_drama("Season Show")
    assert d and len(d.episodes) == 2 and not d.is_multi
    _, body, _ = web.open(f"/admin/drama/{d.id}")
    csrf = web.csrf_from(body)
    web.open("/admin/drama/edit", {
        "csrf": csrf, "drama_id": str(d.id), "title": "Season Show",
        "status": "Ongoing", "imdb": "8.1", "nextep": "2026-11-11", "air_time": "20:00",
        "genres": "Romance", "synopsis": "x", "total": "16",
    })
    d = web.db.get_drama(d.id)
    assert d.imdb == "8.1" and d.next_ep_date == "2026-11-11" and d.current.total_episodes == 16
    _, body, _ = web.open(f"/admin/drama/{d.id}")
    csrf = web.csrf_from(body)
    web.open("/admin/drama/newseason", {"csrf": csrf, "drama_id": str(d.id), "total": "16"})
    d = web.db.get_drama(d.id)
    assert d.is_multi and d.current.number == 2 and d.next_ep_date is None
    _, body, _ = web.open(f"/admin/drama/{d.id}")
    assert 'id="addep-form"' in body and 'name="720p"' in body and "＋ Part" in body
    assert 'name="season"' in body  # multi shows season picker
    csrf = web.csrf_from(body)
    st, body, _ = web.open("/admin/drama/addep", {
        "csrf": csrf, "drama_id": str(d.id), "season": "2", "episode": "1",
    })
    assert "At least one valid" in body
    _, body, _ = web.open(f"/admin/drama/{d.id}")
    csrf = web.csrf_from(body)
    web.open("/admin/drama/addep", {
        "csrf": csrf, "drama_id": str(d.id), "season": "2", "episode": "1",
        "1080p": "https://b/1",
    })
    _, body, _ = web.open(f"/admin/drama/{d.id}")
    csrf = web.csrf_from(body)
    web.open("/admin/drama/addep", {
        "csrf": csrf, "drama_id": str(d.id), "season": "2", "episode": "2",
        "720p": ["https://b/2a", "https://b/2b"],
        "720p_mirror": "https://b/2m",
        "480p": "https://b/2-480",
    })
    _, body, _ = web.open(f"/admin/drama/{d.id}")
    csrf = web.csrf_from(body)
    web.open("/admin/drama/addep", {
        "csrf": csrf, "drama_id": str(d.id), "season": "2", "episode": "3",
        "1080p": "https://b/3",
    })
    d2 = web.db.get_drama(d.id)
    assert [e.number for e in d2.season(2).episodes] == [1, 2, 3]
    ep2 = next(e for e in d2.season(2).episodes if e.number == 2)
    groups = dict(ep2.quality_groups())
    assert "480p" in groups and "720p" in groups
    assert len(groups["720p"]) == 3  # 2 parts + 1 mirror
    # form prefills next episode
    assert 'value="4"' in body or 'id="addep-ep" value="4"' in web.open(f"/admin/drama/{d.id}")[1]
    _, body, _ = web.open(f"/admin/drama/{d.id}")
    csrf = web.csrf_from(body)
    web.open("/admin/drama/complete", {"csrf": csrf, "drama_id": str(d.id), "season": "1"})
    assert web.db.get_drama(d.id).season(1).status == "Completed"
    assert web.db.get_drama(d.id).status == "Ongoing"
    _, body, _ = web.open(f"/admin/drama/{d.id}")
    csrf = web.csrf_from(body)
    web.open("/admin/drama/delete", {"csrf": csrf, "drama_id": str(d.id), "season": "1", "confirmed": "1"})
    assert web.db.get_drama(d.id).season(1) is None and len(web.db.get_drama(d.id).seasons) == 1
    _, body, _ = web.open(f"/admin/drama/{d.id}")
    csrf = web.csrf_from(body)
    st, body, _ = web.open("/admin/drama/delete", {"csrf": csrf, "drama_id": str(d.id), "confirmed": "1"})
    assert web.db.get_drama(d.id).deleted


def test_report_resolve_via_web(web):
    web.login_password()
    d = web.db.add_drama(title="R", status="Ongoing", episodes={1: [("HD", "https://x/1", "part")]})
    r = web.db.add_report(d.id, 55, "viewer", "b", episode=1, note="dead")
    _, body, _ = web.open("/admin/reports")
    assert f"#{r.id}" in body and "dead" in body
    csrf = web.csrf_from(body)
    web.open("/admin/report/resolve", {"csrf": csrf, "report_id": str(r.id), "action": "fixed"})
    assert web.db.get_report(r.id).status == "fixed"
    assert any(s.get("chat_id") == 55 for s in web.bot.sent)


def test_password_requires_admin_id(web):
    st, body, _ = web.open("/admin/login", {"mode": "password", "telegram_id": "99999", "password": "s3cret"})
    assert st == 403 and "Not an admin" in body


def test_add_drama_structured_links(web):
    web.login_password()
    _, body, _ = web.open("/admin/add")
    assert "From episode" in body and "＋ Part" in body and 'name="480p"' in body
    assert 'type="url" name="480p"' not in body
    assert 'type="text" class="link" name="480p"' in body
    csrf = web.csrf_from(body)
    # no links → drama with 0 episodes
    web.open("/admin/add", {"csrf": csrf, "title": "Empty Eps", "status": "Ongoing", "total": "16"})
    d = web.db.find_drama("Empty Eps")
    assert d and len(d.episodes) == 0 and d.total_episodes == 16
    # bad URL
    _, body, _ = web.open("/admin/add")
    csrf = web.csrf_from(body)
    st, body, _ = web.open("/admin/add", {
        "csrf": csrf, "title": "Bad URL", "ep_from": "1", "ep_to": "2", "720p": "ftp://x/{ep}",
    })
    assert "http" in body.lower()
    assert web.db.find_drama("Bad URL") is None
    # range + parts + mirrors with {ep}
    _, body, _ = web.open("/admin/add")
    csrf = web.csrf_from(body)
    web.open("/admin/add", {
        "csrf": csrf, "title": "Range Show", "status": "Ongoing", "total": "3",
        "ep_from": "1", "ep_to": "3",
        "720p": ["https://a/{ep}-p1", "https://a/{ep}-p2"],
        "720p_mirror": "https://m/{ep}",
        "1080p": "https://b/{ep}",
    })
    d = web.db.find_drama("Range Show")
    assert [e.number for e in d.episodes] == [1, 2, 3]
    ep1 = d.episodes[0]
    groups = dict(ep1.quality_groups())
    assert [l.url for l in groups["720p"]] == ["https://a/1-p1", "https://a/1-p2", "https://m/1"]
    assert groups["1080p"][0].url == "https://b/1"


def test_add_drama_expands_ep_over_multipart(web):
    """Browser posts multipart; {ep} must expand and repeated quality fields must all be kept."""
    web.login_password()
    _, body, _ = web.open("/admin/add")
    csrf = web.csrf_from(body)
    web.open("/admin/add", {
        "csrf": csrf, "title": "Multipart Show", "status": "Ongoing", "total": "3",
        "ep_from": "1", "ep_to": "3",
        "480p": "https://x/{ep}.mkv",
        "720p": ["https://a/{ep}-p1", "https://a/{ep}-p2"],
        "1080p": "https://b/{episode}.mkv",
    }, multipart=True)
    d = web.db.find_drama("Multipart Show")
    assert d, "drama was not created"
    assert [e.number for e in d.episodes] == [1, 2, 3]
    groups = dict(d.episodes[0].quality_groups())
    assert [l.url for l in groups["480p"]] == ["https://x/1.mkv"]
    assert [l.url for l in groups["720p"]] == ["https://a/1-p1", "https://a/1-p2"]
    assert [l.url for l in groups["1080p"]] == ["https://b/1.mkv"]
    groups3 = dict(d.episodes[2].quality_groups())
    assert [l.url for l in groups3["480p"]] == ["https://x/3.mkv"]


def test_redesigned_shell_keeps_contract(web):
    """New sidebar UI: cache-busted assets, nav, empty states; link inputs stay type=text."""
    st, body, _ = web.open("/admin/login")
    assert f"admin.css?v={H.ASSET_V}" in body and f"admin.js?v={H.ASSET_V}" in body and "Dashboard" not in body
    web.login_password()
    _, body, _ = web.open("/admin")
    assert 'id="sidebar"' in body and 'id="menu-btn"' in body and 'aria-current="page"' in body
    _, body, _ = web.open("/admin/reports")
    assert "No open reports" in body
    _, body, _ = web.open("/admin/add")
    assert 'id="ep-expand-preview"' in body and 'type="url"' not in body
    st, body, _ = web.open("/admin/does-not-exist")
    assert st == 404 and "Page not found" in body


def test_request_reply_via_web(web):
    web.login_password()
    r = web.db.add_request(4242, "fan", "Please add Reply 1988")
    _, body, _ = web.open("/admin/requests")
    assert "Please add Reply 1988" in body and 'action="/admin/request/reply"' in body
    assert "Added! Check the channel" in body and 'name="close" value="1" checked' in body
    csrf = web.csrf_from(body)
    st, body, _ = web.open("/admin/request/reply", {"csrf": csrf, "request_id": str(r.id),
                                                    "text": "Added! Check the channel 🎉", "close": "1",
                                                    "view": "all"})
    assert st == 200 and "Reply sent to @fan" in body
    dm = [m for m in web.bot.sent if m.get("chat_id") == 4242][-1]
    assert dm["text"] == '💬 Reply to your request "Please add Reply 1988":\n\nAdded! Check the channel 🎉'
    r2 = web.db.get_request(r.id)
    assert r2.status == "closed" and r2.reply_text.startswith("Added!") and r2.replied_at is not None
    assert "Replied" in body and "Closed" in body and "reply-history" in body
    # reply again without closing keeps history
    csrf = web.csrf_from(body)
    web.open("/admin/request/reply", {"csrf": csrf, "request_id": str(r.id), "text": "Season 2 too!"})
    assert web.db.get_request(r.id).status == "replied"
    assert [x.text for x in web.db.request_replies([r.id])[r.id]] == ["Added! Check the channel 🎉", "Season 2 too!"]
    # open list hides closed only; replied stays open
    _, body, _ = web.open("/admin/requests?status=open")
    assert "Please add Reply 1988" in body


def test_request_reply_web_failed_dm(web):
    web.login_password()
    r = web.db.add_request(5151, None, "Weak Hero")
    web.bot.blocked.add(5151)
    _, body, _ = web.open("/admin/requests")
    csrf = web.csrf_from(body)
    st, body, _ = web.open("/admin/request/reply", {"csrf": csrf, "request_id": str(r.id),
                                                    "text": "Coming soon, stay tuned", "close": "1"})
    assert st == 200 and "blocked the bot" in body and "flash toast err" in body
    r2 = web.db.get_request(r.id)
    assert r2.status == "open" and r2.reply_text is None and r2.replied_at is None
    assert web.db.request_replies([r.id])[r.id] == []
    # empty text is rejected without sending
    csrf = web.csrf_from(body)
    st, body, _ = web.open("/admin/request/reply", {"csrf": csrf, "request_id": str(r.id), "text": "  "})
    assert "empty" in body.lower()


def test_website_poster_field_add_edit_clear_and_thumb(web):
    """Website-only poster URL: Add + Edit fields with preview, validation, list thumbnail; Telegram poster untouched."""
    web.login_password()
    st, body, _ = web.open("/admin/add")
    assert 'name="web_poster_url"' in body and "data-wp-prev" in body and "Website poster URL" in body
    csrf = web.csrf_from(body)
    web.open("/admin/add", {"csrf": csrf, "title": "Web Poster Show", "status": "Ongoing",
                            "web_poster_url": "https://img.example/a.jpg?x=1&y=2"}, multipart=True)
    d = web.db.find_drama("Web Poster Show")
    assert d and d.web_poster_url == "https://img.example/a.jpg?x=1&y=2" and d.poster is None
    # list thumbnail: direct <img>, escaped, no referrer, letter fallback underneath
    _, body, _ = web.open("/admin/dramas")
    assert 'src="https://img.example/a.jpg?x=1&amp;y=2"' in body and 'referrerpolicy="no-referrer"' in body
    # edit page shows the field with the current value + preview image
    _, body, _ = web.open(f"/admin/drama/{d.id}")
    assert 'name="web_poster_url" value="https://img.example/a.jpg?x=1&amp;y=2"' in body
    assert re.search(r'class="wp-prev on" data-wp-prev[^>]*><img src="https://img\.example/a\.jpg', body)
    csrf = web.csrf_from(body)
    base = {"csrf": csrf, "drama_id": str(d.id), "title": "Web Poster Show", "status": "Ongoing",
            "genres": "", "synopsis": "", "nextep": "", "air_time": ""}
    # invalid (javascript:/quotes) is rejected and the old value kept
    web.open("/admin/drama/edit", {**base, "web_poster_url": 'javascript:alert(1)'})
    assert web.db.get_drama(d.id).web_poster_url == "https://img.example/a.jpg?x=1&y=2"
    web.open("/admin/drama/edit", {**base, "web_poster_url": 'https://x.example/"onerror=alert(1)'})
    assert web.db.get_drama(d.id).web_poster_url == "https://img.example/a.jpg?x=1&y=2"
    web.open("/admin/drama/edit", {**base, "web_poster_url": "https://img.example/b.png"})
    assert web.db.get_drama(d.id).web_poster_url == "https://img.example/b.png"
    web.open("/admin/drama/edit", {**base, "web_poster_url": ""})
    d = web.db.get_drama(d.id)
    assert d.web_poster_url is None and d.poster is None
    # Add rejects a non-http(s) website poster
    _, body, _ = web.open("/admin/add")
    web.open("/admin/add", {"csrf": web.csrf_from(body), "title": "Bad WP", "status": "Ongoing",
                            "web_poster_url": "ftp://x/y.jpg"}, multipart=True)
    assert web.db.find_drama("Bad WP") is None


def test_add_drama_season_2_add_season_and_bulk(web):
    web.login_password()
    _, body, _ = web.open("/admin/add")
    assert 'name="season"' in body and 'id="add-season"' in body
    assert "Season 1 episodes" in body
    csrf = web.csrf_from(body)
    web.open("/admin/add", {
        "csrf": csrf, "title": "S2 Only", "status": "Ongoing", "season": "2", "total": "16",
        "ep_from": "1", "ep_to": "2", "720p": "https://s2/{ep}", "silent": "1",
    })
    d = web.db.find_drama("S2 Only")
    assert d and d.season(1) is None and d.current.number == 2
    assert [e.number for e in d.season(2).episodes] == [1, 2]
    # no channel post because silent
    assert not any(x.get("post_card") == d.id for x in web.bot.sent)
    _, body, _ = web.open(f"/admin/drama/{d.id}")
    assert "Season 2" in body and 'id="season-2"' in body and 'id="season-1"' not in body
    assert "Add season" in body and 'name="season"' in body
    csrf = web.csrf_from(body)
    web.open("/admin/drama/newseason", {
        "csrf": csrf, "drama_id": str(d.id), "season": "3", "total": "10", "silent": "1",
    })
    d = web.db.get_drama(d.id)
    assert d.season(3) and d.season(3).total_episodes == 10 and d.season(1) is None
    # Add episode into the new season via the picker
    _, body, _ = web.open(f"/admin/drama/{d.id}")
    csrf = web.csrf_from(body)
    web.open("/admin/drama/addep", {
        "csrf": csrf, "drama_id": str(d.id), "season": "3", "episode": "1",
        "1080p": "https://s3/1", "silent": "1",
    })
    assert [e.number for e in web.db.get_drama(d.id).season(3).episodes] == [1]
    # Bulk add can create Season 4
    _, body, _ = web.open(f"/admin/drama/{d.id}/bulk")
    assert "Add a new season" in body
    csrf = web.csrf_from(body)
    st, body, hdrs = web.open("/admin/drama/bulk", {
        "csrf": csrf, "drama_id": str(d.id), "season": "__new__", "new_season": "4",
        "mode": "range", "ep_from": "1", "ep_to": "3", "720p": "https://s4/{ep}",
        "on_existing": "skip", "silent": "1", "action": "import",
    })
    d = web.db.get_drama(d.id)
    assert d.season(4) and [e.number for e in d.season(4).episodes] == [1, 2, 3]
    assert d.season(1) is None

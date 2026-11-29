"""Admin upgrades: overview cards, drama list sort, top episodes, toasts, delete confirm."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import text

from db import Click, Database
from tests.test_admin_web import web  # fixture
from web import html as H

TZ = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 11, 29, 16, 30, tzinfo=TZ)


def _naive_utc(dt: datetime) -> datetime:
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def _stamp(db, table: str, id_col: str, pk: int, when: datetime, col: str = "created_at") -> None:
    with db.engine.begin() as c:
        c.execute(text(f"UPDATE {table} SET {col} = :t WHERE {id_col} = :id"),
                  {"t": _naive_utc(when) if when.tzinfo else when, "id": pk})
    db.invalidate_live_stats()


def _add_clicks(db, drama_id, episode, quality, n, when, season=None):
    with db.session() as s:
        for _ in range(n):
            s.add(Click(drama_id=drama_id, episode=episode, quality=quality,
                        season=season, created_at=_naive_utc(when)))
        s.commit()
    db.invalidate_live_stats()


def _seed(db: Database):
    d_alpha = db.add_drama(title="Alchemy of Souls", status="Completed", year=2022, total_episodes=20,
                           web_poster_url="https://i.mydramalist.com/abcDE_4e.jpg",
                           episodes={i: [("720p", f"https://a/{i}", "part")] for i in range(1, 5)})
    d_new = db.add_drama(title="When Life Gives You Tangerines", status="Ongoing", year=2025, total_episodes=16,
                         web_poster_url="https://i.mydramalist.com/xyz12_4f.jpg",
                         episodes={1: [("1080p", "https://b/1", "part")],
                                   2: [("1080p", "https://b/2", "part")]})
    d_hot = db.add_drama(title="Squid Game", status="Ongoing", year=2021, total_episodes=9,
                         episodes={1: [("720p", "https://c/1", "part")],
                                   2: [("720p", "https://c/2", "part")]})
    # Newest first should put d_hot last if we stamp it oldest? We want:
    # latest (updated_at desc): d_new, d_hot, d_alpha
    _stamp(db, "dramas", "id", d_alpha.id, NOW - timedelta(days=20), "updated_at")
    _stamp(db, "dramas", "id", d_hot.id, NOW - timedelta(days=3), "updated_at")
    _stamp(db, "dramas", "id", d_new.id, NOW - timedelta(hours=2), "updated_at")
    _stamp(db, "dramas", "id", d_alpha.id, NOW - timedelta(days=20), "created_at")
    _stamp(db, "dramas", "id", d_hot.id, NOW - timedelta(days=10), "created_at")
    _stamp(db, "dramas", "id", d_new.id, NOW - timedelta(days=2), "created_at")

    # Episode uploads: one today on d_new ep2, one 3 days ago on d_new ep1, older on d_alpha
    eps_new = {e.number: e for e in db.get_drama(d_new.id).episodes}
    _stamp(db, "episodes", "id", eps_new[1].id, NOW - timedelta(days=3))
    _stamp(db, "episodes", "id", eps_new[2].id, NOW - timedelta(hours=3))
    for e in db.get_drama(d_alpha.id).episodes:
        _stamp(db, "episodes", "id", e.id, NOW - timedelta(days=18))
    for e in db.get_drama(d_hot.id).episodes:
        _stamp(db, "episodes", "id", e.id, NOW - timedelta(days=9))

    # Clicks: d_hot most overall (12 this week + 2 old), d_new 5 today, d_alpha 1 this week
    _add_clicks(db, d_hot.id, 2, "720p", 7, NOW - timedelta(hours=4), season=1)
    _add_clicks(db, d_hot.id, 1, "1080p", 5, NOW - timedelta(days=2), season=1)
    _add_clicks(db, d_hot.id, 1, "720p", 2, NOW - timedelta(days=20), season=1)
    _add_clicks(db, d_new.id, 2, "1080p", 5, NOW - timedelta(hours=1))
    _add_clicks(db, d_alpha.id, 3, "720p", 1, NOW - timedelta(days=1))
    return d_alpha, d_new, d_hot


def test_click_history_is_derived_from_clicks_table(tmp_path):
    """No daily aggregate table: today / 7-day counts and top episodes come from clicks.created_at."""
    db = Database(f"sqlite:///{tmp_path}/upgrade.db")
    d_alpha, d_new, d_hot = _seed(db)
    data = db.live_stats(TZ, NOW)
    t = data["totals"]
    assert t["dramas"] == 3 and t["episodes"] == 4 + 2 + 2
    # today = since local midnight 2026-11-29 IST: 7 on squid ep2 + 5 on tangerines ep2
    assert t["clicks_today"] == 12
    # last 7 local days include the 5 (2d ago) + 1 (1d ago) as well; exclude the 20d-old pair
    assert t["clicks_7d"] == 7 + 5 + 5 + 1
    assert t["uploads_today"] == 1
    assert t["uploads_7d"] == 2  # tangerines ep1 (3d) + ep2 (today)

    series = data["series"]
    assert series["days"][-1] == "2026-11-29"
    assert series["clicks"][-1] == 12
    idx_2d = series["days"].index("2026-11-27")
    assert series["clicks"][idx_2d] == 5

    top = {r["title"]: r["clicks"] for r in data["top_clicked_7d"]}
    assert top["Squid Game"] == 12 and top["When Life Gives You Tangerines"] == 5
    eps = {(r["title"], r["episode"]): r for r in data["top_clicked_episodes_7d"]}
    assert eps[("Squid Game", 2)]["clicks"] == 7
    assert eps[("Squid Game", 2)]["label"] == "Squid Game · S1 Ep 2"
    assert eps[("When Life Gives You Tangerines", 2)]["clicks"] == 5
    assert " · Ep 2" in eps[("When Life Gives You Tangerines", 2)]["label"]

    from sqlalchemy import inspect as sa_inspect
    names = sa_inspect(db.engine).get_table_names()
    assert "daily_clicks" not in names and "click_days" not in names and "clicks" in names


def test_dashboard_overview_top_episodes_toasts_and_modal(web):
    _seed(web.db)
    web.login_password()
    st, body, _ = web.open("/admin")
    assert st == 200
    assert 'id="overview"' in body
    assert "Total dramas" in body and 'data-n="clicks_today"' in body
    assert "New uploads today" in body and "this week" in body
    assert "Today" in body and "clicks" in body
    assert "Clicks this week" in body
    assert 'data-week-chart' in body and 'aria-label="Clicks last 7 days"' in body
    assert 'id="top-content"' in body and "Top episodes" in body
    assert "Squid Game · S1 Ep 2" in body
    assert 'id="confirm-modal"' in body and 'id="confirm-ok"' in body
    assert 'class="toasts"' in body
    # flash messages still render as toasts
    _, body, _ = web.open("/admin?ok=Drama+deleted")
    assert 'flash toast ok' in body and "Drama deleted" in body
    _, body, _ = web.open("/admin?err=Could+not+delete")
    assert 'flash toast err' in body and "Could not delete" in body


def test_drama_list_thumbs_badges_counts_and_sort(web):
    d_alpha, d_new, d_hot = _seed(web.db)
    web.login_password()
    st, body, _ = web.open("/admin/dramas")
    assert st == 200
    # small MDL variants, lazy-loaded thumbs, badges, episode counts, sort controls
    assert "i.mydramalist.com/abcDE_4c.jpg" in body
    assert "i.mydramalist.com/xyz12_4c.jpg" in body
    assert "_4e.jpg" not in body and "_4f.jpg" not in body
    assert 'loading="lazy"' in body
    assert "Ongoing" in body and "Completed" in body
    assert "4/20" in body or "4 eps" in body
    assert 'name="sort"' in body and "Most clicked" in body and "A–Z" in body
    assert ">Clicks<" in body

    def titles(html):
        import re
        return re.findall(r"href=['\"]/admin/drama/\d+['\"]><b>([^<]+)</b>", html)

    # default newest: d_new, d_hot, d_alpha
    latest = titles(body)
    assert latest[:3] == ["When Life Gives You Tangerines", "Squid Game", "Alchemy of Souls"]

    _, body, _ = web.open("/admin/dramas?sort=clicked")
    clicked = titles(body)
    assert clicked[:3] == ["Squid Game", "When Life Gives You Tangerines", "Alchemy of Souls"]
    assert 'value="clicked" selected' in body
    # click totals shown (all-time: squid 14, tangerines 5, alchemy 1)
    assert ">14<" in body and ">5<" in body

    _, body, _ = web.open("/admin/dramas?sort=az")
    az = titles(body)
    assert az[:3] == ["Alchemy of Souls", "Squid Game", "When Life Gives You Tangerines"]

    # search keeps sort
    _, body, _ = web.open("/admin/dramas?q=Game&sort=clicked")
    assert "Squid Game" in body and "Alchemy of Souls" not in body


def test_list_dramas_orders_efficiently_and_keeps_title_alias(tmp_path):
    db = Database(f"sqlite:///{tmp_path}/sort.db")
    d_alpha, d_new, d_hot = _seed(db)
    latest, total = db.list_dramas(limit=10, order="latest")
    assert total == 3
    assert [d.title for d in latest] == [
        "When Life Gives You Tangerines", "Squid Game", "Alchemy of Souls"]
    assert [d.click_count for d in latest] == [5, 14, 1]
    by_clicks, _ = db.list_dramas(limit=10, order="clicked")
    assert [d.title for d in by_clicks] == [
        "Squid Game", "When Life Gives You Tangerines", "Alchemy of Souls"]
    # Telegram still uses order="title"
    by_title, _ = db.list_dramas(limit=10, order="title")
    assert [d.title for d in by_title] == [
        "Alchemy of Souls", "Squid Game", "When Life Gives You Tangerines"]


def test_delete_requires_confirm_and_keeps_csrf(web):
    d = web.db.add_drama(title="Doomed Show", status="Ongoing",
                         episodes={1: [("HD", "https://x/1", "part")]})
    web.login_password()
    _, body, _ = web.open(f"/admin/drama/{d.id}")
    assert 'data-confirm="' in body and "Delete the WHOLE drama" in body
    assert 'id="confirm-modal"' in body
    csrf = web.csrf_from(body)

    # missing CSRF is still rejected
    st, body, _ = web.open("/admin/drama/delete", {"drama_id": str(d.id), "confirmed": "1"})
    assert st == 403 and "CSRF" in body
    assert web.db.get_drama(d.id).deleted is False

    # first POST without confirmed shows the confirm page and does not delete
    st, body, _ = web.open("/admin/drama/delete", {"csrf": csrf, "drama_id": str(d.id)})
    assert st == 200 and 'id="confirm-page"' in body
    assert "Delete this drama?" in body and "Doomed Show" in body
    assert 'name="confirmed" value="1"' in body
    assert 'name="csrf"' in body and 'name="drama_id"' in body
    assert web.db.get_drama(d.id).deleted is False

    csrf2 = web.csrf_from(body)
    st, body, _ = web.open("/admin/drama/delete", {
        "csrf": csrf2, "drama_id": str(d.id), "confirmed": "1",
    })
    assert web.db.get_drama(d.id).deleted is True
    assert "Drama deleted" in body or "deleted" in body.lower()

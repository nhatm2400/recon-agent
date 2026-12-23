"""Bản chạy thử công khai: người lạ dùng chung một máy chủ nhưng không thấy sổ của nhau."""

import sys

import pytest
from starlette.testclient import TestClient
from test_proposals import make_book, read
from test_web import decide, pick

from recon import __main__ as cli
from recon import public
from recon.models import UNKNOWN, WRONG_REF


@pytest.fixture
def app(tmp_path):
    book = make_book(tmp_path, "C AN CK")
    read(book, "FT0", "AN")
    return public.per_visitor(book, tmp_path)


def visitor(app):
    """Một trình duyệt mới vừa mở trang."""
    client = TestClient(app, base_url="https://demo.example")
    assert client.get("/").status_code == 200
    return client


def done(client):
    return client.get("/api/cases").json()["done"]


def test_every_visitor_has_a_ledger_of_their_own(app):
    lan, minh = visitor(app), visitor(app)
    assert "chỉ mình bạn thấy" in lan.get("/api/cases").json()["notice"]
    assert decide(lan, pick(lan)).json() == {"saved": 1}
    assert (done(lan), done(minh)) == (1, 0)
    assert decide(minh, pick(minh)).json() == {"saved": 1}  # dòng tiền này Lan đã gắn, ở sổ khác
    assert lan.get("/").headers.get("set-cookie") is None  # mở lại trang thì vẫn là sổ cũ


@pytest.mark.parametrize("cookie", ["", "../../x", "a" * 21, "a" * 23, "ă" * 22])
def test_a_visit_without_a_good_cookie_never_opens_a_ledger(app, tmp_path, cookie):
    client = TestClient(app, base_url="https://demo.example")
    before = set(tmp_path.iterdir())
    headers = {"cookie": f"visitor={cookie}".encode()}
    assert client.get("/api/cases", headers=headers).status_code == 400
    assert set(tmp_path.iterdir()) == before
    assert "set-cookie" not in client.get("/page/app.js", headers=headers).headers
    assert "HttpOnly" in client.get("/", headers=headers).headers["set-cookie"]


def test_the_ledger_unused_for_longest_makes_room(app, monkeypatch):
    monkeypatch.setattr(public, "KEEP", 2)
    lan, minh = visitor(app), visitor(app)
    for client in (lan, minh):
        decide(client, pick(client))
    assert done(lan) == 1  # Lan vừa quay lại nên Minh thành người lâu chưa dùng nhất
    assert done(visitor(app)) == 0
    assert (done(lan), done(minh)) == (1, 0)


@pytest.mark.parametrize(("flags", "host"), [([], "127.0.0.1"), (["--public"], "0.0.0.0")])
def test_the_demo_shows_real_readings_without_a_key(tmp_path, monkeypatch, flags, host):
    hosts = []

    def run(app, **options):
        hosts.append(options["host"])
        client = TestClient(app, base_url="http://localhost")
        client.get("/")
        found, unclear = (
            client.get("/api/cases", params={"group": group, "take": 1000}).json()["rows"]
            for group in (WRONG_REF, UNKNOWN)
        )
        assert sum(row["by_model"] for row in found) == 40
        assert unclear and not [row for row in unclear if "Chưa đọc" in row["reason"]]

    monkeypatch.setattr(cli.uvicorn, "run", run)
    monkeypatch.setattr(sys, "argv", ["recon", "demo", "--data", str(tmp_path / "d"), *flags])
    monkeypatch.setattr(sys.stdout, "reconfigure", lambda **_: None, raising=False)
    monkeypatch.setattr(sys.stderr, "reconfigure", lambda **_: None, raising=False)
    cli.main()
    assert hosts == [host]

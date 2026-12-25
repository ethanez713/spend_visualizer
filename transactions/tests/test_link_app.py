"""The Link server's routes, with a fake Plaid client: what it refuses, and that an
issued access token is never lost."""
import pytest

from src import app as link_app
from src.plaid_client import load_tokens


class FakePlaid:
    def __init__(self, *, exchange_error=None, item_error=None):
        self.exchange_error = exchange_error
        self.item_error = item_error
        self.link_requests = []

    def link_token_create(self, request):
        self.link_requests.append(request.to_dict())
        return {"link_token": "link-1"}

    def item_public_token_exchange(self, request):
        if self.exchange_error:
            raise self.exchange_error
        return {"access_token": "access-1", "item_id": "item-1"}

    def item_get(self, request):
        if self.item_error:
            raise self.item_error
        return {"item": {"institution_id": "ins_1"}}

    def institutions_get_by_id(self, request):
        return {"institution": {"name": "Globex Bank"}}


@pytest.fixture
def browser(state, monkeypatch):
    def _open(plaid=None):
        monkeypatch.setattr(link_app, "get_client", lambda: plaid or FakePlaid())
        monkeypatch.setitem(link_app.app.config, "OWNER", "u1")
        return link_app.app.test_client()
    return _open


@pytest.mark.parametrize("host", ["127.0.0.1:5000", "localhost:5000"])
def given_loopback_host_when_requested_then_served(browser, host):
    assert browser().get("/linked", headers={"Host": host}).status_code == 200


def given_foreign_host_when_requested_then_refused(browser):
    # DNS rebinding: another site's name resolving to 127.0.0.1 in the user's browser.
    assert browser().get("/linked", headers={"Host": "evil.example"}).status_code == 400


def given_public_token_when_exchanged_then_token_stored_with_its_owner(browser):
    response = browser().post("/exchange", json={"public_token": "public-1"})

    assert response.get_json() == {"institution": "Globex Bank", "item_id": "item-1"}
    assert load_tokens() == [{"access_token": "access-1", "item_id": "item-1",
                              "institution": "Globex Bank", "owner": "u1"}]


def given_institution_lookup_fails_when_exchanged_then_token_still_stored(browser):
    browser(FakePlaid(item_error=RuntimeError("down"))).post(
        "/exchange", json={"public_token": "public-1"})

    (token,) = load_tokens()
    assert token["access_token"] == "access-1"


def given_exchange_fails_when_posted_then_502_and_nothing_stored(browser):
    response = browser(FakePlaid(exchange_error=RuntimeError("expired"))).post(
        "/exchange", json={"public_token": "public-1"})

    assert response.status_code == 502
    assert load_tokens() == []


def given_form_post_when_exchanged_then_refused(browser):
    # A cross-site form can only send these types; JSON would need a CORS preflight.
    response = browser().post("/exchange", data={"public_token": "public-1"})

    assert response.status_code == 400
    assert load_tokens() == []


def given_linked_bank_when_reconnected_then_plaid_gets_its_token_and_the_browser_does_not(browser):
    plaid = FakePlaid()
    client = browser(plaid)
    client.post("/exchange", json={"public_token": "public-1"})
    before = load_tokens()

    response = client.post("/create_link_token", json={"item_id": "item-1"})

    assert response.get_json() == {"link_token": "link-1"}
    (sent,) = plaid.link_requests
    assert sent["access_token"] == "access-1"
    assert "products" not in sent and "transactions" not in sent
    assert load_tokens() == before
    assert client.get("/linked").get_json() == [{"institution": "Globex Bank", "item_id": "item-1"}]


def given_unknown_bank_when_reconnected_then_404_and_plaid_is_not_asked(browser):
    plaid = FakePlaid()
    response = browser(plaid).post("/create_link_token", json={"item_id": "item-9"})

    assert response.status_code == 404
    assert plaid.link_requests == []


def given_no_bank_named_when_token_requested_then_a_new_link_asks_for_full_history(browser):
    plaid = FakePlaid()
    browser(plaid).post("/create_link_token", json={})

    (sent,) = plaid.link_requests
    assert "access_token" not in sent
    assert sent["transactions"]["days_requested"] == 730

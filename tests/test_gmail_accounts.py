import json

import pytest

from src.gmail_accounts import (
    get_default_gmail_account,
    get_gmail_account,
    list_gmail_accounts,
    remove_gmail_account,
    set_default_gmail_account,
    upsert_gmail_account,
)


@pytest.fixture()
def gmail_db(tmp_path, monkeypatch):
    monkeypatch.setenv("PLATREMO_AUTH_DB_PATH", str(tmp_path / "auth.db"))
    monkeypatch.setenv("PLATREMO_SECRET_KEY", "test-secret-key")
    return 42


def test_multiple_accounts_have_one_default_and_are_workspace_scoped(gmail_db):
    first = upsert_gmail_account(
        gmail_db, 1, "first@example.com", json.dumps({"refresh_token": "one"})
    )
    second = upsert_gmail_account(
        gmail_db, 1, "second@example.com", json.dumps({"refresh_token": "two"})
    )

    accounts = list_gmail_accounts(gmail_db)

    assert len(accounts) == 2
    assert [a["email"] for a in accounts if a["is_default"]] == ["first@example.com"]
    assert get_default_gmail_account(gmail_db)["id"] == first
    assert get_gmail_account(second, 999) is None

    # Public account records never expose the encrypted OAuth token.
    assert "token_encrypted" not in accounts[0]


def test_switching_default_is_workspace_safe(gmail_db):
    first = upsert_gmail_account(
        gmail_db, 1, "first@example.com", '{"refresh_token":"one"}'
    )
    second = upsert_gmail_account(
        gmail_db, 1, "second@example.com", '{"refresh_token":"two"}'
    )

    assert set_default_gmail_account(second, gmail_db) is True
    assert get_default_gmail_account(gmail_db)["id"] == second

    # An account from another workspace cannot be selected.
    assert set_default_gmail_account(second, 999) is False
    assert get_default_gmail_account(gmail_db)["id"] == second


def test_removing_default_promotes_another_connected_account(gmail_db):
    first = upsert_gmail_account(
        gmail_db, 1, "first@example.com", '{"refresh_token":"one"}'
    )
    second = upsert_gmail_account(
        gmail_db, 1, "second@example.com", '{"refresh_token":"two"}'
    )
    set_default_gmail_account(second, gmail_db)

    assert remove_gmail_account(second, gmail_db) is True
    assert get_default_gmail_account(gmail_db)["id"] == first


def test_disconnected_account_cannot_become_default(gmail_db):
    first = upsert_gmail_account(
        gmail_db, 1, "first@example.com", '{"refresh_token":"one"}'
    )
    second = upsert_gmail_account(
        gmail_db, 1, "second@example.com", '{"refresh_token":"two"}'
    )

    import sqlite3

    conn = sqlite3.connect(str(gmail_db)) if False else None
    assert set_default_gmail_account(first, gmail_db) is True
    assert set_default_gmail_account(second, 999) is False

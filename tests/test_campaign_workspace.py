import pytest

from src.campaign_database import create_campaign, get_campaign
from src.campaign_sender import CampaignSender


class _StubGmail:
    """These tests check workspace/account guards, not Gmail itself."""

    def __init__(self, **kwargs):
        self.account_id = kwargs.get("account_id")
        self.workspace_id = kwargs.get("workspace_id")


@pytest.fixture()
def campaign_db(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "emails.db"))
    monkeypatch.setattr("src.campaign_sender.GmailEmailConnector", _StubGmail)


def test_campaign_persists_workspace_and_account_scope(campaign_db):
    assert create_campaign(
        campaign_id="campaign-1",
        name="Test",
        subject="Subject",
        body="Body",
        sender_email="first@example.com",
        recipient_count=1,
        account_id=10,
        workspace_id=1,
    ) is True

    campaign = get_campaign("campaign-1")

    assert campaign["workspace_id"] == 1
    assert campaign["account_id"] == 10


def test_campaign_sender_rejects_wrong_workspace(campaign_db):
    assert create_campaign(
        campaign_id="campaign-2",
        name="Test",
        subject="Subject",
        body="Body",
        sender_email="first@example.com",
        recipient_count=1,
        account_id=10,
        workspace_id=1,
    ) is True

    sender = CampaignSender(
        account_id=10,
        workspace_id=999,
    )

    result = sender.process_campaign("campaign-2")

    assert result["error"] == (
        "Campaign does not belong to the active workspace"
    )


def test_campaign_sender_rejects_wrong_gmail_account(campaign_db):
    assert create_campaign(
        campaign_id="campaign-3",
        name="Test",
        subject="Subject",
        body="Body",
        sender_email="first@example.com",
        recipient_count=1,
        account_id=10,
        workspace_id=1,
    ) is True

    sender = CampaignSender(
        account_id=20,
        workspace_id=1,
    )

    result = sender.process_campaign("campaign-3")

    assert result["error"] == (
        "Campaign Gmail account does not match the active account"
    )

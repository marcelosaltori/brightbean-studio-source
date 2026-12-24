"""Regression for the actual HTMX filter payload, including empty All options."""

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.inbox.models import InboxMessage
from apps.inbox.services import set_message_labels
from apps.members.models import WorkspaceMembership
from apps.social_accounts.models import SocialAccount
from apps.workspaces.models import Workspace


@pytest.mark.django_db
@pytest.mark.parametrize("selected_type", ["dm", ""])
def test_feed_all_options_do_not_hide_messages(client, org_owner, organization, selected_type):
    workspace = Workspace.objects.create(name="Inbox filters", organization=organization)
    WorkspaceMembership.objects.create(user=org_owner, workspace=workspace, workspace_role="owner")
    account = SocialAccount.objects.create(
        workspace=workspace, platform="instagram_login", account_platform_id="ig-test", account_name="Test account"
    )
    for kind in ["dm", "comment"]:
        InboxMessage.objects.create(
            workspace=workspace,
            social_account=account,
            platform_message_id=f"test-{kind}",
            message_type=kind,
            body=f"Visible {kind}",
            received_at=timezone.now(),
        )
    client.force_login(org_owner)

    response = client.get(
        reverse("inbox:feed", kwargs={"workspace_id": workspace.id}),
        {"q": "", "platform": "", "account": "", "type": selected_type, "status": "", "sentiment": ""},
        HTTP_HX_REQUEST="true",
    )

    assert response.status_code == 200
    assert b"Visible dm" in response.content
    assert (b"Visible comment" in response.content) == (not selected_type)


@pytest.mark.django_db
def test_feed_filters_by_account_and_label(client, org_owner, organization):
    workspace = Workspace.objects.create(name="Inbox labels", organization=organization)
    WorkspaceMembership.objects.create(user=org_owner, workspace=workspace, workspace_role="owner")
    accounts = [
        SocialAccount.objects.create(
            workspace=workspace,
            platform="instagram_login",
            account_platform_id=f"ig-{handle}",
            account_name=handle,
            account_handle=handle,
            connection_status="connected",
        )
        for handle in ("shop", "studio")
    ]
    for account in accounts:
        for label in ("wants to buy", "praise"):
            message = InboxMessage.objects.create(
                workspace=workspace,
                social_account=account,
                platform_message_id=f"{account.account_handle}-{label}",
                message_type="dm",
                body=f"Body {account.account_handle} {label}",
                received_at=timezone.now(),
            )
            set_message_labels(message, [label])
    client.force_login(org_owner)
    url = reverse("inbox:feed", kwargs={"workspace_id": workspace.id})

    page = client.get(url).content.decode()
    assert page.count('<option value="instagram_login"') == 1
    assert '<option value="wants to buy"' in page
    assert "@studio" in page

    rows = client.get(
        url, {"account": accounts[0].id, "label": "wants to buy"}, HTTP_HX_REQUEST="true"
    ).content.decode()
    assert "Body shop wants to buy" in rows
    assert "Body shop praise" not in rows
    assert "Body studio" not in rows

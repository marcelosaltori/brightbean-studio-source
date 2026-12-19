"""Meta's deauthorize and data deletion callbacks for Instagram Login.

Meta POSTs a ``signed_request`` when a person removes the app on Instagram, and
another when they ask for their data to be deleted. Both are configured under
"Business login settings" in the app dashboard.

https://developers.facebook.com/docs/development/create-an-app/app-dashboard/data-deletion-callback
"""

import base64
import binascii
import hashlib
import hmac
import json
import logging

from django.db import transaction
from django.db.models import Q
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST
from django_ratelimit.decorators import ratelimit

from apps.credentials.models import resolve_app_secret, resolve_app_secrets

from .models import DataDeletionRequest, SocialAccount

logger = logging.getLogger(__name__)

PLATFORM = "instagram_login"
# Meta does not document whether the Instagram app or its parent Meta app signs
# these, so either secret is accepted. Both belong to the same owner, and an
# account is only touched by a secret of its own organization.
SIGNING_PLATFORMS = ("instagram_login", "instagram", "facebook")


def _b64url_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def parse_signed_request(raw: str) -> tuple[dict, set[str]] | None:
    """Return the payload and the app secrets that signed it, or None."""
    encoded_signature, _, encoded_payload = raw.partition(".")
    try:
        signature = _b64url_decode(encoded_signature)
        signed = encoded_payload.encode("ascii")
        secrets = {
            secret
            for secret in resolve_app_secrets(*SIGNING_PLATFORMS)
            if hmac.compare_digest(hmac.new(secret.encode(), signed, hashlib.sha256).digest(), signature)
        }
        if not secrets:
            return None
        payload = json.loads(_b64url_decode(encoded_payload))
    except (binascii.Error, ValueError):
        return None
    if not isinstance(payload, dict) or str(payload.get("algorithm", "")).upper() != "HMAC-SHA256":
        return None
    return payload, secrets


def _accounts_for(payload: dict, secrets: set[str]) -> list[SocialAccount]:
    """Every connection of the person in ``payload``, in any workspace."""
    user_id = str(payload.get("user_id") or "")
    if not user_id:
        return []
    matches = SocialAccount.objects.filter(
        Q(app_scoped_id=user_id) | Q(account_platform_id=user_id), platform=PLATFORM
    ).select_related("workspace")
    return [
        account
        for account in matches
        if any(
            resolve_app_secret(platform, account.workspace.organization_id) in secrets for platform in SIGNING_PLATFORMS
        )
    ]


def _mark_disconnected(accounts: list[SocialAccount]) -> None:
    """Drop the dead grant so nothing keeps polling or publishing with it."""
    SocialAccount.objects.filter(pk__in=[account.pk for account in accounts]).update(
        connection_status=SocialAccount.ConnectionStatus.DISCONNECTED,
        oauth_access_token="",
        oauth_refresh_token="",
        token_expires_at=None,
        webhooks_active=None,
        last_error="Access was removed on Instagram. Reconnect the account to use it again.",
        updated_at=timezone.now(),
    )


def _read_callback(request, name: str) -> list[SocialAccount] | None:
    parsed = parse_signed_request(request.POST.get("signed_request", ""))
    if parsed is None:
        logger.warning("Instagram %s callback rejected: invalid signed request.", name)
        return None
    accounts = _accounts_for(*parsed)
    log = logger.info if accounts else logger.warning
    log("Instagram %s callback accepted: matched_accounts=%d", name, len(accounts))
    return accounts


@csrf_exempt
@ratelimit(key="ip", rate="60/m", block=True)
@require_POST
def deauthorize(request):
    """The person removed the app on Instagram: show the account as disconnected."""
    accounts = _read_callback(request, "deauthorize")
    if accounts is None:
        return HttpResponseForbidden("Invalid signed request.")
    _mark_disconnected(accounts)
    return JsonResponse({"success": True})


@csrf_exempt
@ratelimit(key="ip", rate="60/m", block=True)
@require_POST
def data_deletion(request):
    """The person asked for their data to be deleted.

    The deletion runs in the worker: an account can hold thousands of messages,
    and Meta only needs to hear that it was started and where to follow it.
    """
    from .tasks import run_data_deletion

    accounts = _read_callback(request, "data deletion")
    if accounts is None:
        return HttpResponseForbidden("Invalid signed request.")
    with transaction.atomic():
        _mark_disconnected(accounts)
        deletion = DataDeletionRequest.objects.create(
            account_ids=[str(account.pk) for account in accounts],
            completed_at=None if accounts else timezone.now(),
        )
        if accounts:
            run_data_deletion(deletion.pk)
    path = reverse("inbox_webhooks:data_deletion_status", args=[deletion.confirmation_code])
    return JsonResponse({"url": request.build_absolute_uri(path), "confirmation_code": deletion.confirmation_code})


@ratelimit(key="ip", rate="60/m", block=True)
@require_GET
def data_deletion_status(request, code):
    """Public page where the person follows their request."""
    deletion = get_object_or_404(DataDeletionRequest, confirmation_code=code)
    response = render(request, "social_accounts/data_deletion_status.html", {"deletion": deletion})
    response["X-Robots-Tag"] = "noindex"
    return response


def delete_requested_data(deletion_id: int) -> None:
    """Delete every account named by a request. Safe to run again after a failure."""
    from .services import delete_account
    from .youtube_compliance import delete_notification_copies, invalidate_pending_jobs

    deletion = DataDeletionRequest.objects.get(pk=deletion_id)
    if deletion.completed_at:
        return
    for account in SocialAccount.objects.filter(pk__in=deletion.account_ids, platform=PLATFORM):
        with transaction.atomic():
            # In-app notifications quote the message and point at it by id only.
            delete_notification_copies(account.inbox_messages.all())
            invalidate_pending_jobs(account)
            delete_account(account)
    deletion.accounts_deleted = len(deletion.account_ids)
    deletion.account_ids = []
    deletion.completed_at = timezone.now()
    deletion.save(update_fields=["accounts_deleted", "account_ids", "completed_at"])
    logger.info("Data deletion finished: accounts=%d", deletion.accounts_deleted)

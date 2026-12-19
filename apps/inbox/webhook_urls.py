"""Webhook URL patterns - not auth-protected, CSRF-exempt."""

from django.urls import path

from apps.social_accounts import meta_privacy

from . import webhooks

app_name = "inbox_webhooks"

urlpatterns = [
    path("facebook/", webhooks.facebook_webhook, name="webhook_facebook"),
    path("instagram_login/", webhooks.instagram_login_webhook, name="webhook_instagram_login"),
    path("instagram_login/deauthorize/", meta_privacy.deauthorize, name="deauthorize"),
    path("instagram_login/data-deletion/", meta_privacy.data_deletion, name="data_deletion"),
    path("instagram_login/data-deletion/<str:code>/", meta_privacy.data_deletion_status, name="data_deletion_status"),
    path("youtube/", webhooks.youtube_webhook, name="webhook_youtube"),
]

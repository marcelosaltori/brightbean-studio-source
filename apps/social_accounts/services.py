"""Operations on connected accounts shared by views, webhooks and tasks."""

from django.db import transaction
from django.db.models import Count

from .models import SocialAccount


def app_scoped_id(platform: str, profile) -> str:
    """The id Meta's privacy callbacks use for this account, when it has one."""
    if platform != "instagram_login":
        return ""
    return str((profile.extra or {}).get("id") or "")


@transaction.atomic
def delete_account(account: SocialAccount) -> None:
    """Delete an account with everything that hangs off it.

    Posts that target only this account go too; posts with other targets keep
    them and lose this one through the cascade.
    """
    from apps.composer.models import PlatformPost, Post

    orphan_post_ids = list(
        PlatformPost.objects.filter(social_account=account)
        .values("post_id")
        .annotate(total_platforms=Count("post__platform_posts"))
        .filter(total_platforms=1)
        .values_list("post_id", flat=True)
    )
    if orphan_post_ids:
        Post.objects.filter(id__in=orphan_post_ids).delete()
    account.delete()

from django.conf import settings


def sign_in(request):
    return {"pocket_id_configured": bool(settings.SOCIALACCOUNT_PROVIDERS["openid_connect"]["APPS"])}

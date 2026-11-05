from django.contrib.auth.decorators import login_required
from django.shortcuts import render

from apps.files.models import File


@login_required
def home(request):
    files = File.objects.filter(owner=request.user).select_related("folder").order_by("name")
    return render(request, "web/home.html", {"files": files})

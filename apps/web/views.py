from django.contrib.auth.decorators import login_required
from django.shortcuts import render

from apps.files.sharing import visible_files


@login_required
def home(request):
    return render(request, "web/home.html", {"entries": visible_files(request.user)})

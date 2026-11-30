"""Agents: sub-accounts with an API token, for vHub, scripts and Claude
sessions (apps/users/agents.py)."""

from __future__ import annotations

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db.models import Max
from django.shortcuts import get_object_or_404, render

from apps.users.agents import agents_of, create_agent, reissue_token, rename_agent


def _agents(user):
    return agents_of(user).annotate(last_used_at=Max("api_tokens__last_used_at"))


@login_required
def agents_page(request):
    context = {}
    if request.user.is_agent:
        context["refused"] = True
    elif request.method == "POST":
        op = request.POST.get("op", "")
        if op == "create":
            try:
                agent, raw = create_agent(parent=request.user, name=request.POST.get("name", ""))
            except ValidationError as exc:
                context["error"] = exc.messages[0]
            else:
                context.update(new_token=raw, new_token_agent=agent)
        elif op in ("reissue", "rename", "delete"):
            agent = get_object_or_404(agents_of(request.user), pk=request.POST.get("agent"))
            if op == "rename":
                try:
                    rename_agent(agent, request.POST.get("name", ""))
                except ValidationError as exc:
                    context["row_error"] = exc.messages[0]
            elif op == "reissue":
                context.update(new_token=reissue_token(agent), new_token_agent=agent)
            else:
                agent.delete()
                context["deleted"] = agent.first_name
    context["settings_tab"] = "agents"
    context["agents"] = _agents(request.user)
    context["api_base"] = request.build_absolute_uri("/api/v1/lists")
    return render(request, "web/agents.html", context)

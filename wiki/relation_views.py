"""View a relation's retained history and rebind it explicitly to fresh evidence."""

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db.models import F
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from rest_framework.exceptions import APIException

from . import runtime
from .core_views import error_text
from .models import Relation, Revision
from .relation_versions import RELATION_KINDS, public_history, revise_relation


class RelationForm(forms.Form):
    base = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
    kind = forms.ChoiceField(label="关系", choices=[("", "选择关系类型"), *RELATION_KINDS.items()])
    title = forms.CharField(label="说明", max_length=180)
    evidence_id = forms.TypedChoiceField(label="原始依据", coerce=int)

    def __init__(self, relation, data, **kwargs):
        super().__init__(data, **kwargs)
        sources = (
            Revision.objects.filter(
                entry__entity_id__in=(relation.source_id, relation.target_id),
                entry__visible=True,
                entry__simulated=False,
                entry__kind="source",
                entry__type_key__in=("software.source", "core.source"),
                type_version=1,
                checked_at__isnull=False,
                status="published",
                pk=F("entry__current_id"),
            )
            .select_related("entry__entity")
            .order_by("entry__entity_id", "-pk")
        )
        self.fields["evidence_id"].choices = [("", "选择经核验的当前修订")] + [
            (row.pk, f"{row.entry.entity.name} · {row.title} · 修订 {row.number}")
            for row in sources
        ]


@never_cache
@require_http_methods(["GET", "POST"])
def history(request, relation_id):
    if "discovery" not in runtime.active(request):
        raise Http404
    editor = request.user.is_active and request.user.has_perm("wiki.edit_analysis")
    if request.method == "POST" and not editor:
        raise PermissionDenied
    link = get_object_or_404(
        Relation.objects.select_related("source", "target"),
        pk=relation_id,
        source__type_key="software",
        target__type_key="software",
        source__type_version=1,
        target__type_version=1,
    )
    # Capture the edit token first. A concurrent update can only make it stale.
    head = link.versions.order_by("-number").first() if editor else None
    rows = public_history(relation_id)
    if not rows and not editor:
        raise Http404
    form, status = None, 200
    if editor:
        if head is None:
            raise Http404
        current = next(
            (row for row in rows if row["current"] and row["number"] == head.number), None
        )
        initial = {"base": head.number}
        if current:
            initial.update(kind=current["kind"], title=current["title"])
            if current["effective"]:
                initial["evidence_id"] = current["evidence"]["revision_id"]
        form = RelationForm(
            link, request.POST if request.method == "POST" else None, initial=initial
        )
        if request.method == "POST":
            status = 400
            if form.is_valid():
                try:
                    revise_relation(request.user, relation_id, **form.cleaned_data)
                except APIException as exc:
                    status = exc.status_code
                    rows = public_history(relation_id)
                    form = RelationForm(link, request.POST)
                    form.add_error(None, error_text(exc.detail))
                else:
                    messages.success(request, "已保存关系。内容与依据未变时沿用原版本。")
                    return redirect("relation_history", relation_id=relation_id)
    return render(
        request,
        "wiki/relation_history.html",
        {"relation": link, "history": rows, "form": form, "nav": "explore"},
        status=status,
    )

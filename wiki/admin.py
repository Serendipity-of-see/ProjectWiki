"""Only catalog metadata and users are editable here. Moderation uses workflow."""

from django import forms
from django.contrib import admin

from .models import Condition, Entity, Software, default_paths


class CatalogForm(forms.ModelForm):
    aliases = forms.JSONField(
        label="别名", required=False, help_text='例 ["按月保留", "每月留一份"]'
    )

    def clean_aliases(self):
        aliases = self.cleaned_data["aliases"]
        if aliases is None:
            return []
        if not isinstance(aliases, list) or not all(
            isinstance(v, str) and v.strip() for v in aliases
        ):
            raise forms.ValidationError("别名须为字符串列表。")
        return aliases


class CatalogAdmin(admin.ModelAdmin):
    form = CatalogForm

    def get_readonly_fields(self, request, obj=None):
        return (obj._meta.pk.name,) if obj else ()

    def has_delete_permission(self, request, obj=None):
        return False


class SoftwareForm(CatalogForm):
    summary = forms.CharField(label="简介", widget=forms.Textarea)
    category = forms.CharField(label="分类", max_length=80)
    paths = forms.JSONField(label="用法", initial=default_paths)

    class Meta:
        model = Software
        fields = ("slug", "name", "homepage", "aliases", "summary", "category", "paths")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["homepage"].required = True
        for field in ("aliases", "summary", "category", "paths"):
            self.initial.setdefault(field, getattr(self.instance, field))

    def clean_slug(self):
        slug = self.cleaned_data["slug"]
        if self.instance._state.adding and Entity.objects.filter(pk=slug).exists():
            raise forms.ValidationError("实体标识已被占用。")
        return slug

    def clean_paths(self):
        paths = self.cleaned_data["paths"]
        if (
            not isinstance(paths, dict)
            or "default" not in paths
            or not all(
                key.strip() and len(key) <= 80 and isinstance(label, str) and label.strip()
                for key, label in paths.items()
            )
        ):
            raise forms.ValidationError("用法须为包含 default 的名称映射。")
        if self.instance.pk and set(self.instance.paths) - paths.keys():
            raise forms.ValidationError("不能移除既有用法标识。")
        return paths

    def save(self, commit=True):
        for field in ("aliases", "summary", "category", "paths"):
            setattr(self.instance, field, self.cleaned_data[field])
        return super().save(commit=commit)


@admin.register(Entity)
class EntityAdmin(admin.ModelAdmin):
    """Allow a maintainer to add a plain identity, never another type's fields."""

    fields = ("slug", "name", "homepage")
    list_display = ("name", "slug", "homepage")
    search_fields = ("name", "slug")

    def get_queryset(self, request):
        return super().get_queryset(request).filter(type_key="core.entity", type_version=1)

    def get_readonly_fields(self, request, obj=None):
        return ("slug",) if obj else ()

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Software)
class SoftwareAdmin(CatalogAdmin):
    form = SoftwareForm
    list_display = ("name", "category", "homepage")
    search_fields = ("name", "slug")


@admin.register(Condition)
class ConditionAdmin(CatalogAdmin):
    list_display = ("label", "key")

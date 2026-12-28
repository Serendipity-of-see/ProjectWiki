"""Website edits one chosen item at a time. Reuse API validation at publication."""

from django import forms

from .models import Condition
from .presentation import SOURCE_LABELS, VERDICTS, current_for


class ContributionForm(forms.Form):
    request_id = forms.UUIDField(widget=forms.HiddenInput)
    base = forms.IntegerField(required=False, widget=forms.HiddenInput)
    title = forms.CharField(max_length=180, label="标题")
    text = forms.CharField(
        max_length=10000,
        widget=forms.Textarea(attrs={"rows": 4}),
        label="内容",
        help_text="仅填写允许公开的内容，别附上私人需求或凭据。",
    )
    version = forms.CharField(
        max_length=80, required=False, label="适用软件版本", help_text="不确定时留空。"
    )
    source_type = forms.ChoiceField(choices=SOURCE_LABELS.items(), label="资料类型")
    url = forms.URLField(
        max_length=1000,
        required=False,
        assume_scheme="https",
        label="公开来源链接",
        help_text="站内原创体验请留空，其他资料需提供链接。",
    )
    published_at = forms.DateField(
        required=False,
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
        label="原始发布日期",
    )
    tags = forms.CharField(required=False, label="功能标签", help_text="多个标签用逗号分隔。")
    condition = forms.ChoiceField(label="要判断的条件")
    path = forms.ChoiceField(label="适用的用法")
    verdict = forms.ChoiceField(label="判断", choices=VERDICTS.items())
    evidence = forms.MultipleChoiceField(label="共同依据", widget=forms.CheckboxSelectMultiple)

    def __init__(self, software, kind, *args, **kwargs):
        self.kind, self.software = kind, software
        super().__init__(*args, **kwargs)
        unused = (
            ("path", "condition", "verdict", "evidence")
            if kind == "source"
            else ("source_type", "url", "published_at", "tags")
        )
        for key in unused:
            del self.fields[key]
        if kind == "claim":
            self.fields["path"].choices = software.paths.items()
            self.fields["condition"].choices = Condition.objects.values_list("key", "label")
            self.fields["evidence"].choices = [
                (row.pk, f"{row.title} · 修订 {row.number}")
                for row in current_for(software).filter(
                    entry__kind="source", entry__simulated=False, checked_at__isnull=False
                )
            ]

    def payload(self, object_id=None):
        item = self.cleaned_data.copy()
        request_id = str(item.pop("request_id"))
        base = item.pop("base")
        item.update(kind=self.kind, software=self.software.pk)
        if object_id:
            item.update(base=base, object_id=str(object_id))
        if self.kind == "source":
            date = item["published_at"]
            item["published_at"] = date.isoformat() if date else None
            item["tags"] = [
                tag.strip() for tag in item["tags"].replace("，", ",").split(",") if tag.strip()
            ]
        else:
            item["evidence"] = list(map(int, item["evidence"]))
        return {"request_id": request_id, "items": [item]}

"""Edit public source fields without depending on the software catalog."""

import uuid

from django import forms

from .models import Entity


class SourceForm(forms.Form):
    request_id = forms.UUIDField(initial=uuid.uuid4, widget=forms.HiddenInput)
    type_key = forms.CharField(widget=forms.HiddenInput)
    type_version = forms.IntegerField(widget=forms.HiddenInput)
    title = forms.CharField(max_length=180, label="标题")
    text = forms.CharField(
        label="原始内容或摘要",
        max_length=10_000,
        widget=forms.Textarea(attrs={"rows": 5}),
        help_text="请保留原意，避免填写个人隐私或凭据。",
    )
    url = forms.URLField(
        label="公开来源链接",
        max_length=1000,
        assume_scheme="https",
        help_text="链接应能定位到具体记录，例如一条评论。",
    )
    entity = forms.ModelChoiceField(
        label="关联对象（可选）",
        queryset=Entity.objects.only("slug", "name").order_by("name", "slug"),
        required=False,
        empty_label="独立词条",
    )
    version = forms.CharField(label="适用版本（可选）", max_length=80, required=False)
    published_at = forms.DateField(
        label="原始发布日期（可选）",
        required=False,
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
    )

    def __init__(self, data, *, schema, revision=None, entity=None):
        self.revision, self.schema = revision, schema
        if revision:
            initial = {
                "title": revision.title,
                "text": revision.text,
                "type_key": revision.entry.type_key,
                "type_version": revision.type_version,
                "version": revision.version,
                "published_at": revision.published_at,
            }
        else:
            initial = {"type_key": schema.key, "type_version": schema.version, "entity": entity}
        super().__init__(data=data, initial=initial, label_suffix="")
        if revision:
            # Never accept a new identity, even from a crafted edit request.
            del self.fields["entity"], self.fields["url"]
            self.fields["base"] = forms.IntegerField(
                initial=revision.number, min_value=1, widget=forms.HiddenInput
            )
        if schema:
            for field in schema.fields:
                self.fields["attr_" + field.key] = forms.CharField(
                    label=field.label,
                    required=field.required,
                    max_length=field.max_length,
                    initial=revision.attributes.get(field.key, "") if revision else "",
                )
        self.fields["confirmed"] = forms.BooleanField(
            label="我已核对内容，确认可以公开",
            widget=forms.CheckboxInput(attrs={"value": "yes"}),
            error_messages={"required": "请核对并确认公开内容。"},
        )

    def clean(self):
        data = super().clean()
        if self.data.keys() - self.fields.keys() - {"csrfmiddlewaretoken"}:
            raise forms.ValidationError("含有当前不可编辑的字段，请刷新后核对。")
        if any(data.get(k) != self.initial[k] for k in ("type_key", "type_version")):
            raise forms.ValidationError("词条类型或版本已变，请刷新后核对。")
        if (
            self.revision
            and self.schema
            and any("attr_" + key not in self.data for key in self.revision.attributes)
        ):
            raise forms.ValidationError("可编辑的专属字段已变化，请刷新后重新核对。")
        if self.data.get("confirmed") != "yes":
            self.add_error("confirmed", "请核对并确认公开内容。")
        return data

    def payload(self):
        data = self.cleaned_data
        date = data["published_at"]
        item = {
            "kind": "source",
            "title": data["title"],
            "text": data["text"],
            "type_key": data["type_key"],
            "type_version": data["type_version"],
            "version": data["version"],
            "published_at": date.isoformat() if date else None,
        }
        if row := self.revision:
            item.update(url=row.url, object_id=str(row.entry_id), base=data["base"])
            entity_id = row.entry.entity_id
        else:
            item["url"] = data["url"]
            entity_id = data["entity"].pk if data["entity"] else None
        if entity_id:
            item["entity"] = entity_id
        if self.schema and self.schema.fields:
            item["attributes"] = {
                field.key: data["attr_" + field.key] for field in self.schema.fields
            }
        return {"request_id": str(data["request_id"]), "items": [item]}

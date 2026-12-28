"""Validate the public contribution envelope before acquiring a write lock."""

import re
from ipaddress import ip_address
from urllib.parse import parse_qsl, urlsplit, urlunsplit

from django.core.validators import URLValidator
from rest_framework import serializers

from .entry_types import legacy_adapter

CREDENTIAL_FIELDS = {
    "token",
    "access_token",
    "accesstoken",
    "refresh_token",
    "id_token",
    "key",
    "api_key",
    "apikey",
    "sig",
    "signature",
    "x_amz_signature",
    "x_goog_signature",
    "password",
    "passwd",
    "secret",
    "client_secret",
}


def _has_credentials(parts):
    # Public links may contain a login callback or a query inside a fragment.
    return parts.username is not None or any(
        key.strip().lower().replace("-", "_") in CREDENTIAL_FIELDS
        for section in (parts.query, parts.fragment.replace("?", "&"))
        for key, _ in parse_qsl(section.replace(";", "&"))
    )


def source_identity(url):
    """Keep location markers (including comment anchors) and case-sensitive tags."""
    parts = urlsplit(url)
    scheme, host, port = parts.scheme, parts.hostname, parts.port
    path = parts.path or "/"
    if (scheme, port) in {("http", 80), ("https", 443)}:
        port = None
    if host in {"github.com", "www.github.com"} and port is None:
        scheme, host = "https", "github.com"
        segments = path.rstrip("/").split("/")
        if len(segments) >= 3:
            segments[1] = segments[1].lower()
            segments[2] = segments[2].lower().removesuffix(".git")
        path = "/".join(segments) or "/"
    if ":" in host:
        host = f"[{host}]"
    if port is not None:
        host += f":{port}"
    query = "&".join(
        part
        for part in parts.query.split("&")
        if not part.lower().startswith(("utm_", "fbclid=", "gclid="))
    )
    return urlunsplit((scheme, host, path, query, parts.fragment))


class StrictSerializer(serializers.Serializer):
    def to_internal_value(self, data):
        if isinstance(data, dict) and data.keys() - self.fields.keys():
            raise serializers.ValidationError(
                {"non_field_errors": ["含未允许的字段，请只提交已选公开内容。"]}
            )
        return super().to_internal_value(data)


class Text(serializers.CharField):
    def to_internal_value(self, data):
        if not isinstance(data, str):
            self.fail("invalid")
        return super().to_internal_value(data)


class PositiveInteger(serializers.IntegerField):
    def to_internal_value(self, data):
        if type(data) is not int or not 0 < data <= 2**63 - 1:
            self.fail("invalid")
        return data


class Identifier(serializers.UUIDField):
    def to_internal_value(self, data):
        if not isinstance(data, str):
            self.fail("invalid")
        return super().to_internal_value(data)


class PublishedDate(serializers.DateField):
    def to_internal_value(self, data):
        result = super().to_internal_value(data)
        if data != result.isoformat():
            self.fail("invalid", format="YYYY-MM-DD")
        return result


class Item(StrictSerializer):
    title = Text(max_length=180)
    text = Text(max_length=10_000)
    version = Text(max_length=80, allow_blank=True, default="", trim_whitespace=False)
    object_id = Identifier(required=False)
    base = PositiveInteger(required=False)

    def validate_version(self, value):
        if value and (not value.strip() or re.search(r"[\x00-\x1f\x7f-\x9f]", value)):
            raise serializers.ValidationError("请填写单行版本说明，不确定时留空。")
        return value.strip()

    def validate(self, attrs):
        if ("object_id" in attrs) != ("base" in attrs):
            raise serializers.ValidationError("请同时提供目标词条和当前生效的修订号。")
        return attrs


class Source(Item):
    kind = serializers.ChoiceField(choices=["source"])
    url = Text(
        max_length=1000,
        allow_blank=True,
        default="",
        trim_whitespace=False,
        validators=[URLValidator(schemes=["https", "http"])],
    )
    published_at = PublishedDate(allow_null=True, default=None)

    def validate_url(self, value):
        if not value:
            return value
        parts = urlsplit(value)
        host = parts.hostname.rstrip(".")
        try:
            local = not ip_address(host).is_global
        except ValueError:
            local = host == "localhost" or host.endswith((".local", ".localhost", ".internal"))
        if local or _has_credentials(parts) or re.search(r"[\s\\\x00-\x1f\x7f-\x9f]", value):
            raise serializers.ValidationError("请输入不含凭据的公开来源链接。")
        try:
            if parts.port == 0:
                raise serializers.ValidationError("来源链接的端口无效。")
            identity = source_identity(value)
        except ValueError as exc:
            raise serializers.ValidationError("来源链接的端口无效。") from exc
        if len(identity) > 1000:
            raise serializers.ValidationError("来源链接过长。")
        return value


class Original(Source):
    type_key = Text(max_length=80, default="core.source")
    type_version = PositiveInteger(default=1)
    entity = Text(max_length=100, required=False, allow_null=True)
    attributes = serializers.JSONField(required=False)

    def validate(self, attrs):
        super().validate(attrs)
        if not attrs["url"] and "object_id" not in attrs:
            raise serializers.ValidationError("请补充可定位到具体原始记录的公开链接。")
        if attrs["type_version"] > 32767:
            raise serializers.ValidationError("类型版本无效。")
        return attrs


class SelectedItem(serializers.Field):
    def to_internal_value(self, data):
        if not isinstance(data, dict) or data.get("kind") not in ("source", "claim"):
            raise serializers.ValidationError("请选择原始资料或分析。")
        if "software" in data or data["kind"] == "claim":
            adapter = legacy_adapter(self.context.get("discovery"))
            if not adapter:
                raise serializers.ValidationError("此模式下请使用基础词条格式。")
            return adapter.parse(data)
        return Original().run_validation(data)


class Contribution(StrictSerializer):
    request_id = Identifier()
    items = serializers.ListField(child=SelectedItem(), allow_empty=False, max_length=20)

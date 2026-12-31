"""Explicit authenticated task operations. Never accept client-supplied snapshots."""

from django.views.decorators.cache import never_cache
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from . import research_tasks
from .inputs import Identifier, PositiveInteger, StrictSerializer, Text


class Save(StrictSerializer):
    previous = Text(max_length=43)
    title = Text(max_length=120)
    id = Identifier(required=False)
    version = PositiveInteger(required=False)


class Delete(StrictSerializer):
    version = PositiveInteger()


@never_cache
@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def tasks(request):
    if request.method == "GET":
        return Response({"tasks": research_tasks.list_tasks(request)})
    fields = Save(data=request.data)
    fields.is_valid(raise_exception=True)
    task = research_tasks.save(request, **fields.validated_data)
    return Response({"task": task}, status=201 if "id" not in fields.validated_data else 200)


@never_cache
@api_view(["POST"])
@permission_classes([IsAuthenticated])
def resume(request, task_id):
    StrictSerializer(data=request.data).is_valid(raise_exception=True)
    return Response(research_tasks.resume(request, task_id))


@never_cache
@api_view(["POST"])
@permission_classes([IsAuthenticated])
def delete(request, task_id):
    fields = Delete(data=request.data)
    fields.is_valid(raise_exception=True)
    research_tasks.delete(request, task_id, fields.validated_data["version"])
    return Response({"deleted": True})
